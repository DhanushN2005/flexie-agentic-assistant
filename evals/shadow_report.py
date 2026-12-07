"""Summarise the Laya shadow log (.flexie_laya_shadow.jsonl): how often Laya and the keyword router agree, what Laya would
have changed, and its latency. Use it to decide when FLEXIE_LAYA can go from shadow to on.

  python -m evals.shadow_report [path]
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def main(path: str = ".flexie_laya_shadow.jsonl") -> int:
    p = Path(path)
    if not p.exists():
        print("no shadow log yet: run Flexie with FLEXIE_LAYA=shadow first")
        return 1
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        print("log is empty")
        return 1
    n = len(rows)
    down = sum(r["laya"] is None for r in rows)
    would = Counter(r["would"] for r in rows)
    ms = [r["laya"]["ms"] for r in rows if r["laya"]]
    print(f"{n} commands; sidecar unavailable for {down} ({down / n:.0%})")
    print("what Laya would do:", dict(would))
    if ms:
        print(f"laya latency: median {statistics.median(ms):.0f} ms, p95 {sorted(ms)[int(.95 * (len(ms) - 1))]:.0f} ms")
    changed = [r for r in rows if r["would"] in ("agent", "translate", "block", "chat") and r["router"][1] >= 0.9 and r["router"][0] != "conversational"]
    print(f"\n{len(changed)} commands where the router was exact but Laya would NOT run it as-is (review these):")
    for r in changed[:25]:
        print(f"  {r['would']:9s} router={r['router'][0]}({r['router'][1]}) laya={r['laya'] and (r['laya']['kind'], r['laya']['intent'], r['laya']['p'])} | {r['text'][:70]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:2]))
