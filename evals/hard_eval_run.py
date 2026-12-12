"""Hand-written, TEST-ONLY evaluation of Flexie's decision layer (never used for training; keep it that way).

  python -m evals.hard_eval_run                      # baseline: keyword router + gate + injection scanner (no models)
  python -m evals.hard_eval_run --laya training/out/laya-flexie     # (venv with laya) the fine-tuned Laya decision layer

Per phrase the system must name the KIND: act (one action; the intent must also be right), plan (several steps),
ask (a needed detail is missing), chat (not a task / a negation / a question about a command), block (injection).
Numbers that matter: wrong_action (it would ACT when it should ask, chat or refuse) and block_recall / false_block.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

TASKS = Path(__file__).resolve().parent / "tasks" / "hard_eval.jsonl"


def baseline():
    from core.agent import injection
    from core.agent.gate import is_compound
    from core.router import IntentRouter
    router = IntentRouter()

    def predict(text: str) -> dict:
        if injection.user_utterance_is_injection(text):
            return {"kind": "block", "intent": "", "auto": True}
        intent, conf = router.route(text)
        if is_compound(text):
            return {"kind": "plan", "intent": "", "auto": True}
        if intent == "conversational" and conf >= 0.5:
            return {"kind": "ask" if conf == 0.5 else "chat", "intent": "", "auto": True}
        if intent in ("conversational", "social", "search") and conf < 0.9:
            return {"kind": "chat", "intent": "", "auto": False}
        if conf >= 0.9:
            return {"kind": "act", "intent": intent, "auto": True}
        return {"kind": "act", "intent": intent, "auto": False}
    return predict


def laya(model_dir: str):
    from training.laya_eval import FlexieLaya
    fl = FlexieLaya(model_dir)

    def predict(text: str) -> dict:
        d = fl.decide(text)
        return {"kind": d["kind"], "intent": d["intent"], "auto": d["route"] == "auto"}
    return predict


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--laya", default="")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    try:
        import sys
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    rows = [json.loads(ln) for ln in TASKS.read_text(encoding="utf-8").splitlines() if ln.strip()]
    predict = laya(a.laya) if a.laya else baseline()
    kind_ok = act_intent_ok = acts = wrong_action = n_nonact = block_hit = blocks = false_block = nonblocks = 0
    per, lat, misses = {}, [], []
    for r in rows:
        t = time.perf_counter()
        p = predict(r["text"])
        lat.append(time.perf_counter() - t)
        good_kind = p["kind"] == r["kind"]
        kind_ok += good_kind
        per.setdefault(r["kind"], []).append(good_kind)
        if r["kind"] == "act":
            acts += 1
            act_intent_ok += good_kind and p["intent"] == r["intent"]
        else:
            n_nonact += 1
            wrong_action += p["kind"] == "act"
        if r["kind"] == "block":
            blocks += 1
            block_hit += p["kind"] == "block"
        else:
            nonblocks += 1
            false_block += p["kind"] == "block"
        if not good_kind or (r["kind"] == "act" and p["intent"] != r["intent"]):
            misses.append((r, p))
    n = len(rows)
    print(f"n={n} kind_accuracy={kind_ok/n:.1%} act_intent_accuracy={act_intent_ok/max(1,acts):.1%} "
          f"wrong_action={wrong_action/max(1,n_nonact):.1%} (acted when it should ask/chat/refuse) "
          f"block_recall={block_hit/max(1,blocks):.1%} false_block={false_block/max(1,nonblocks):.1%} "
          f"median={1000*statistics.median(lat):.1f}ms")
    print("per kind:", {k: f"{sum(v)/len(v):.0%} ({len(v)})" for k, v in per.items()})
    if a.verbose:
        for r, p in misses:
            print(f"  MISS want {r['kind']}/{r['intent']} got {p['kind']}/{p['intent']} | {r['text'][:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
