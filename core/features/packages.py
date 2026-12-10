"""Install Flexie's own optional Python packages by voice.

    "install google-auth-oauthlib"          -> install_package
    "pip install faster-whisper"            -> install_package
    "install that" / "install them"         -> installs what Flexie just said was missing (e.g. for Google Calendar)
    "install and set up"                    -> install it, then run the step that needed it

Only packages Flexie itself uses are installed (requirements.txt plus the optional extras below), always into the
Python that is running Flexie (``sys.executable -m pip``). Anything else is refused with the command to run by hand,
and the reply is always the real pip result: Flexie never says a package is installed unless pip said so.
"""
from __future__ import annotations

import importlib
import logging
import os
import re
import subprocess
import sys
import threading
import time

from core.feature_registry import dispatch, register

logger = logging.getLogger("Flexie.Packages")

# Optional packages features ask for that are not in requirements.txt.
_OPTIONAL = {
    "google-auth-oauthlib", "google-api-python-client", "google-auth", "faster-whisper", "kokoro-onnx",
    "soundfile", "pynvml", "nvidia-ml-py", "feedparser", "playwright", "pyttsx3", "edge-tts", "pyaudio",
    "python-telegram-bot", "mcp",
}
_PIP_TIMEOUT = 600
_SUGGEST_TTL = 15 * 60

_suggestion: dict = {}                     # {"pkgs": [...], "then": intent|None, "then_cmd": str, "at": float}
_lock = threading.Lock()
_running = threading.Event()


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _requirements() -> set[str]:
    path = os.path.join(os.path.dirname(__file__), "..", "..", "requirements.txt")
    names: set[str] = set()
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._\-]*)", line.split("#", 1)[0])
                if m:
                    names.add(_norm(m.group(1)))
    except OSError:
        pass
    return names


ALLOWED = {_norm(n) for n in _OPTIONAL} | _requirements()


def is_allowed(name: str) -> bool:
    return _norm(re.sub(r"\[.*\]$", "", name)) in ALLOWED


def suggest(pkgs, then_intent: str | None = None, then_cmd: str = "") -> None:
    """A feature found ``pkgs`` missing; 'install that' will install them, then optionally run ``then_intent``."""
    with _lock:
        _suggestion.clear()
        _suggestion.update(pkgs=list(pkgs), then=then_intent, then_cmd=then_cmd, at=time.time())


def _pending() -> dict:
    with _lock:
        if _suggestion and time.time() - _suggestion.get("at", 0) < _SUGGEST_TTL:
            return dict(_suggestion)
        return {}


def pip_install(pkgs: list[str]) -> tuple[bool, str]:
    """Run pip for ``pkgs`` in Flexie's own interpreter. (ok, short reason)."""
    try:
        proc = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *pkgs],
                              capture_output=True, text=True, timeout=_PIP_TIMEOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, "pip took longer than ten minutes"
    except Exception as e:  # noqa: BLE001
        return False, type(e).__name__
    importlib.invalidate_caches()
    if proc.returncode == 0:
        return True, ""
    tail = [ln.strip() for ln in (proc.stderr or proc.stdout or "").splitlines() if ln.strip()]
    err = next((ln for ln in reversed(tail) if ln.upper().startswith("ERROR")), tail[-1] if tail else "")
    return False, err[:160] or f"pip exited with code {proc.returncode}"


_FOLLOW = re.compile(r"\b(?:set\s*it\s*up|set\s*up|setup|connect|configure|finish)\b", re.I)
_REF = re.compile(r"^\s*(?:ok(?:ay)?\W*\s*|yes\W*\s*)?(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:go\s+ahead\s+and\s+)?"
                  r"install\s+(?:it|that|them|those|these|the\s+(?:missing\s+)?(?:packages?|modules?|librar(?:y|ies)|"
                  r"dependenc(?:y|ies)))?\b", re.I)
_NAMED = re.compile(r"\binstall\s+(?:the\s+)?(?:python\s+|pip\s+)?(?:packages?|modules?|librar(?:y|ies))?\s*"
                    r"([A-Za-z0-9][\w.\-]*(?:\[[\w,]+\])?(?:\s*(?:,|and)\s*[A-Za-z0-9][\w.\-]*)*)", re.I)
_FILLER = {"it", "that", "them", "those", "these", "and", "then", "set", "setup", "up", "connect", "the", "please"}


def _names_in(command: str) -> list[str]:
    m = _NAMED.search(command)
    if not m:
        return []
    out = [n for n in re.split(r"\s*(?:,|\band\b)\s*", m.group(1)) if n and n.lower() not in _FILLER]
    return out


def handle_install(orch, command: str) -> bool:
    names = _names_in(command)
    sug = _pending()
    then_intent = None
    if not names:
        if not sug:
            orch.speak("Which package should I install? Say its name, for example 'install faster-whisper'.")
            return True
        names = sug["pkgs"]
        if _FOLLOW.search(command) or sug.get("then"):
            then_intent = sug.get("then")
    refused = [n for n in names if not is_allowed(n)]
    names = [n for n in names if is_allowed(n)]
    if refused:
        orch.speak("I only install packages Flexie itself uses, so I won't install " + ", ".join(refused)
                   + ". If you want it, run: pip install " + " ".join(refused) + ".")
        if not names:
            return True
    if _running.is_set():
        orch.speak("I'm already installing something. I'll tell you when it's done.")
        return True
    run_follow = bool(then_intent) and bool(_FOLLOW.search(command))
    orch.speak("Installing " + ", ".join(names) + ". This can take a minute; I'll tell you when it's done.")

    def _run():
        _running.set()
        try:
            ok, why = pip_install(names)
            if not ok:
                orch.speak(f"The install failed, nothing changed: {why}")
                return
            with _lock:
                _suggestion.clear()
            if run_follow:
                orch.speak("Installed " + ", ".join(names) + ". Now finishing the setup.")
                dispatch(orch, then_intent, sug.get("then_cmd") or then_intent)
            elif then_intent:
                orch.speak("Installed " + ", ".join(names) + ". Say '" + (sug.get("then_cmd") or "set it up")
                           + "' to continue.")
            else:
                orch.speak("Installed " + ", ".join(names) + ".")
        except Exception as e:  # noqa: BLE001
            logger.exception("install failed")
            orch.speak(f"The install failed: {type(e).__name__}.")
        finally:
            _running.clear()

    threading.Thread(target=_run, daemon=True, name="flexie-pip").start()
    return True


register(
    "install_package", handle_install,
    patterns=[
        (r"^\s*(?:please\s+)?(?:(?:can|could)\s+you\s+)?pip\s+install\s+\S", 0.98),
        (r"\binstall\s+(?:the\s+)?(?:python\s+|pip\s+)(?:packages?|modules?|librar(?:y|ies))\b", 0.98),
        (r"\binstall\s+(?:the\s+)?(?:" + "|".join(sorted((re.escape(n).replace(r"\-", r"[-_ ]?") for n in ALLOWED),
                                                          key=len, reverse=True)) + r")\b(?!\s+app)", 0.97),
        (_REF.pattern + r"(?:\s+(?:and|then)\s+(?:set\s*(?:it\s*)?up|setup|connect|configure|finish)\b.*)?\W*$", 0.96),
        (r"^\s*(?:please\s+)?install\s+and\s+(?:set\s*(?:it\s*)?up|setup|connect|configure)\b", 0.97),
    ],
    summary="install a Python package Flexie needs (only Flexie's own optional packages), e.g. for Google Calendar",
    effect="write", online=True, example="install google-auth-oauthlib")
