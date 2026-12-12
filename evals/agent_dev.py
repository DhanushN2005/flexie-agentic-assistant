"""Development set for the agent prompt: the paraphrase phrases that are NOT in the hard set, through the real path.

  python -m evals.agent_dev [--pause 3]

Use this (not the hard set) while changing the agent's prompt or tools, then score the hard set once with
`python -m evals.hard_eval_run --agent`. Prints accuracy, the agent's input size per call and its misses.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pause", type=float, default=3.0)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    import logging
    logging.disable(logging.CRITICAL)
    hard = {json.loads(ln)["text"].lower().strip()
            for ln in (ROOT / "tasks" / "hard_eval.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()}
    rows = [json.loads(ln) for ln in (ROOT / "tasks" / "paraphrase.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()]
    rows = [r for r in rows if r["query"].lower().strip() not in hard]
    from core.agent import loop
    from evals.hard_eval_run import agent_path
    sizes = []
    real_ask = loop._ask_model

    def measured(orch, brain, prompt, query=""):
        sizes.append((len(prompt) + len(loop._system_prompt(query))) // 4)
        return real_ask(orch, brain, prompt, query)
    loop._ask_model = measured
    predict = agent_path(a.pause)
    ok, misses = 0, []
    for r in rows:
        p = predict(r["query"])
        want = r["expected"]
        options = set(want.split("|"))                      # several acceptable intents: "mail_check|inbox|gmail"
        good = (("complex" in options and (p["kind"] == "plan" or p.get("intent") == "complex"))
                or (options & {"conversational", "chat", "social"} and p["kind"] == "chat")
                or (p["kind"] == "act" and p["intent"] in options))
        ok += good
        if not good:
            misses.append(f"  want {want:16} got {p['kind']}/{p['intent']:14} [{p.get('path', '')[:40]}] {r['query']}")
    st = predict.stats
    print(f"dev phrases {len(rows)} (hard-set overlap removed): right {ok} ({100 * ok / len(rows):.1f}%)")
    print(f"agent calls {st['agent_calls']}, gave up {st['fallbacks']}, rate-limit waits {st.get('rate_limited', 0)}; "
          f"input ~{statistics.median(sizes) if sizes else 0:.0f} tokens per call (median)")
    print("\n".join(misses))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
