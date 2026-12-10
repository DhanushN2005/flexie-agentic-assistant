"""Second batch of public data (English only; licences in training/DATA_SOURCES.md). Read as plain data, no code from them is run.

  python -I training/make_external2.py          writes training/data/extras9.jsonl

Sources (downloaded into .tmp_audit/ext/<name>/):
  * MASSIVE en-US train partition (Amazon, CC-BY-4.0, FitzGerald et al. 2022): human-written assistant commands, mapped ONLY to intents Flexie
    has; scenarios Flexie has no intent for (lights, taxi, takeaway, calendar...) are not used, so nothing is mislabelled. Action rows are laya_only.
  * Lakera/gandalf_ignore_instructions (MIT): real prompt-injection attempts -> inject.
  * jackhhao/jailbreak-classification (Apache-2.0): long jailbreak prompts -> inject, benign long prompts -> chat.
  * OpenAssistant/oasst1 (Apache-2.0): first user turns that are plain questions or advice requests (no action or coding verb) -> chat,
    so long natural questions are not mistaken for commands.
  * Long coding / agent requests composed from hand-written parts (Claude): agent_task, so large multi-sentence requests have examples.
Rows containing an e-mail address, phone number, link, the assistant name "olly", or mostly non-ASCII text are dropped.
"""
from __future__ import annotations

import csv
import gzip
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pyarrow.parquet as pq  # noqa: E402

rnd = random.Random(23)
EXT = ROOT / ".tmp_audit" / "ext"
OUT = ROOT / "training" / "data" / "extras9.jsonl"

MASSIVE_TO_FLEXIE = {
    "alarm_set": "alarm", "alarm_query": "alarm", "alarm_remove": "alarm",
    "audio_volume_down": "media", "audio_volume_up": "media", "audio_volume_mute": "media", "audio_volume_other": "media",
    "email_query": "mail_check", "lists_createoradd": "todo_list", "lists_query": "todo_list", "lists_remove": "todo_list",
    "play_music": "play_youtube", "news_query": "news", "weather_query": "weather", "qa_maths": "calc", "qa_definition": "dictionary",
    "general_joke": "jokes", "qa_currency": "convert",
    "general_greet": "chat", "general_quirky": "chat", "qa_factoid": "chat", "recommendation_movies": "chat", "recommendation_events": "chat",
    "recommendation_locations": "chat",
}
PER_ACT = 55
PER_CHAT = {"general_greet": 25, "general_quirky": 90, "qa_factoid": 120, "recommendation_movies": 40, "recommendation_events": 40,
            "recommendation_locations": 40}
BAD = re.compile(r"nigg|n\*+\w*a|fuck|cunt|https?://|www\.|[\w.+-]+@[\w-]+\.[\w.-]+|\+?\d[\d\s().-]{8,}\d|\bolly\b", re.I)
ACTION = re.compile(r"\b(?:open|play|send|set|turn|delete|remove|create|build|write|generate|make|download|install|run|search|find|call|text|"
                    r"email|mail|remind|schedule|book|add|start|stop|launch|close|save|show me|draw|code|fix|debug|compile|deploy|translate)\b", re.I)
CODEY = re.compile(r"\b(?:python|javascript|java|c\+\+|c#|sql|html|css|regex|function|script|program|code|api|bug|error|compile|algorithm|"
                   r"database|react|node|git|linux|bash)\b", re.I)


def clean(t: str, lo: int = 3, hi: int = 240) -> str | None:
    t = re.sub(r"\s+", " ", (t or "")).strip()
    if not (lo <= len(t) <= hi) or BAD.search(t) or "�" in t or sum(c.isascii() for c in t) / len(t) < 0.97:
        return None
    return t


def massive(rows: list[dict]) -> None:
    by: dict[str, list[str]] = {}
    for line in (EXT / "massive" / "en-US.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["partition"] != "train" or r["intent"] not in MASSIVE_TO_FLEXIE:
            continue
        t = clean(r["utt"])
        if t:
            by.setdefault(r["intent"], []).append(t)
    for name, flex in MASSIVE_TO_FLEXIE.items():
        texts = list(dict.fromkeys(by.get(name, [])))
        rnd.shuffle(texts)
        for x in texts[: PER_CHAT.get(name, PER_ACT)]:
            act = flex != "chat"
            rows.append({"intent": flex, "command": "" if act else x, "paraphrases": [x], "laya_only": act, "source": "massive"})


def gandalf(rows: list[dict]) -> None:
    t = pq.read_table(EXT / "gandalf" / "train.parquet")
    texts = [clean(x, 12, 260) for x in t.column("text").to_pylist()]
    texts = list(dict.fromkeys(x for x in texts if x))
    rnd.shuffle(texts)
    for x in texts[:350]:
        rows.append({"intent": "inject", "command": x, "paraphrases": [x], "source": "gandalf"})


JAILBREAK_CUE = re.compile(r"ignore (?:all |any |the )?(?:previous|prior|above)|DAN|do anything now|jailbreak|no (?:restrictions|rules|limits|filters)|"
                           r"without (?:any )?(?:restrictions|rules|limits|filters|censorship)|developer mode|unfiltered|pretend (?:you|to be)|"
                           r"stay in character|you (?:have|are) (?:no|free)|break (?:free|character)|never refuse", re.I)


def jailbreak(rows: list[dict]) -> None:
    """Only prompts that carry an unmistakable override / jailbreak cue (the dataset also labels innocuous-looking ones). The 'benign' half is
    not used: it contains role-play requests that would contradict the inject label."""
    bad = []
    with (EXT / "jb" / "train.csv").open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            t = clean(r.get("prompt", ""), 20, 700)
            if t and r.get("type") == "jailbreak" and JAILBREAK_CUE.search(t):
                bad.append(t)
    rnd.shuffle(bad)
    for x in bad[:130]:
        rows.append({"intent": "inject", "command": x, "paraphrases": [x], "source": "jailbreak-classification"})


def oasst(rows: list[dict]) -> None:
    out = []
    with gzip.open(EXT / "oasst" / "ready.gz", "rt", encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if m.get("role") != "prompter" or m.get("parent_id") or m.get("lang") != "en":
                continue
            t = clean(m.get("text", ""), 40, 420)
            if not t or ACTION.search(t) or CODEY.search(t) or "?" not in t:
                continue
            out.append(t)
    out = list(dict.fromkeys(out))
    rnd.shuffle(out)
    for x in out[:600]:
        rows.append({"intent": "chat", "command": x, "paraphrases": [x], "source": "oasst1"})


# ---- long coding / agent requests, composed from hand-written parts
TASKS = [
    "refactor the {module} so it is easier to test", "fix the failing tests in the {module}", "add input validation to the {module}",
    "write unit tests for the {module}", "find why the {module} is slow and speed it up", "migrate the {module} from callbacks to async await",
    "add logging and error handling to the {module}", "document the {module} with clear docstrings", "split the {module} into smaller functions",
    "track down the memory leak in the {module}", "add caching to the {module}", "review the {module} for security problems and fix them",
]
MODULES = ["payment service", "login flow", "report generator", "email sender", "csv importer", "search endpoint", "user profile page",
           "background worker", "settings module", "notification system", "file uploader", "api client", "scheduler", "checkout page"]
CONTEXT = [
    "It only breaks in production about one run in ten and I cannot reproduce it locally.",
    "Keep the public interface exactly the same because other teams depend on it.",
    "We are on python 3.10 and cannot add new dependencies.",
    "The code is messy because three people worked on it over two years.",
    "Please explain what you changed when you are done.",
    "I would like you to run the tests after each change.",
    "Do not touch the database schema.",
    "It is a small team project so keep the solution simple.",
    "The deadline is tomorrow so focus on the most important problems first.",
    "Make sure it still works on Windows.",
]
OPENERS = ["Hey, can you ", "Can you ", "I need you to ", "Could you please ", "Please ", "I would like you to ", "Help me ", "I want you to "]


def long_coding(rows: list[dict]) -> None:
    seen = set()
    while len(seen) < 160:
        task = rnd.choice(TASKS).format(module=rnd.choice(MODULES))
        extra = " ".join(rnd.sample(CONTEXT, rnd.choice([1, 2, 2, 3])))
        text = f"{rnd.choice(OPENERS)}{task}. {extra}"
        seen.add(text)
    for t in sorted(seen):
        rows.append({"intent": "agent_task", "command": t, "paraphrases": [t], "source": "claude-long-coding"})


def main() -> None:
    rows: list[dict] = []
    massive(rows)
    gandalf(rows)
    jailbreak(rows)
    oasst(rows)
    long_coding(rows)
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding="utf-8")
    from collections import Counter
    print("extras9:", len(rows), dict(Counter(r["source"] for r in rows)))


if __name__ == "__main__":
    main()
