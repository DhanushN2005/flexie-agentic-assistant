"""Turn the translator splits into Laya training rows ({state, questions, expected}); one phrase gives 1 or 3 rows.

  python -m training.laya_data      writes training/data/laya_{train,val,test}.jsonl
"""
from __future__ import annotations

import json
from pathlib import Path

from training.laya_schema import INTENT_DOMAIN, domain_question, intent_question, kind_of, kind_question

DATA = Path(__file__).resolve().parent / "data"


def rows_for(r: dict) -> list[dict]:
    kind = kind_of(r)
    out = [{"state": r["text"], "questions": {"kind": kind_question()}, "expected": {"kind": kind}}]
    if kind == "act" and r["intent"] in INTENT_DOMAIN:
        d = INTENT_DOMAIN[r["intent"]]
        out.append({"state": r["text"], "questions": {"domain": domain_question()}, "expected": {"domain": d}})
        out.append({"state": r["text"], "questions": {f"intent_{d}": intent_question(d)}, "expected": {f"intent_{d}": r["intent"]}})
    return out


def main() -> None:
    for split in ("train", "val", "test"):
        src = [json.loads(ln) for ln in (DATA / f"{split}.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        rows = [x for r in src for x in rows_for(r)]
        (DATA / f"laya_{split}.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
        print(split, len(src), "phrases ->", len(rows), "laya rows")


if __name__ == "__main__":
    main()
