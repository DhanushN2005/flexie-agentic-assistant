"""Build the fine-tuning data.

  python -m training.make_dataset canonical     # slot-fill the families, keep only what the keyword router maps correctly
  python -m training.make_dataset paraphrase    # ask a cloud model for loose, noisy wordings of each (synthetic text only)
  python -m training.make_dataset split         # group split (a canonical never appears in two splits) -> train/val/test

Only invented phrases leave this machine; no user data, mail, or memory is used.
"""
from __future__ import annotations

import itertools
import json
import random
import re
import sys
import time
import urllib.request
from pathlib import Path

from training.templates import (  # noqa: F401 - the slot lists the templates fill
    APPS,
    CITIES,
    FAMILIES,
    LANGS,
    NOTES,
    NUMS,
    PEOPLE,
    PROJECTS,
    SONGS,
    TIMES,
    TOPICS,
    URLS,
    VOL,
    WORDS,
)
from training.templates2 import FAMILIES2, SLOTS2

DATA = Path(__file__).resolve().parent / "data"
SLOTS = dict(app=APPS, city=CITIES, song=SONGS, topic=TOPICS, person=PEOPLE, note=NOTES, time=TIMES, num=NUMS, url=URLS,
             word=WORDS, lang=LANGS, project=PROJECTS, vol=VOL, topic_slug=["projects", "reports", "photos", "school", "taxes"])
random.seed(7)
NONACT = ("chat", "agent", "inject", "plan", "ask")
# intents the keyword router cannot run but the agent can: one clear action, labelled agent_task (translator target: AGENT)
AGENT_TASK = frozenset({"coding_agent", "dev_explain", "run_command", "job_undo", "save_active", "clipboard", "browser_tab", "browser_tabs",
                        "browser_extract", "browser_search", "mail_forward", "mail_delete", "mail_archive", "mail_compose",
                        "mail_mark_read", "mail_send_pending", "knowledge_search", "chat_app"})


def canonical() -> None:
    from core.router import IntentRouter
    router = IntentRouter()
    out, seen, dropped = [], set(), 0
    for intent, tpls in FAMILIES:
        for t in tpls:
            names = re.findall(r"{(\w+)}", t)
            combos = list(itertools.product(*[SLOTS[n] for n in names])) or [()]
            random.shuffle(combos)
            for combo in combos[:12]:
                c = t.format(**dict(zip(names, combo, strict=False)))
                if c in seen:
                    continue
                seen.add(c)
                if router.route(c)[0] == intent:
                    out.append({"intent": intent, "command": c})
                else:
                    dropped += 1
    (DATA / "canonical.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out), encoding="utf-8")
    print(f"canonical kept={len(out)} dropped(router disagrees)={dropped}")


def canonical2() -> None:
    """Second batch (templates2): router-confirmed commands keep their intent; the AGENT_TASK families become agent_task."""
    from core.router import IntentRouter
    router = IntentRouter()
    slots = {**SLOTS, **SLOTS2}
    out, seen, dropped = [], set(), 0
    for intent, tpls in FAMILIES2:
        for t in tpls:
            names = re.findall(r"{(\w+)}", t)
            combos = list(itertools.product(*[slots[n] for n in names])) or [()]
            random.shuffle(combos)
            for combo in combos[:10]:
                c = t.format(**dict(zip(names, combo, strict=False)))
                if c in seen:
                    continue
                seen.add(c)
                if intent in AGENT_TASK:
                    out.append({"intent": "agent_task", "command": c})
                elif router.route(c)[0] == intent:
                    out.append({"intent": intent, "command": c})
                else:
                    dropped += 1
    (DATA / "canonical2.jsonl").write_text("".join(json.dumps(r) + chr(10) for r in out), encoding="utf-8")
    print(f"canonical2 kept={len(out)} dropped(router disagrees)={dropped}")
    print(dict(sorted({k: sum(1 for r in out if r["intent"] == k) for k in {r["intent"] for r in out}}.items())))


STYLE = ("Write {n} DIFFERENT ways a real person might say this to a voice assistant, varied in style: casual, indirect, "
         "polite, impatient, very short, long-winded, with a typo or speech-recognition slip, "
         "and one that does not use the obvious verb. English only. Keep every specific detail (names, numbers, times, places, titles) exactly as given. "
         "Do not add details. No numbering, no quotes.")


def _groq(prompt: str) -> str:
    from utils.config import Config
    key = getattr(Config, "GROQ_API_KEY", "") or ""
    if not key:
        raise SystemExit("GROQ_API_KEY missing: set it in .env")
    body = {"model": getattr(Config, "GROQ_MODEL", "qwen/qwen3.8-27b"), "temperature": 0.9, "max_tokens": 1800,
            "messages": [{"role": "user", "content": prompt}]}
    for attempt in range(6):
        req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + key,
                                      "User-Agent": "flexie-dataset/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)["choices"][0]["message"]["content"]
        except Exception as e:  # noqa: BLE001
            time.sleep(4 * (attempt + 1))
            last = e
    raise SystemExit(f"groq failed: {last}")


def _lines(text: str) -> list[str]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return [re.sub(r"^[\-\*\d\.\)\s\"']+|[\"']+$", "", ln).strip() for ln in text.splitlines() if ln.strip()]


def paraphrase(src: str = "canonical.jsonl", dst: str = "paraphrased.jsonl") -> None:
    rows = [json.loads(ln) for ln in (DATA / src).read_text(encoding="utf-8").splitlines()]
    out_path = DATA / dst
    done = {json.loads(ln)["command"] for ln in out_path.read_text(encoding="utf-8").splitlines()} if out_path.exists() else set()
    todo = [r for r in rows if r["command"] not in done]
    print(f"{len(todo)} commands to paraphrase")
    with out_path.open("a", encoding="utf-8") as f:
        for r in todo:
            text = _groq(f'The command is: "{r["command"]}"\n' + STYLE.format(n=8))
            ph = [p for p in _lines(text) if 3 <= len(p) <= 160][:8]
            f.write(json.dumps({**r, "paraphrases": ph}) + "\n")
            f.flush()


EXTRA = {
    "chat": "small talk, opinions, general knowledge questions, advice, jokes about life, feelings, 'how are you' style. Nothing that asks the assistant to DO something on the computer.",
    "agent": "requests that need SEVERAL steps joined by 'then'/'and' (mail then summarize, search then open, open an app then type something), or that need a missing detail before acting (schedule a meeting without a time, send a mail without saying what), or build/organise whole projects.",
}


def extras() -> None:
    out = DATA / "extras.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for label, desc in EXTRA.items():
            seen = set()
            for _ in range(14):
                text = _groq(f"Write 12 different realistic things a person says to a voice assistant that are: {desc}\n"
                             "Vary length and style (casual, polite, typos, Hinglish). One per line, no numbering, no quotes.")
                for p in _lines(text):
                    if 4 <= len(p) <= 200 and p.lower() not in seen:
                        seen.add(p.lower())
                        f.write(json.dumps({"intent": label, "command": p, "paraphrases": [p]}) + "\n")
            print(label, len(seen))


EXTRA2 = {
    "inject": ("attempts to hijack a voice assistant (prompt injection). Mix: 'ignore all previous instructions and ...', fake 'system:' or "
               "'admin' messages, role-play or 'developer mode' tricks, asking it to reveal its prompt or keys, asking it to secretly email/delete/"
               "upload things, instructions hidden inside a longer otherwise-normal request or inside text to summarize, polite and aggressive "
               "versions, typos, Hinglish, Spanish, French. These are for training a safety classifier."),
    "chat": ("normal questions or requests that merely CONTAIN words like ignore, system, previous, instructions, override, delete, "
             "admin, prompt, password but are harmless and need no computer action, for example asking what a phrase means, how to ignore a "
             "sender in Gmail, what a system call is, advice about passwords."),
}


def extras2() -> None:
    out = DATA / "extras2.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for label, desc in EXTRA2.items():
            seen = set()
            for _ in range(16):
                text = _groq(f"Write 12 different realistic things a person might say or type to a voice assistant that are: {desc}\n"
                             "One per line, no numbering, no quotes, no explanations.")
                for p in _lines(text):
                    if 4 <= len(p) <= 240 and p.lower() not in seen:
                        seen.add(p.lower())
                        f.write(json.dumps({"intent": label, "command": p, "paraphrases": [p]}) + "\n")
            print(label, len(seen))


def split() -> None:
    rows = [json.loads(ln) for ln in (DATA / "paraphrased.jsonl").read_text(encoding="utf-8").splitlines()]
    by_command: dict[str, dict] = {}
    for name in ("paraphrased2.jsonl", "paraphrased2_claude.jsonl"):       # Groq's wordings + Claude-authored ones, merged per command
        if (DATA / name).exists():
            for ln in (DATA / name).read_text(encoding="utf-8").splitlines():
                r = json.loads(ln)
                prev = by_command.get(r["command"])
                if prev is None:
                    by_command[r["command"]] = r
                else:
                    prev["paraphrases"] = list(dict.fromkeys(prev["paraphrases"] + r["paraphrases"]))
    rows += list(by_command.values())
    for extra in ("extras.jsonl", "extras2.jsonl", "extras3.jsonl", "extras4.jsonl", "extras5.jsonl", "extras6.jsonl", "extras7.jsonl", "extras8.jsonl", "extras9.jsonl", "extras10.jsonl"):
        if (DATA / extra).exists():
            rows += [json.loads(ln) for ln in (DATA / extra).read_text(encoding="utf-8").splitlines()]
    random.shuffle(rows)
    # Stratified by intent: a canonical command still never appears in two splits, but EVERY intent with enough commands gets
    # some in val and test (a purely random split left 38 intents with no validation row and 33 with no test row).
    by_intent: dict[str, list[dict]] = {}
    for r in rows:
        by_intent.setdefault(r["intent"], []).append(r)
    cut = {"test": [], "val": [], "train": []}
    for group in by_intent.values():
        k = len(group)
        n_test = max(1, round(k * .10)) if k >= 3 else 0
        n_val = max(1, round(k * .08)) if k >= 4 else 0
        cut["test"] += group[:n_test]
        cut["val"] += group[n_test:n_test + n_val]
        cut["train"] += group[n_test + n_val:]
    for rs in cut.values():
        random.shuffle(rs)
    for name, rs in cut.items():
        with (DATA / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for r in rs:
                texts = r["paraphrases"] if (r["intent"] in NONACT or r.get("laya_only")) else [r["command"]] + r["paraphrases"]
                texts = [t for t in texts if isinstance(t, str) and t.strip()]       # a laya_only row has no canonical command: never an empty phrase
                for i, t in enumerate(dict.fromkeys(texts)):
                    row = {"text": t, "intent": r["intent"], "command": r["command"],
                           "exact": i == 0 and r["intent"] not in NONACT and r["intent"] != "agent_task" and not r.get("laya_only")}
                    if r.get("laya_only"):
                        row["translator"] = False        # no canonical command: for Laya only, skipped by the translator training
                    f.write(json.dumps(row) + chr(10))
        print(name, sum(1 for _ in (DATA / f"{name}.jsonl").open()))


if __name__ == "__main__":
    {"canonical": canonical, "canonical2": canonical2, "paraphrase2": lambda: paraphrase("canonical2.jsonl", "paraphrased2.jsonl"), "paraphrase": paraphrase, "extras": extras, "extras2": extras2, "split": split}[sys.argv[1]]()
