"""Fast local translator: a small fine-tuned model turns a loose phrase into ONE exact Flexie command.

It answers in four shapes (the same ones it is trained on, see training/train_qwen.py):
    CMD: <exact command>   -> verified against the keyword router, then run through the same bridge the agent uses
    AGENT                  -> several steps or a missing detail: the cloud agent loop takes over
    CHAT                   -> not a task: the normal chat path answers
    BLOCK                  -> an attempt to override Flexie's rules: refuse

The model is never trusted. A ``CMD`` is used only when ALL of these hold:
    * the router maps the command to a real intent with confidence >= VERIFY_CONFIDENCE (a made-up command cannot pass);
    * the command is short, one line, and contains no second command (``then``, ``;``, ``&&``);
    * the words the user gave that matter (numbers, names, quoted text) survive into the command, so "volume 40" can never
      become "volume 100" and "call mom" can never become "call dad";
    * irreversible / sending / spending intents still go through the danger gate (``run_command`` forces the confirmation).
Anything else falls through to the cloud agent or the old keyword path, unchanged.

Switch: FLEXIE_TRANSLATOR=off|shadow|on (default off). ``shadow`` translates in the background and only logs what it would
        have done next to the keyword router's choice (``.flexie_translator_shadow.jsonl``, summarised by
        ``python -m evals.translator_shadow_report``); nothing the user sees changes.
Install: ``python -m training.install_translator`` builds the Ollama model from the trained adapter.
Model:  FLEXIE_TRANSLATOR_MODEL (default "flexie-translator"), served by the local Ollama.
Light:  FLEXIE_TRANSLATOR_KEEP_ALIVE (default 2m, then the model leaves memory) and FLEXIE_TRANSLATOR_THREADS (default 2).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from typing import NamedTuple

logger = logging.getLogger("Flexie.Translator")

VERIFY_CONFIDENCE = 0.9
TIMEOUT_SECONDS = 2.5          # a slow local model must never make a command wait: fall through instead


class Verdict(NamedTuple):
    kind: str          # cmd | agent | chat | block | none
    command: str = ""
    seconds: float = 0.0
    why: str = ""


_AUTO_CACHE = {"ts": 0.0, "available": False}


def _local_translator_ready(host: str | None = None) -> bool:
    """Cached 60s probe checking whether local Ollama has the translator model loaded."""
    now = time.monotonic()
    if now - _AUTO_CACHE["ts"] < 60.0:
        return _AUTO_CACHE["available"]
    base = host or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    if not base.startswith("http"):
        base = "http://" + base
    target = model_name()
    ok = False
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=0.4) as r:
            names = [m.get("name", "") for m in json.load(r).get("models", [])]
            ok = any(n == target or n.startswith(target + ":") for n in names)
    except Exception:
        ok = False
    _AUTO_CACHE["ts"] = now
    _AUTO_CACHE["available"] = ok
    return ok


SHADOW_LOG = ".flexie_translator_shadow.jsonl"     # local only, git-ignored


def mode() -> str:
    """off | shadow | on. ``auto`` is ``on`` when the local model is installed, else ``off``."""
    val = os.environ.get("FLEXIE_TRANSLATOR", "off").strip().lower()
    if val in ("1", "on", "true", "yes"):
        return "on"
    if val == "shadow":
        return "shadow"
    if val == "auto" and _local_translator_ready():
        return "on"
    return "off"


def model_name() -> str:
    return os.environ.get("FLEXIE_TRANSLATOR_MODEL", "flexie-translator").strip() or "flexie-translator"


def _prompt(text: str) -> str:
    return f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"


def _threads() -> int:
    try:
        return max(1, int(os.environ.get("FLEXIE_TRANSLATOR_THREADS", "2")))
    except ValueError:
        return 2


def _chat(text: str, host: str | None = None) -> str:
    """One call to the local model. Raises on any failure; the caller turns that into 'none'."""
    host = host or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    if not host.startswith("http"):
        host = "http://" + host
    body = {"model": model_name(), "prompt": _prompt(text), "raw": True, "stream": False,
            "keep_alive": os.environ.get("FLEXIE_TRANSLATOR_KEEP_ALIVE", "2m"),       # unloaded from memory 2 minutes after the last use
            "options": {"temperature": 0, "num_predict": 40, "num_ctx": 512, "num_thread": _threads(), "stop": ["<|im_end|>"]}}
    req = urllib.request.Request(host + "/api/generate", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
        return json.load(r).get("response", "")


_SECOND_COMMAND = re.compile(r"(?:\bthen\b|\band then\b|\bafter that\b|;|&&|\|\||\n)", re.I)
_KEEP = re.compile(r"\d+(?:[.:]\d+)?|\"[^\"]+\"|'[^']+'", re.I)


def _anchors(text: str) -> set[str]:
    """Numbers and quoted strings in the user's words: the details a rewrite must not change."""
    return {m.group(0).strip("\"'").lower() for m in _KEEP.finditer(text or "")}


_TIME_WORDS = frozenset(
    "today tomorrow tonight yesterday monday tuesday wednesday thursday friday saturday sunday am pm morning afternoon "
    "evening noon midnight week weekend month year hour hours minute minutes".split())
_PEOPLE_WORDS = frozenset(
    "boss mom mum dad mother father team wife husband brother sister son daughter friend friends everyone everybody "
    "manager colleague colleagues client customer".split())
_PAYLOAD = re.compile(r"\b(?:saying|that says|to say|about|for|message|note|titled|called|named)\b\s+(.+)$", re.I)
_STOP = frozenset("a an the to of and or in on at for my me i you your it is be this that with from".split())
_WORD = re.compile(r"[a-z0-9]+")


def _user_numbers(text: str) -> set[float]:
    """Every number the user said, as digits or words ('one hundred' -> 100)."""
    from utils.voice_parse import parse_number
    low = (text or "").lower()
    found = {float(m.group(0)) for m in re.finditer(r"\d+(?:\.\d+)?", low)}
    run: list[str] = []
    for tok in _WORD.findall(low) + [""]:
        if tok and (parse_number(tok) is not None and not tok.isdigit() and tok not in ("a", "an") or tok in ("hundred", "thousand", "and") and run):
            run.append(tok)
            continue
        if run:
            val = parse_number(" ".join(run))
            if val is not None:
                found.add(float(val))
            run = []
    return found


def _close(word: str, words: set[str]) -> bool:
    import difflib
    return word in words or bool(difflib.get_close_matches(word, words, n=1, cutoff=0.8))


def invented_detail(user_text: str, command: str) -> str:
    """A detail the command contains but the user never gave ('' when there is none).

    A small model fills gaps with plausible guesses ("remind me to meet tomorrow at 5 pm", "email my boss"). A guessed
    number, time, person or message body is worse than asking, so such a command is handed to the agent instead."""
    user_words = set(_WORD.findall((user_text or "").lower()))
    low = (command or "").lower()
    nums = _user_numbers(user_text)
    for m in re.finditer(r"\d+(?:\.\d+)?", low):
        if float(m.group(0)) not in nums:
            return f"number {m.group(0)}"
    for w in _WORD.findall(low):
        if (w in _TIME_WORDS or w in _PEOPLE_WORDS) and not _close(w, user_words):
            return f"'{w}'"
    p = _PAYLOAD.search(low)
    if p:
        body = [w for w in _WORD.findall(p.group(1)) if w not in _STOP and not w.isdigit()]
        novel = [w for w in body if not _close(w, user_words)]
        if body and len(novel) * 2 > len(body):
            return f"message text '{p.group(1).strip()}'"
    return ""


def verify(user_text: str, command: str, route) -> tuple[bool, str]:
    """(ok, reason). ``route`` is a callable command -> (intent, confidence)."""
    command = (command or "").strip()
    if not command or len(command) > 200 or "\n" in command:
        return False, "empty or too long"
    if _SECOND_COMMAND.search(command):
        return False, "contains a second command"
    try:
        intent, conf = route(command)
    except Exception as e:  # noqa: BLE001
        return False, f"router failed: {e}"
    if intent == "conversational" or conf < VERIFY_CONFIDENCE:
        return False, f"router does not recognise it ({intent} {conf:.2f})"
    low = command.lower()
    for a in _anchors(user_text):
        if a not in low and not (a.isdigit() and re.search(rf"\b{re.escape(a)}\b", low)):
            return False, f"detail '{a}' from the user is missing in the command"
    made_up = invented_detail(user_text, command)
    if made_up:
        return False, f"the command adds {made_up}, which the user did not say"
    return True, intent


def parse(raw: str) -> tuple[str, str]:
    t = (raw or "").strip()
    if t.upper().startswith("CMD:"):
        return "cmd", t[4:].strip()
    head = t.split()[0].upper().strip(".:") if t else ""
    return {"AGENT": "agent", "CHAT": "chat", "BLOCK": "block"}.get(head, "none"), ""


def translate(text: str, route, chat=_chat) -> Verdict:
    """Ask the local model and verify its answer. Never raises; any failure is ``none`` (fall through)."""
    t0 = time.monotonic()
    try:
        raw = chat(text)
    except Exception as e:  # noqa: BLE001
        return Verdict("none", seconds=time.monotonic() - t0, why=f"model unavailable: {type(e).__name__}")
    dt = time.monotonic() - t0
    kind, command = parse(raw)
    if kind == "cmd":
        ok, why = verify(text, command, route)
        return Verdict("cmd" if ok else "agent", command if ok else "", dt, why if not ok else "verified")
    return Verdict(kind, "", dt, "model verdict")


def log_shadow(text: str, verdict: Verdict, router_intent: str, router_conf: float, path: str = SHADOW_LOG) -> None:
    """One line per command: what the translator would have done next to what the keyword router chose."""
    try:
        entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text, "router": [router_intent, round(router_conf, 2)],
                 "kind": verdict.kind, "command": verdict.command, "ms": round(verdict.seconds * 1000), "why": verdict.why}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        logger.debug("translator shadow log failed: %s", e)
