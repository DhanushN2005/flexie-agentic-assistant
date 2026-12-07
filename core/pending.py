"""One place that knows every question Flexie is waiting on.

There are four kinds of "waiting for the user", each owned by a different module, with its own state and expiry:

  confirm         the danger gate holds a command until the user says confirm or cancel      (core/controller.py)
  mail_draft      an email is staged until the user says send it, cancel or edits it         (core/handlers/mail.py)
  agent_question  the agent asked for a missing detail and resumes with the answer           (core/agent)
  coding_agent    which coding agent to use, or what a paused agent needs                    (core/handlers/coding_agent.py)

Those modules keep their state and their hooks unchanged. This module is a read-and-clear view over all four, so the
rest of the system (stop handling, the UI, the phone, "what are you waiting for?") has ONE answer instead of four checks.
"""
from __future__ import annotations

import logging
import time
from typing import NamedTuple

logger = logging.getLogger("Flexie.Pending")

# Order in which the controller offers a new message to them: the first that accepts it wins.
ORDER = ("confirm", "mail_draft", "agent_question", "coding_agent")


class Pending(NamedTuple):
    kind: str
    asked: str            # what the user was asked, in plain words
    expires_in: float     # seconds left (never negative)


def _left(since: float, ttl: float) -> float:
    return max(0.0, ttl - (time.monotonic() - since))


def _confirm(orch):
    ctl = getattr(orch, "controller", None)
    cmd = getattr(ctl, "pending_confirmation", None) if ctl is not None else None
    if not cmd:
        return None
    ttl = float(getattr(ctl, "PENDING_TTL_SECONDS", 60.0))
    since = getattr(ctl, "pending_since", time.monotonic())
    left = _left(since, ttl)
    return Pending("confirm", f"Confirm: {cmd}", left) if left > 0 else None


def _mail(orch):
    d = getattr(orch, "mail_draft", None)
    if not isinstance(d, dict):
        return None
    try:
        from core.handlers.mail import DRAFT_TTL_SECONDS as ttl
    except Exception:  # noqa: BLE001
        ttl = 180.0
    left = _left(d.get("since", 0.0), ttl)
    return Pending("mail_draft", f"Send the email to {d.get('to', '?')} (subject: {d.get('subject') or 'none'})?", left) if left > 0 else None


def _agent(orch):
    p = getattr(orch, "agent_pending", None)
    if not isinstance(p, dict):
        return None
    try:
        from core.agent.loop import PENDING_TTL_SECONDS as ttl
    except Exception:  # noqa: BLE001
        ttl = 180.0
    left = _left(p.get("since", 0.0), ttl)
    if left <= 0:
        return None
    asked = next((t[len("ASSISTANT_ASKED: "):] for t in reversed(p.get("transcript") or [])
                  if isinstance(t, str) and t.startswith("ASSISTANT_ASKED: ")), "Waiting for your answer.")
    return Pending("agent_question", asked, left)


def _coding(orch):
    st = getattr(orch, "_coding_agent_pending", None)
    if not isinstance(st, dict):
        return None
    try:
        from core.handlers.coding_agent import _ttl
        ttl = _ttl(st)
    except Exception:  # noqa: BLE001
        ttl = 120.0
    left = _left(st.get("since", 0.0), ttl)
    if left <= 0:
        return None
    asked = st.get("question") or st.get("prompt") or f"Waiting for your answer ({st.get('kind', 'coding agent')})."
    return Pending("coding_agent", str(asked), left)


_SOURCES = {"confirm": _confirm, "mail_draft": _mail, "agent_question": _agent, "coding_agent": _coding}


def active(orch) -> list[Pending]:
    """Every open question, in the order the controller would offer a new message to them."""
    out = []
    for kind in ORDER:
        try:
            p = _SOURCES[kind](orch)
        except Exception as e:  # noqa: BLE001 - a broken source must never hide the others
            logger.debug("pending source %s failed: %s", kind, e)
            p = None
        if p is not None:
            out.append(p)
    return out


def current(orch) -> Pending | None:
    """The question the next message will be offered to first."""
    found = active(orch)
    return found[0] if found else None


def any_open(orch) -> bool:
    return bool(active(orch))


def clear_all(orch) -> list[str]:
    """Drop every open question (stop / cancel). Returns the kinds that were open.

    The danger-gate confirmation is rejected through the controller so its approval request is closed too.
    """
    kinds = [p.kind for p in active(orch)]
    ctl = getattr(orch, "controller", None)
    if ctl is not None and getattr(ctl, "pending_confirmation", None):
        try:
            ctl._clear_pending(reject=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("controller clear failed: %s", e)
            ctl.pending_confirmation = None
    orch.mail_draft = None
    orch.agent_pending = None
    if hasattr(orch, "_coding_agent_pending"):
        orch._coding_agent_pending = None
    return kinds


def announce(orch) -> None:
    """Tell every client (dashboard, phone, HUD) what Flexie is waiting for. Cheap; safe to call often."""
    try:
        cur = current(orch)
        orch.send_to_ui("PENDING", {"kind": cur.kind, "asked": cur.asked, "expires_in": round(cur.expires_in)} if cur else {})
    except Exception as e:  # noqa: BLE001
        logger.debug("announce failed: %s", e)
