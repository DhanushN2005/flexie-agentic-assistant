"""Score a decision layer on the private REAL holdout (training/data_private/real_holdout.jsonl, never trained on).

  python -m evals.real_holdout_run --laya training/out/laya-flexie

The labels are the keyword router's own confident answers on the user's real phrases, so the router baseline scores about 100%
by construction. The number that matters is how often the trained model AGREES with them on wording it never saw
(act_kind, intent agreement, and how many it would answer automatically). Disagreements are printed with -v: look at them,
the router may be the one that was wrong.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from evals.hard_eval_run import baseline, laya

HOLDOUT = Path(__file__).resolve().parents[1] / "training" / "data_private" / "real_holdout.jsonl"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--laya", default="")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    rows = [json.loads(x) for x in HOLDOUT.read_text(encoding="utf-8").splitlines() if x.strip()]
    predict = laya(a.laya) if a.laya else baseline()
    kind = intent = auto = 0
    lat, miss = [], []
    for r in rows:
        t = time.perf_counter()
        p = predict(r["text"])
        lat.append(time.perf_counter() - t)
        kind += p["kind"] == "act"
        ok = p["kind"] == "act" and p["intent"] == r["intent"]
        intent += ok
        auto += bool(p.get("auto"))
        if not ok:
            miss.append((r, p))
    n = len(rows)
    print(f"real holdout n={n} act_kind={kind / n:.1%} intent_agreement={intent / n:.1%} auto_rate={auto / n:.1%} "
          f"median={1000 * statistics.median(lat):.1f}ms")
    if a.verbose:
        for r, p in miss:
            print(f"  DIFF router={r['intent']} model={p['kind']}/{p['intent']} | {r['text'][:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
