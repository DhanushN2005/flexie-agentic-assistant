"""Add the user's REAL phrases (private usage history) to the training data, keeping part of them as an honest holdout.

  PYTHONPATH=. python -m training.real_data        writes training/data/extras10.jsonl  (goes through make_dataset split)
                                                   and training/data_private/real_holdout.jsonl (never trained on)

Sources (read-only, local): training/data_private/real_phrases.jsonl and data/traces.db (queries whose run succeeded).
A phrase is used only if the keyword router maps it, confidently (>= 0.9), to an intent the dataset has, so a label is never
guessed. Rows with an e-mail, phone number, link, long digit run, secret-looking word or a non-ASCII majority are dropped.
60% of the distinct phrases (chosen by a hash, so the split never changes) go to training; 40% are the holdout that
training/clean_data.py removes from every split and training/audit_data.py checks. Nothing here leaves the machine.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = ROOT / "training" / "data"
PRIVATE = ROOT / "training" / "data_private"
SKIP_INTENTS = {"conversational", "search", "social", "memory", "mail_send_pending"}          # fallbacks / ambiguous: not a reliable label
PII = re.compile(r"https?://|www\.|[\w.+-]+@[\w-]+\.[\w.-]+|\+?\d[\d\s().-]{7,}\d|\d{5,}|password|passwd|\bpin\b|otp|api[ _-]?key|token|secret|\bolly\b", re.I)


def _clean(t: str) -> str | None:
    t = re.sub(r"\s+", " ", t or "").strip()
    if not (3 <= len(t) <= 260) or PII.search(t) or sum(c.isascii() for c in t) / len(t) < 0.97:
        return None
    return t


def _bucket(t: str) -> str:
    return "train" if int(hashlib.sha1(t.lower().encode()).hexdigest(), 16) % 10 < 6 else "holdout"


def main() -> None:
    from core.router import IntentRouter
    from training.laya_schema import INTENT_DOMAIN
    router = IntentRouter()
    known = {json.loads(x)["intent"] for x in (ROOT / "training" / "data_clean" / "train.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()}
    known |= set(INTENT_DOMAIN)
    cand: dict[str, str] = {}
    for line in (PRIVATE / "real_phrases.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        t = _clean(r["text"])
        if t and r.get("status") == "success" and r.get("conf", 0) >= 0.9 and r["router"] in known and r["router"] not in SKIP_INTENTS:
            cand[t.lower()] = r["router"]
    try:
        con = sqlite3.connect(f"file:{ROOT / 'data' / 'traces.db'}?mode=ro", uri=True)
        for (q, outcome, fb) in con.execute("select query, outcome, feedback from traces"):
            t = _clean(q or "")
            if not t or outcome != "success" or (fb is not None and fb < 0) or t.lower() in cand:
                continue
            intent, conf = router.route(t)[:2]
            if conf >= 0.9 and intent in known and intent not in SKIP_INTENTS:
                cand[t.lower()] = intent
        con.close()
    except sqlite3.Error as e:
        print("traces.db not used:", e)
    originals = {}
    for line in (PRIVATE / "real_phrases.jsonl").read_text(encoding="utf-8").splitlines():
        t = _clean(json.loads(line)["text"])
        if t:
            originals[t.lower()] = t
    train_rows, hold = [], []
    for low, intent in sorted(cand.items()):
        text = originals.get(low, low)
        row = {"intent": intent, "command": text, "paraphrases": [text], "source": "real-usage", "laya_only": True}
        if _bucket(low) == "train":
            train_rows.append(row)
        else:
            hold.append({"text": text, "intent": intent})
    (DATA / "extras10.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in train_rows), encoding="utf-8")
    (PRIVATE / "real_holdout.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in hold), encoding="utf-8")
    print(f"real phrases usable: {len(cand)} -> train {len(train_rows)}, holdout {len(hold)}")
    print("train per intent:", dict(Counter(r["intent"] for r in train_rows).most_common()))


if __name__ == "__main__":
    main()
