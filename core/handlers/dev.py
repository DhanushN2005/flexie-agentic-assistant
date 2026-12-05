import re

from engines.system import SystemCtrl
from utils.config import Config


def handle_dev_build(orch, c):
    desc = re.sub(
        r"^(create a project for|build a project for|start a new project for|generate code for|code a project for|autonomous build for|create a project|build a project|start a new project|create an app for|build an app for|create a web app for|build a web app for)\s+",
        "",
        c,
        flags=re.IGNORECASE,
    ).strip()
    if not desc:
        orch.speak("What kind of project should I build for you?")
        desc = orch.voice.listen(timeout=10)

    if desc:
        res = orch.dev.autonomous_build(desc)
        orch.speak(res)
    return True


def handle_dev_explain(orch):
    orch.speak(orch.dev.explain_project())
    return True


import threading
import time

_BRIEFING_TTL_SECS = 300.0
_BRIEFING_LOCK = threading.Lock()
_BRIEFING_CACHE: dict = {"ts": 0.0, "text": ""}


def prewarm_briefing(orch) -> None:
    """Populate the morning digest cache in the background."""
    try:
        text = orch._get_briefing()
        if text:
            with _BRIEFING_LOCK:
                _BRIEFING_CACHE["ts"] = time.time()
                _BRIEFING_CACHE["text"] = text
    except Exception:
        pass


def handle_briefing(orch):
    if orch.current_mode in ("focus", "minimal"):
        orch.speak("Standby.")
        return True
    now = time.time()
    with _BRIEFING_LOCK:
        cached = _BRIEFING_CACHE["text"] if (now - _BRIEFING_CACHE["ts"]) < _BRIEFING_TTL_SECS else ""
    if cached:
        orch.speak(cached)
        return True
    orch.speak(f"Getting your daily briefing ready, {Config.USER_NAME}...")
    text = orch._get_briefing()
    with _BRIEFING_LOCK:
        _BRIEFING_CACHE["ts"] = time.time()
        _BRIEFING_CACHE["text"] = text
    orch.speak(text)
    return True


def handle_clipboard(orch):
    if orch.current_mode in ("focus", "minimal"):
        return True
    text = SystemCtrl.get_clipboard()
    if not text:
        orch.speak("Your clipboard is empty.")
    else:
        orch.speak("Analyzing your clipboard content...")
        summary = orch.brain.ask(f"Analyze/Summarize this text from my clipboard: {text[:2000]}")
        orch.speak(summary)
    return True


def handle_intel(orch, c):
    if orch.current_mode in ("focus", "minimal"):
        return True
    suggestion = orch.intel.analyze_context(c)
    if suggestion:
        orch.speak(suggestion)
    else:
        orch.speak("I'm monitoring your workflow and will suggest features when I see a perfect fit!")
    return True
