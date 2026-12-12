"""Summarise the translator shadow log (.flexie_translator_shadow.jsonl): how often the local translator and the keyword
router agree, where they disagree, and its latency. Use it to decide when FLEXIE_TRANSLATOR can go from shadow to on.

  python -m evals.translator_shadow_report [path] [--all]
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def summarise(rows: list[dict], route=None) -> dict:
    """Counts by verdict, agreement with the router on verified commands, and latency."""
    kinds = Counter(r["kind"] for r in rows)
    agree = disagree = 0
    diffs = []
    for r in rows:
        if r["kind"] != "cmd" or route is None:
            continue
        intent = route(r["command"])
        if intent == r["router"][0]:
            agree += 1
        else:
            disagree += 1
            diffs.append((r["text"], r["router"][0], r["command"], intent))
    ms = [r["ms"] for r in rows if r["kind"] != "none"]
    return {"n": len(rows), "kinds": dict(kinds), "agree": agree, "disagree": disagree, "diffs": diffs,
            "median_ms": statistics.median(ms) if ms else None,
            "p95_ms": sorted(ms)[int(0.95 * (len(ms) - 1))] if ms else None}


def main(argv: list[str]) -> int:
    path = next((a for a in argv if not a.startswith("--")), ".flexie_translator_shadow.jsonl")
    p = Path(path)
    if not p.exists():
        print("no shadow log yet: run Flexie with FLEXIE_TRANSLATOR=shadow first")
        return 1
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        print("log is empty")
        return 1
    from core.router import IntentRouter
    router = IntentRouter()
    s = summarise(rows, lambda c: router.route(c.lower())[0])
    print(f"{s['n']} commands; verdicts: {s['kinds']}")
    if s["kinds"].get("none"):
        print(f"  model unavailable or timed out for {s['kinds']['none']} ({s['kinds']['none'] / s['n']:.0%})")
    print(f"verified commands: router agrees {s['agree']}, disagrees {s['disagree']}")
    if s["median_ms"] is not None:
        print(f"latency median {s['median_ms']} ms, p95 {s['p95_ms']} ms")
    for text, rint, cmd, tint in s["diffs"][: None if "--all" in argv else 25]:
        print(f"  {text!r}: router={rint}  translator={cmd!r} ({tint})")
    print("Review each disagreement; add the right answer to evals/tasks/paraphrase.jsonl before switching to 'on'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
