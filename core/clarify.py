"""The "did you mean ...?" question for a moderate-confidence route, answered by the user's NEXT message.

It used to call ``voice.listen()`` on the action worker while the main loop was also listening: the main loop
usually caught the answer and queued it as a new command, the worker timed out ("Okay, let's cancel that"), and
text or phone users could never answer at all. Now the question is stored and the controller offers the next user
message to ``handle_reply`` (like every other open question).
"""
from __future__ import annotations

import logging
import re
import time

TTL_SECONDS = 45.0
_NO = re.compile(r"^\s*(?:no|nope|nah|cancel|never\s*mind|forget\s+it|not\s+that|wrong)\b", re.I)

logger = logging.getLogger("Flexie.Clarify")


def ask(orch, cmd: str, intent: str, question: str) -> None:
    orch.clarify_pending = {"cmd": cmd, "intent": intent, "since": time.monotonic()}
    orch.speak(question)


def handle_reply(orch, text: str):
    """Returns a status when the reply answered the question, or None to route the message normally."""
    p = getattr(orch, "clarify_pending", None)
    if not isinstance(p, dict):
        return None
    orch.clarify_pending = None
    if time.monotonic() - float(p.get("since", 0.0)) > TTL_SECONDS:
        return None
    reply = (text or "").strip()
    if not reply:
        return None
    try:
        from core.danger_gate import DangerGate
        if DangerGate().is_confirmation(reply):
            from core.handlers.dispatcher import dispatch_intent
            dispatch_intent(orch, p["intent"], p["cmd"], False)
            return "executed"
    except Exception as e:  # noqa: BLE001
        logger.debug("clarify yes-path failed: %s", e)
        return None
    if _NO.match(reply):
        orch.speak("Okay, I won't do that. Tell me what you'd like instead.")
        return "cancelled"
    try:                                        # a complete new request: just run it
        intent, conf, _a = orch._resolve_route(reply.lower())
        if conf >= 0.9 and intent != "conversational":
            return None
    except Exception:  # noqa: BLE001
        pass
    from core.queue_item import tagged          # an explanation of the first request: run both together
    orch.cmd_queue.put(tagged(f"{p['cmd']} (meaning: {reply})", "user"))
    return "executed"
