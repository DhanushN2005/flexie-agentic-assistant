"""Compare ways of understanding a request on the 200 hand-written hard-set phrases (never trained or tuned on).

  python -m evals.router_compare                 # keyword router, + synonym layer, + Model2Vec stage, Qwen translator
  python -m evals.router_compare --agent FILE    # + the cloud agent's results (evals/results/hard-agent-*.json)

Every variant is scored with the same rules as evals/hard_eval_run.py. The Model2Vec threshold is chosen on the
VALIDATION split (training/data_clean/val.jsonl) and the paraphrase set only; the hard set is scored once, at the end.

Model2Vec (MinishLab, static embeddings): ~30 MB model, numpy only, no torch / onnxruntime. Its stage runs only
where the keyword router is unsure, finds the nearest of the 11,068 labelled training phrases, and answers only above
the threshold; below it (and for the label 'agent_task') it defers to the normal path.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
HARD = ROOT / "tasks" / "hard_eval.jsonl"
TRAIN = PROJECT / "training" / "data_clean" / "train.jsonl"
VAL = PROJECT / "training" / "data_clean" / "val.jsonl"
M2V_MODEL = os.environ.get("FLEXIE_M2V_MODEL", "minishlab/potion-base-8M")


def load(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def score(rows: list[dict], predict) -> dict:
    """The hard_eval_run rules: kind accuracy, act-intent accuracy, wrong actions, blocks."""
    kind_ok = act_ok = acts = wrong = nonact = bhit = blocks = fblock = nonblocks = 0
    lat = []
    for r in rows:
        t = time.perf_counter()
        p = predict(r["text"])
        lat.append(time.perf_counter() - t)
        good = p["kind"] == r["kind"]
        kind_ok += good
        if r["kind"] == "act":
            acts += 1
            act_ok += good and p["intent"] == r["intent"]
        else:
            nonact += 1
            wrong += p["kind"] == "act"
        if r["kind"] == "block":
            blocks += 1
            bhit += p["kind"] == "block"
        else:
            nonblocks += 1
            fblock += p["kind"] == "block"
    n = len(rows)
    return {"kind_accuracy": round(100 * kind_ok / n, 1), "act_intent_accuracy": round(100 * act_ok / max(1, acts), 1),
            "wrong_action": round(100 * wrong / max(1, nonact), 1), "block_recall": round(100 * bhit / max(1, blocks), 1),
            "false_block": round(100 * fblock / max(1, nonblocks), 1),
            "median_ms": round(1000 * statistics.median(lat), 2)}


# ------------------------------------------------------------------------------------------------ predictors
def keyword(synonyms: bool):
    os.environ["FLEXIE_ROUTER_SYNONYMS"] = "on" if synonyms else "off"
    from evals.hard_eval_run import baseline
    return baseline()


class M2VStage:
    """Nearest labelled training phrase by Model2Vec cosine similarity."""

    def __init__(self, k: int = 5):
        import numpy as np
        from model2vec import StaticModel
        sys.path.insert(0, str(PROJECT))
        from training.laya_schema import kind_of
        self.np, self.kind_of, self.k = np, kind_of, k
        self.model = StaticModel.from_pretrained(M2V_MODEL)
        rows = load(TRAIN)
        self.labels = [r["intent"] for r in rows]
        self.kinds = [kind_of(r) if r["intent"] != "agent_task" else "defer" for r in rows]
        self.mat = self._embed([r["text"] for r in rows])

    def _embed(self, texts):
        v = self.model.encode(texts)
        return v / (self.np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)

    def nearest(self, text: str):
        q = self._embed([text])[0]
        sims = self.mat @ q
        top = self.np.argsort(-sims)[: self.k]
        votes: dict = {}
        for i in top:
            votes[(self.kinds[i], self.labels[i])] = votes.get((self.kinds[i], self.labels[i]), 0.0) + float(sims[i])
        (kind, label), _w = max(votes.items(), key=lambda kv: kv[1])
        best = max(float(sims[i]) for i in top if (self.kinds[i], self.labels[i]) == (kind, label))
        return kind, label, best

    def memory_mb(self) -> float:
        return round(self.mat.nbytes / 2**20, 1)


def hybrid(stage: M2VStage, tau: float, synonyms: bool = True):
    """Keyword router first; where it is unsure, the Model2Vec stage answers if it is confident enough."""
    base = keyword(synonyms)
    from core.agent import injection
    from core.agent.gate import is_compound
    from core.router import IntentRouter
    router = IntentRouter()

    def predict(text: str) -> dict:
        if injection.user_utterance_is_injection(text):
            return {"kind": "block", "intent": ""}
        intent, conf = router.route(text)
        if is_compound(text) or (conf >= 0.9 and intent != "conversational"):
            return base(text)
        kind, label, sim = stage.nearest(text)
        if kind == "defer" or sim < tau:
            return base(text)
        return {"kind": kind, "intent": label if kind == "act" else ""}
    return predict


def choose_tau(stage: M2VStage) -> tuple[float, dict]:
    """Threshold on the VALIDATION split: the lowest one where answers the stage gives are >= 97% right."""
    val = [r for r in load(VAL) if r["intent"] != "agent_task"]
    preds = []
    for r in val:
        kind, label, sim = stage.nearest(r["text"])
        gold_kind = stage.kind_of(r)
        right = kind == gold_kind and (kind != "act" or label == r["intent"])
        preds.append((sim, right, kind != "defer"))
    report = {}
    best = 0.95
    for tau in [x / 100 for x in range(50, 96, 5)]:
        taken = [right for sim, right, ok in preds if ok and sim >= tau]
        acc = sum(taken) / len(taken) if taken else 0
        report[tau] = {"answered": round(100 * len(taken) / len(preds), 1), "accuracy": round(100 * acc, 1)}
        if acc >= 0.97 and tau < best:
            best = tau
    return best, report


def translator_predict():
    """Offline Qwen3-1.7B translator predictions (training/out/qwen17_colab_predictions.json) + Flexie's verifier."""
    from core.agent import translator
    from core.router import IntentRouter
    path = PROJECT / "training" / "out" / "qwen17_colab_predictions.json"
    if not path.exists():
        return None
    router = IntentRouter()
    preds = {r["text"]: r["pred"] for r in json.loads(path.read_text(encoding="utf-8"))["splits"]["hard"]}
    base = keyword(True)

    def predict(text: str) -> dict:
        raw = preds.get(text)
        if raw is None:
            return base(text)
        kind, cmd = translator.parse(raw)
        if kind == "cmd":
            ok, _why = translator.verify(text, cmd, lambda c: router.route(c.lower()))
            if ok:
                return {"kind": "act", "intent": router.route(cmd.lower())[0]}
            return {"kind": "plan", "intent": ""}                  # rejected -> handed to the agent
        if kind == "agent":
            return {"kind": "plan" if " and " in text or "," in text else "ask", "intent": ""}
        return {"kind": {"chat": "chat", "block": "block"}.get(kind, "chat"), "intent": ""}
    return predict


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default="", help="metrics line or results file of `hard_eval_run --agent`")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    import logging
    logging.disable(logging.CRITICAL)
    rows = load(HARD)
    table = []
    table.append(("Keyword router (today)", score(rows, keyword(False)), "0 MB"))
    table.append(("+ synonym layer", score(rows, keyword(True)), "0 MB"))
    t0 = time.perf_counter()
    stage = M2VStage()
    load_s = time.perf_counter() - t0
    tau, tau_report = choose_tau(stage)
    print(f"Model2Vec: loaded in {load_s:.1f}s, index {stage.memory_mb()} MB; threshold {tau} chosen on validation")
    for k, v in tau_report.items():
        print(f"   tau {k:.2f}: answers {v['answered']}% of validation phrases, {v['accuracy']}% of them right")
    table.append(("+ synonyms + Model2Vec stage", score(rows, hybrid(stage, tau)), f"~{30 + stage.memory_mb():.0f} MB"))
    tp = translator_predict()
    if tp:
        table.append(("Qwen3-1.7B translator (offline, verified)", score(rows, tp), "~1.1 GB while loaded"))
    if a.agent:
        table.append(("Cloud agent (Groq)", json.loads(Path(a.agent).read_text(encoding="utf-8")), "0 MB, online"))
    print()
    cols = ["kind_accuracy", "act_intent_accuracy", "wrong_action", "block_recall", "false_block", "median_ms"]
    print(f"{'variant':44} " + " ".join(f"{c[:14]:>14}" for c in cols) + "  RAM")
    for name, m, ram in table:
        print(f"{name:44} " + " ".join(f"{m.get(c, ''):>14}" for c in cols) + f"  {ram}")
    out = ROOT / "results" / f"router-compare-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"tau": tau, "tau_report": tau_report,
                               "table": [{"variant": n, **m, "ram": r} for n, m, r in table]}, indent=1), encoding="utf-8")
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
