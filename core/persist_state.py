"""Keep short-lived conversation state across a restart.

Held only in memory until now, so closing Flexie lost: an email draft waiting for "send it", a question the agent was waiting
on, the list of mails it had just read out ("reply to the first one"), and what the conversation was about. The state is saved
after every user command (so a crash is covered too) and put back on the first command of the next session.

Expiry still applies: each item keeps its AGE, so a draft or question that would have expired anyway stays expired. Nothing
here sends, deletes or runs anything by itself; a restored draft still needs the user's explicit "send it".
"""
from __future__ import annotations

import json
import logging
import os
import time

logger = logging.getLogger(__name__)
FILE_NAME = "flexie_session_state.json"
MAX_AGE_SECONDS = 24 * 3600            # anything older than a day is dropped, whatever its own timer says
MAX_INBOX = 10


def _path() -> str:
    from utils.paths import data_file
    return data_file(FILE_NAME)


def _enabled(path: str | None) -> bool:
    return path is not None or "PYTEST_CURRENT_TEST" not in os.environ        # tests never touch the real file


def _clean_draft(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != "since" and isinstance(v, (str, int, float, bool, list, dict, type(None)))}


def snapshot(orch) -> dict:
    now = time.monotonic()
    data: dict = {"saved": time.time()}
    draft = getattr(orch, "mail_draft", None)
    if isinstance(draft, dict) and draft:
        data["mail_draft"] = {**_clean_draft(draft), "_age": max(0.0, now - float(draft.get("since", now)))}
    pending = getattr(orch, "agent_pending", None)
    if isinstance(pending, dict) and pending:
        data["agent_pending"] = {"transcript": [str(x) for x in (pending.get("transcript") or [])][-60:],
                                 "query": str(pending.get("query", "")), "tainted": bool(pending.get("tainted")),
                                 "_age": max(0.0, now - float(pending.get("since", now)))}
    inbox = getattr(getattr(orch, "email", None), "_last_inbox", None)
    if isinstance(inbox, list) and inbox:
        data["last_inbox"] = [m for m in inbox[:MAX_INBOX] if isinstance(m, dict)]
    convo = getattr(orch, "convo", None)
    if convo is not None and getattr(convo, "turns", None):
        data["convo"] = list(convo.turns)[-8:]
    return data


def save(orch, path: str | None = None) -> bool:
    if not _enabled(path):
        return False
    target = path or _path()
    data = snapshot(orch)
    try:
        if len(data) == 1:                                   # nothing worth keeping: remove the file (a sent draft must not linger)
            if os.path.exists(target):
                os.remove(target)
            return True
        tmp = target + ".tmp"
        for attempt in range(3):
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, default=str)
                os.replace(tmp, target)
                return True
            except OSError:
                time.sleep(0.3 * (attempt + 1))
    except Exception as e:  # noqa: BLE001
        logger.debug("could not save session state: %s", e)
    return False


def restore(orch, path: str | None = None) -> list[str]:
    """Put the saved state back. Returns what was restored (for the log)."""
    if not _enabled(path):
        return []
    try:
        with open(path or _path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or time.time() - float(data.get("saved", 0)) > MAX_AGE_SECONDS:
        return []
    now_m, restored = time.monotonic(), []
    draft = data.get("mail_draft")
    if isinstance(draft, dict) and getattr(orch, "mail_draft", None) is None and draft.get("to"):
        age = float(draft.pop("_age", 0.0)) + max(0.0, time.time() - float(data["saved"]))      # the time spent closed counts
        orch.mail_draft = {**draft, "since": now_m - age}
        restored.append("mail_draft")
    pending = data.get("agent_pending")
    if isinstance(pending, dict) and getattr(orch, "agent_pending", None) is None:
        age = float(pending.get("_age", 0.0)) + max(0.0, time.time() - float(data["saved"]))
        orch.agent_pending = {"transcript": list(pending.get("transcript") or []), "query": str(pending.get("query", "")),
                              "tainted": bool(pending.get("tainted")), "since": now_m - age}
        restored.append("agent_pending")
    inbox = data.get("last_inbox")
    email = getattr(orch, "email", None)
    if isinstance(inbox, list) and email is not None and not getattr(email, "_last_inbox", None):
        try:
            email._last_inbox = [m for m in inbox if isinstance(m, dict)]
            restored.append("last_inbox")
        except Exception:  # noqa: BLE001
            pass
    convo = getattr(orch, "convo", None)
    turns = data.get("convo")
    if convo is not None and isinstance(turns, list) and not convo.turns:
        for t in turns:
            if isinstance(t, dict) and {"cmd", "intent", "subject", "ok", "reply", "t"} <= set(t):
                convo.turns.append(t)
        restored.append("convo")
    return restored
