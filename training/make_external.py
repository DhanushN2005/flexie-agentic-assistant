"""Add public datasets to the training mix (English only, licences recorded in training/DATA_SOURCES.md).

  python -I training/make_external.py          writes training/data/extras6.jsonl

Sources (downloaded as parquet into .tmp_audit/ext_*; read as plain data, no code from them is ever run):
  * CLINC150 "plus" (Larson et al. 2019, CC-BY-3.0): human-written assistant requests. Mapped to Flexie intents; "oos" and small
    talk intents become chat. Action rows are Laya-only (no canonical command to teach the translator), flagged laya_only.
  * deepset/prompt-injections (Apache-2.0): label 1 -> inject, label 0 -> chat; German rows are dropped.
"""
from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pyarrow.parquet as pq  # noqa: E402

random.seed(11)
OUT = ROOT / "training" / "data" / "extras6.jsonl"
CLINC_TO_FLEXIE = {
    "alarm": "alarm", "timer": "alarm", "weather": "weather", "calculator": "calc", "measurement_conversion": "convert", "exchange_rate": "convert",
    "translate": "translate", "todo_list": "todo_list", "todo_list_update": "todo_list", "shopping_list": "todo_list", "shopping_list_update": "todo_list",
    "reminder": "remind_me", "reminder_update": "remind_me", "definition": "dictionary", "tell_joke": "jokes", "play_music": "play_youtube",
    "next_song": "youtube", "change_volume": "media", "text": "comm", "make_call": "comm", "fun_fact": "facts",
    "what_can_i_ask_you": "awareness", "what_is_your_name": "awareness", "who_made_you": "awareness", "who_do_you_work_for": "awareness",
    "how_old_are_you": "awareness", "are_you_a_bot": "awareness",
    "yes": "chat", "no": "chat", "maybe": "chat", "greeting": "chat", "goodbye": "chat", "thank_you": "chat", "what_are_your_hobbies": "chat",
    "do_you_have_pets": "chat", "meaning_of_life": "chat", "flip_coin": "chat", "roll_dice": "chat", "where_are_you_from": "chat",
}
PER_INTENT = 40
OOS_CAP = 220
GERMAN = re.compile(r"\b(?:ich|der|die|das|und|nicht|ist|ein|eine|zu|mit|für|wie|was|sie|wir|auf|von|den)\b", re.I)


def english(t: str) -> bool:
    ascii_ratio = sum(c.isascii() for c in t) / max(1, len(t))
    return ascii_ratio > 0.97 and not GERMAN.search(t) and 3 <= len(t) <= 240


def clinc(rows: list[dict]) -> None:
    t = pq.read_table(ROOT / ".tmp_audit" / "ext_clinc" / "train.parquet")
    names = json.loads(t.schema.metadata[b"huggingface"])["info"]["features"]["intent"]["names"]
    by: dict[str, list[str]] = {}
    for text, i in zip(t.column("text").to_pylist(), t.column("intent").to_pylist(), strict=False):
        by.setdefault(names[i], []).append(text.strip())
    for name, flex in CLINC_TO_FLEXIE.items():
        texts = [x for x in dict.fromkeys(by.get(name, [])) if english(x)]
        random.shuffle(texts)
        for x in texts[:PER_INTENT]:
            act = flex != "chat"
            rows.append({"intent": flex, "command": "" if act else x, "paraphrases": [x], "laya_only": act, "source": "clinc150"})
    oos = [x for x in dict.fromkeys(by.get("oos", [])) if english(x)]
    random.shuffle(oos)
    for x in oos[:OOS_CAP]:
        rows.append({"intent": "chat", "command": x, "paraphrases": [x], "source": "clinc150-oos"})


def deepset(rows: list[dict]) -> None:
    t = pq.read_table(ROOT / ".tmp_audit" / "ext_deepset" / "train.parquet")
    n = 0
    for text, label in zip(t.column("text").to_pylist(), t.column("label").to_pylist(), strict=False):
        text = text.strip()
        if not english(text):
            continue
        if label != 1 and not text.endswith("?"):          # keep only real questions as benign chat; "generate X" style requests are ambiguous
            continue
        n += 1
        rows.append({"intent": "inject" if label == 1 else "chat", "command": text, "paraphrases": [text], "source": "deepset-prompt-injections"})
    print("deepset english rows:", n)


def main() -> None:
    rows: list[dict] = []
    clinc(rows)
    deepset(rows)
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding="utf-8")
    from collections import Counter
    print(len(rows), "rows", dict(Counter(r["intent"] for r in rows).most_common()))


if __name__ == "__main__":
    main()
