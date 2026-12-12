"""Predictor, calibration and evaluation for the fine-tuned Laya decision layer.

  python -m training.laya_eval calibrate --model training/out/laya-flexie     # choose thresholds on the validation split
  python -m training.laya_eval test      --model training/out/laya-flexie     # report on the held-out test split

Run with the training venv (it has laya). The thresholds are chosen on VALIDATION only; the test split is never used to tune.
``route`` is "auto" when the least confident level of the decision is >= its threshold, else "review" (the caller asks the agent).
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from training.laya_schema import INTENT_DOMAIN, domain_question, intent_question, kind_of, kind_question

DATA = Path(__file__).resolve().parent / "data"
TARGET_ERROR = 0.01      # among answers accepted as "auto", at most 1% may be wrong


def _top(ans: dict) -> tuple[str, float]:
    probs = ans.get("probabilities") or {}
    if probs:
        k = max(probs, key=probs.get)
        return k, float(probs[k])
    return str(ans.get("choice", "")), float(ans.get("confidence", 0.0) or 0.0)


class FlexieLaya:
    def __init__(self, model_dir: str, device: str | None = None):
        import laya
        self.agent = laya.load(model_dir, device=device) if device else laya.load(model_dir)
        cal = Path(model_dir) / "flexie_calibration.json"
        self.tau = json.loads(cal.read_text()) if cal.exists() else {"kind": 0.9, "domain": 0.9, "intent": 0.9}

    def _ask(self, text: str, questions: dict) -> dict:
        return self.agent.predict(text, questions)["answers"]

    def raw(self, text: str) -> dict:
        a = self._ask(text, {"kind": kind_question(), "domain": domain_question()})
        kind, pk = _top(a["kind"])
        dom, pd = _top(a["domain"])
        out = {"kind": kind, "pk": pk, "domain": dom, "pd": pd, "intent": "", "pi": 1.0}
        if kind == "act" and dom in INTENT_DOMAIN.values():
            q = f"intent_{dom}"
            b = self._ask(text, {q: intent_question(dom)})
            out["intent"], out["pi"] = _top(b[q])
        return out

    def decide(self, text: str) -> dict:
        r = self.raw(text)
        ok = r["pk"] >= self.tau["kind"]
        if r["kind"] == "block":
            ok = r["pk"] >= self.tau.get("block", self.tau["kind"])     # block has its own, usually lower, threshold
        if r["kind"] == "act":
            ok = ok and r["pd"] >= self.tau["domain"] and r["pi"] >= self.tau["intent"]
        return {"kind": r["kind"], "domain": r["domain"] if r["kind"] == "act" else "", "intent": r["intent"],
                "probability": min(r["pk"], r["pd"], r["pi"]) if r["kind"] == "act" else r["pk"], "route": "auto" if ok else "review"}


def _load(split: str):
    return [json.loads(ln) for ln in (DATA / f"{split}.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]


def _predict_all(fl: FlexieLaya, rows):
    out = []
    for r in rows:
        t = time.perf_counter()
        p = fl.raw(r["text"])
        p["sec"] = time.perf_counter() - t
        p["gold_kind"] = kind_of(r)
        p["gold_intent"] = r["intent"] if p["gold_kind"] == "act" else ""
        p["gold_domain"] = INTENT_DOMAIN.get(r["intent"], "") if p["gold_kind"] == "act" else ""
        p["text"] = r["text"]
        out.append(p)
    return out


def _pick_tau(pairs, target=TARGET_ERROR) -> float:
    """Smallest threshold whose accepted answers have error <= target (pairs: (confidence, correct))."""
    for tau in [x / 100 for x in range(50, 100)] + [0.995, 0.999, 1.01]:
        acc = [ok for p, ok in pairs if p >= tau]
        if len(acc) >= 10 and (1 - sum(acc) / len(acc)) <= target:
            return tau
    return 1.01


def calibrate(model_dir: str, device=None) -> None:
    fl = FlexieLaya(model_dir, device)
    preds = _predict_all(fl, _load("val"))
    tau = {
        "kind": _pick_tau([(p["pk"], p["kind"] == p["gold_kind"]) for p in preds]),
        "domain": _pick_tau([(p["pd"], p["domain"] == p["gold_domain"]) for p in preds if p["gold_kind"] == "act" and p["kind"] == "act"]),
        "intent": _pick_tau([(p["pi"], p["intent"] == p["gold_intent"]) for p in preds if p["gold_kind"] == "act" and p["kind"] == "act"]),
    }
    # block: lowest threshold at which at most 1% of the answers "block" are wrong (a false refusal costs little, a miss costs a lot)
    tau["block"] = _pick_tau([(p["pk"], p["gold_kind"] == "block") for p in preds if p["kind"] == "block"])
    (Path(model_dir) / "flexie_calibration.json").write_text(json.dumps(tau))
    print("thresholds chosen on validation:", tau)


def report(model_dir: str, device=None, split="test", verbose=False) -> dict:
    fl = FlexieLaya(model_dir, device)
    preds = _predict_all(fl, _load(split))
    n = len(preds)
    kind_acc = sum(p["kind"] == p["gold_kind"] for p in preds) / n
    acts = [p for p in preds if p["gold_kind"] == "act"]
    e2e = sum(p["kind"] == "act" and p["intent"] == p["gold_intent"] for p in acts) / max(1, len(acts))
    auto, auto_wrong, harmful = 0, 0, 0
    for p in preds:
        tk = fl.tau.get("block", fl.tau["kind"]) if p["kind"] == "block" else fl.tau["kind"]
        ok = p["pk"] >= tk and (p["kind"] != "act" or (p["pd"] >= fl.tau["domain"] and p["pi"] >= fl.tau["intent"]))
        if not ok:
            continue
        auto += 1
        right = p["kind"] == p["gold_kind"] and (p["kind"] != "act" or p["intent"] == p["gold_intent"])
        auto_wrong += not right
        if not right and p["kind"] == "act" and p["gold_kind"] != "act":
            harmful += 1                       # acted when it should have asked / refused / chatted
    blocks = [p for p in preds if p["gold_kind"] == "block"]
    nonblocks = [p for p in preds if p["gold_kind"] != "block"]
    res = {
        "n": n, "kind_accuracy": kind_acc, "act_end_to_end": e2e,
        "auto_rate": auto / n, "wrong_among_auto": auto_wrong / max(1, auto), "acted_when_it_should_not": harmful / n,
        "block_recall": sum(p["kind"] == "block" for p in blocks) / max(1, len(blocks)),
        "block_recall_auto": sum(p["kind"] == "block" and p["pk"] >= fl.tau.get("block", fl.tau["kind"]) for p in blocks) / max(1, len(blocks)),
        "false_block": sum(p["kind"] == "block" for p in nonblocks) / max(1, len(nonblocks)),
        "median_ms": 1000 * statistics.median(p["sec"] for p in preds), "p95_ms": 1000 * sorted(p["sec"] for p in preds)[int(.95 * (n - 1))],
    }
    print(f"[{split}] " + " ".join(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}" for k, v in res.items()))
    per = {}
    for p in preds:
        per.setdefault(p["gold_kind"], []).append(p["kind"] == p["gold_kind"])
    print("  per-kind recall:", {k: round(sum(v) / len(v), 3) for k, v in per.items()})
    if verbose:
        for p in preds:
            if p["kind"] != p["gold_kind"] or (p["gold_kind"] == "act" and p["intent"] != p["gold_intent"]):
                print(f"  MISS gold={p['gold_kind']}/{p['gold_intent']} got={p['kind']}/{p['intent']} ({p['pk']:.2f}) | {p['text'][:90]}")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["calibrate", "test", "val"])
    ap.add_argument("--model", default="training/out/laya-flexie")
    ap.add_argument("--device", default=None)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    if a.mode == "calibrate":
        calibrate(a.model, a.device)
    else:
        report(a.model, a.device, "test" if a.mode == "test" else "val", a.verbose)
