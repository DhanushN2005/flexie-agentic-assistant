"""When does the agent take a command, and when does the keyword path keep it?

The keyword router stays exactly as it was. The agent is tried first only when the router is not sure it understood:

* the router's confidence is low, or it landed on a vague bucket (chat, web research, saved automation...), or
* the sentence holds several actions (a strong single regex would otherwise swallow all but one), and
* never for exact, high-confidence single commands ("set volume to 40", "next song"), for answers to open
  questions (confirm, cancel, yes, no, send it), for planner sub-steps, or when no language model is reachable.

``FLEXIE_AGENT=off|shadow|on`` (default on). ``off`` restores the old behaviour exactly; ``shadow`` lets the agent
decide in the background and only logs what it would have done.
"""
from __future__ import annotations

import logging
import os
import re

logger = logging.getLogger("Flexie.Agent.Gate")

EXACT_CONFIDENCE = 0.9

# Buckets where a regex "match" is really a guess: the words matched, the meaning may not have.
FUZZY_INTENTS = frozenset({
    "conversational", "research", "automation", "search", "browser_search", "knowledge_search", "complex", "intel",
    "comm", "summarize", "memory", "memory_search", "take_note", "code_gen", "dev_explain", "file_op", "app_op",
    "browser_navigate", "play_youtube", "youtube", "media", "todo_list", "remind_me", "briefing", "daily_briefing",
})
# One request even when it contains "and" ("a 3d house with stairs and a red roof"): never split into steps.
WHOLE_SENTENCE_INTENTS = frozenset({
    "model3d_create", "model3d_edit", "model3d_molecule", "molecule3d", "model3d_open", "model3d_undo", "model3d_list",
})
# Intents that are always handled by their own exact handler.
NEVER_AGENT_INTENTS = frozenset({
    "exit", "power", "mobile_mode", "mail_send_pending", "undo", "mode", "voice", "dictation_mode", "close_web_ui",
    "open_web_ui", "status", "voice_macro", "meeting_mode",
})
_CONTROL = re.compile(r"^\s*(?:confirm|cancel|approve|deny|reject|yes|yeah|yep|no|nope|ok|okay|stop|never\s*mind|"
                      r"send\s+it|go\s+ahead|do\s+it)\W*$", re.I)


# One plain volume / brightness / player command ("set volume to 30%", "stop song", "next song", "what song is this").
_SIMPLE_CONTROL = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:set|turn|put|make)\s+(?:the\s+)?(?:volume|brightness|sound)\s+(?:to|at|by)?\s*\d+\s*(?:%|percent)?|"
    r"(?:(?:turn|put)\s+)?(?:up|down|increase|decrease|raise|lower)\s+(?:the\s+)?(?:volume|brightness|sound)(?:\s+by\s+\d+\s*(?:%|percent)?)?|"
    r"(?:turn\s+)?(?:volume|brightness|sound)\s+(?:up|down)(?:\s+by\s+\d+)?|"
    r"(?:un)?mute(?:\s+(?:it|the\s+sound|the\s+volume))?|"
    r"(?:stop|pause|resume|continue|skip|next|previous|halt)(?:\s+(?:the|this|that))?(?:\s+(?:song|music|video|track|playback))?|"
    r"(?:next|previous)\s+(?:song|track|video)|"
    r"(?:what\s+(?:is\s+)?)?now\s+playing|(?:what|which)\s+(?:song|track|video)\s+is\s+(?:this|playing)|"
    r"close\s+(?:the\s+)?(?:u\s*tube|you\s*tube)(?:\s+tab)?"
    r")\W*$", re.I)


def agent_mode() -> str:
    value = os.environ.get("FLEXIE_AGENT", "on").strip().lower()
    return value if value in ("off", "shadow", "on") else "on"


def llm_available() -> bool:
    """A reachable cloud connection or a local Ollama server. Never raises."""
    try:
        from utils.helpers import is_online
        if is_online():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from core.inference.ollama import ollama_available, ollama_base_url
        return bool(ollama_available(ollama_base_url()))
    except Exception:  # noqa: BLE001
        return False


def is_compound(text: str) -> bool:
    try:
        from core.plan_text import has_multiple_actions
        return bool(has_multiple_actions(text))
    except Exception:  # noqa: BLE001
        return bool(re.search(r"\b(?:then|and then|after that|afterwards)\b", text or "", re.I))


def should_use_agent(text: str, intent: str, confidence: float, is_subcommand: bool, depth: int, source: str,
                     mode: str | None = None, have_brain: bool = True) -> tuple[bool, str]:
    """(use_agent, reason). Pure apart from the cached online/Ollama probe."""
    mode = mode or agent_mode()
    if mode == "off":
        return False, "off"
    if not have_brain:
        return False, "no brain"
    if is_subcommand or depth > 0 or source == "agent":
        return False, "sub-step"
    t = (text or "").strip()
    if len(t) < 4 or _CONTROL.match(t):
        return False, "control word"
    if intent in NEVER_AGENT_INTENTS:
        return False, f"exact handler ({intent})"
    if intent in ("media", "youtube") and confidence >= 0.9 and _SIMPLE_CONTROL.match(t):
        return False, "exact simple control"            # one plain player/volume command: run it directly, no model, no second spoken summary
    compound = is_compound(t) and not (intent in WHOLE_SENTENCE_INTENTS and confidence >= EXACT_CONFIDENCE)
    fuzzy = confidence < EXACT_CONFIDENCE or intent in FUZZY_INTENTS
    if not (compound or fuzzy):
        return False, "exact keyword command"
    if not llm_available():
        return False, "offline"
    return True, "compound" if compound else f"fuzzy ({intent} {confidence:.2f})"
