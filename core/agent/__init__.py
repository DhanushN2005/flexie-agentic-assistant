"""Agentic layer for Flexie: the model understands the request and calls tools; the keyword router is the fallback.

Public entry points (everything else is internal):

* ``maybe_handle(orch, ...)``            called by the orchestrator right after the keyword router has scored a command
* ``handle_pending_agent_reply(...)``    called by the controller: the user's answer to a question the agent asked
* ``agent_mode()``                       off | shadow | on  (environment variable FLEXIE_AGENT)
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from core.agent.gate import agent_mode, should_use_agent
from core.agent.loop import PENDING_TTL_SECONDS, AgentResult, run

logger = logging.getLogger("Flexie.Agent")

__all__ = ["maybe_handle", "handle_pending_agent_reply", "agent_mode", "AgentResult"]

SHADOW_LOG = ".flexie_agent_shadow.jsonl"      # local only, git-ignored: what the agent would have done vs the keyword path


def _shadow(orch, cmd: str, intent: str, confidence: float):
    """Decide in the background and log the disagreement; changes nothing the user sees."""
    def work():
        try:
            result = run(orch, cmd, dry_run=True)
            entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "cmd": cmd, "keyword": [intent, round(confidence, 2)],
                     "agent": result.status}
            with open(SHADOW_LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        except Exception as e:  # noqa: BLE001
            logger.debug("shadow run failed: %s", e)
    threading.Thread(target=work, daemon=True, name="agent-shadow").start()


def maybe_handle(orch, cmd: str, c: str, intent: str, confidence: float, is_subcommand: bool = False,
                 depth: int = 0, source: str = "user") -> bool:
    """True when the agent fully handled the command. False: carry on with the keyword path, unchanged."""
    mode = agent_mode()
    use, reason = should_use_agent(c, intent, confidence, is_subcommand, depth, source, mode=mode,
                                   have_brain=getattr(orch, "brain", None) is not None)
    if not use:
        logger.debug("[AGENT] skipped: %s", reason)
        return False
    if mode == "shadow":
        _shadow(orch, cmd, intent, confidence)
        return False
    logger.info("[AGENT] taking %r (%s)", cmd, reason)
    try:
        orch.send_to_ui("STATE", "THINKING")
    except Exception:  # noqa: BLE001
        pass
    result = run(orch, cmd)
    logger.info("[AGENT] %s -> handled=%s", result.status, result.handled)
    return result.handled


def handle_pending_agent_reply(orch, command: str):
    """The user's answer to a question the agent asked. Returns a status when consumed, None to route normally."""
    pending = getattr(orch, "agent_pending", None)
    if not isinstance(pending, dict):
        return None
    if time.monotonic() - pending.get("since", 0.0) > PENDING_TTL_SECONDS:
        orch.agent_pending = None
        return None
    text = (command or "").strip()
    if not text:
        return None
    try:                                   # a clear, different command means the user moved on
        intent, conf, _a = orch._resolve_route(text.lower())
        if conf >= 0.97 and intent not in ("conversational",):
            orch.agent_pending = None
            return None
    except Exception:  # noqa: BLE001
        pass
    orch.agent_pending = None
    result = run(orch, text, transcript=pending.get("transcript") or [])
    if not result.handled:
        return None                        # nothing happened: let the normal path answer
    return "executed"
