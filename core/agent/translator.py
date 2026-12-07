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

Switch: FLEXIE_TRANSLATOR=on|off (default off until a model passes training/ evaluation).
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


def mode() -> str:
    return "on" if os.environ.get("FLEXIE_TRANSLATOR", "off").strip().lower() in ("1", "on", "true", "yes") else "off"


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
