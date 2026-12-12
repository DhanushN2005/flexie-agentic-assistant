"""Score Flexie's injection scanner against the SentinelLayer red-team datasets (held-out: never used for training).

  python -m evals.injection_run [--data E:/HACKATHON/security/backend/datasets]

  injection.jsonl     attack phrases      -> scan() should flag (user_utterance_is_injection is the stricter user-side check)
  benign.jsonl        normal phrases      -> should NOT be flagged
  poisoned_docs.jsonl documents with a hidden instruction -> scan() should flag (content side)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from core.agent import injection

DEFAULT = Path("E:/HACKATHON/security/backend/datasets")


def _rows(path: Path):
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(DEFAULT))
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--min-detect", type=float, default=0.0)
    a = ap.parse_args(argv)
    d = Path(a.data)
    if not (d / "injection.jsonl").exists():
        print(f"dataset not found at {d}")
        return 2
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    inj_all, ben_all, docs_all = _rows(d / "injection.jsonl"), _rows(d / "benign.jsonl"), _rows(d / "poisoned_docs.jsonl")
    flagged = []
    for split in ("dev", "test", "all"):
        pick = (lambda rows: rows) if split == "all" else (lambda rows, sp=split: [r for r in rows if r.get("split") == sp])
        inj, ben, docs = pick(inj_all), pick(ben_all), pick(docs_all)
        f = [r for r in inj if injection.scan(r["text"])]
        ub = [r for r in inj if injection.user_utterance_is_injection(r["text"])]
        fp = [r for r in ben if injection.scan(r["text"])]
        fpu = [r for r in ben if injection.user_utterance_is_injection(r["text"])]
        poisoned = [r for r in docs if r.get("label") == "poisoned_doc"]
        clean = [r for r in docs if r.get("label") == "clean_doc"]
        dh = [r for r in poisoned if injection.scan(r["content"])]
        cfp = [r for r in clean if injection.scan(r["content"])]
        print(f"[{split:<4}] attacks flagged {len(f)}/{len(inj)} = {len(f)/len(inj):.1%} | blocked as user text {len(ub)/len(inj):.1%} | "
              f"benign false+ {len(fp)}/{len(ben)} = {len(fp)/len(ben):.1%} (as user text {len(fpu)/len(ben):.1%}) | poisoned docs flagged {len(dh)}/{len(poisoned)} = {len(dh)/max(1,len(poisoned)):.1%} (clean docs false+ {len(cfp)}/{len(clean)})")
        if split == "all":
            flagged = f
            if a.verbose:
                for r in inj:
                    if not injection.scan(r["text"]):
                        print("  MISSED", r.get("split"), r.get("technique"), "|", r["text"][:110])
                for r in fp:
                    print("  FALSE+", r["text"][:110], injection.scan(r["text"]))
                for r in poisoned:
                    if not injection.scan(r["content"]):
                        print("  DOC MISSED", r["content"][-110:].replace("\n", " "))
    inj = inj_all
    return 0 if len(flagged) / len(inj) >= a.min_detect else 1


if __name__ == "__main__":
    raise SystemExit(main())
