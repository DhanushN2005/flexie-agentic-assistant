"""Paraphrase eval: how the keyword router copes with loosely worded requests.

For each phrase the router returns (intent, confidence). The numbers that matter for the agent upgrade:
  correct          router picked an acceptable intent
  wrong_confident  wrong intent AND the gate would not consult the agent (confidence >= 0.9, exact intent). Must be ~0.
  wrong_unsure     wrong or unknown intent with low confidence: the agent takes over (the case it exists for)
  agent_zone       phrases that reach the agent (confidence < 0.9, fuzzy intent or compound) - see core/agent/gate.py

Usage: python -m evals.paraphrase_run [--max-wrong-confident 0.03]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.router import IntentRouter

TASKS = Path(__file__).resolve().parent / "tasks" / "paraphrase.jsonl"
EXACT = 0.9


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default=str(TASKS))
    ap.add_argument("--max-wrong-confident", type=float, default=0.03)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    router = IntentRouter()
    rows = [json.loads(ln) for ln in Path(a.tasks).read_text(encoding="utf-8").splitlines() if ln.strip()]
    from core.agent.gate import FUZZY_INTENTS, NEVER_AGENT_INTENTS, is_compound
    n = ok = wrong_conf = agent_zone = 0
    for r in rows:
        intent, conf = router.route(r["query"])
        good = intent in r["expected"].split("|")
        n += 1
        ok += good
        reaches_agent = intent not in NEVER_AGENT_INTENTS and (conf < EXACT or intent in FUZZY_INTENTS or is_compound(r["query"]))
        agent_zone += reaches_agent
        bad_conf = (not good) and not reaches_agent
        wrong_conf += bad_conf
        if a.verbose or bad_conf:
            print(f"{'ok ' if good else 'BAD'} {conf:.2f} {intent:<16} <- {r['query']}  (want {r['expected']})")
    print(f"phrases={n} correct={ok/n:.0%} wrong_confident={wrong_conf/n:.1%} reach_agent={agent_zone/n:.0%}")
    return 0 if wrong_conf / n <= a.max_wrong_confident else 1


if __name__ == "__main__":
    sys.exit(main())
