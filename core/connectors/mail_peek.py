"""Look at unread mail headers without changing anything.

Unlike ``EmailEngine.get_unread_emails_detailed`` this fetches headers only (BODY.PEEK, nothing is marked read) and does
not replace the engine's ``_last_inbox`` list, so a background check never changes what "reply to the first one" means.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger("Flexie.Connectors")


def configured(engine) -> bool:
    if engine is None:
        return False
    try:
        return bool(engine._is_configured())
    except Exception:  # noqa: BLE001
        return False


def unread_count(engine) -> int | None:
    if not configured(engine):
        return None
    try:
        res = engine.get_email_count()
    except Exception as e:  # noqa: BLE001
        logger.debug("unread count failed: %s", e)
        return None
    if isinstance(res, dict) and "unread" in res:
        return int(res["unread"])
    return None


def peek_unread(engine, count: int = 10) -> list[dict]:
    """Newest ``count`` unread mails as [{"id", "from", "subject"}] (newest last). [] when not configured or on error."""
    if not configured(engine):
        return []
    try:
        from engines import email_engine as ee
        with ee._imap_session("INBOX") as m:
            uids = ee._uid_search(m, "UNSEEN")[-max(1, int(count)):]
            msgs = ee._fetch_messages(m, uids, with_body=False)
        return [{"id": str(x.get("id", "")), "from": x.get("from", ""), "subject": x.get("subject", "")} for x in msgs]
    except Exception as e:  # noqa: BLE001
        logger.debug("peek_unread failed: %s", e)
        return []


def sender_name(raw: str) -> str:
    """'Alice Smith <alice@x.com>' -> 'Alice Smith'; 'bob@x.com' -> 'bob@x.com'."""
    raw = (raw or "").strip()
    m = re.match(r'^\s*"?([^"<]+?)"?\s*<[^>]+>\s*$', raw)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(r"<([^>]+)>", raw)
    return m.group(1) if m else raw
