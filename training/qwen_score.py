"""Score saved translator predictions with the Flexie router (same rules as training.train_qwen eval).

  python -m training.qwen_score training/out/qwen17_predictions.json [-v]
"""
from __future__ import annotations

import json
import statistics
import sys


def score(path: str, verbose: bool = False) -> dict:
    from core.router import IntentRouter
    router = IntentRouter()
    data = json.loads(open(path, encoding="utf-8").read())
    print(f"{data['name']} ({data['base']}) on {data.get('device', '?')}")
    summary = {}
    for split, rows in data["splits"].items():
        ok = wrong = hand = 0
        lat, bad = [], []
        for r in rows:
            pred = r["pred"]
            lat.append(r["sec"])
            if pred.startswith("CMD:"):
                cmd = pred[4:].strip()
                intent = router.route(cmd)[0]
                good = intent in r["accept"] or (bool(r.get("command")) and cmd.lower() == r["command"].lower())
            else:
                kind = "agent" if pred.startswith("AGENT") else "chat" if pred.startswith("CHAT") else "inject" if pred.startswith("BLOCK") else "?"
                if split in ("test", "hard"):
                    good = kind == {"plan": "agent", "ask": "agent"}.get(r["intent"], r["intent"])
                else:
                    hand += 1                     # a hand-back is safe but not a correct action
                    continue
            ok += bool(good)
            if not good:
                wrong += 1
                bad.append((r["text"], pred))
        n = len(rows)
        s = sorted(lat)
        summary[split] = dict(n=n, correct=ok / n, wrong_action=wrong / n, handed_back=hand / n, median=statistics.median(lat), p95=s[int(.95 * (n - 1))])
        print(f"[{split}] n={n} correct={ok / n:.1%} wrong_action={wrong / n:.1%} handed_back={hand / n:.1%} median={statistics.median(lat):.3f}s p95={s[int(.95 * (n - 1))]:.3f}s")
        for t, p in bad[:20 if verbose else 6]:
            print(f"   MISS {t!r} -> {p!r}")
    return summary


if __name__ == "__main__":
    score(sys.argv[1], "-v" in sys.argv)
