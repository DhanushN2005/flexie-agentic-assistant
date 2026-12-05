"""Calendar events and Google Meet without any account access.

Step one of the calendar plan: build a pre-filled Google Calendar "new event" page (title, time, guests, notes) and
open it in the user's own browser, where they review and press Save. Nothing is created or sent by Flexie, so no OAuth
client, token or third party is involved beyond Google itself. ``meet.new`` starts an instant Meet.

(Creating the event AND the Meet link in one call needs the Calendar API with ``conferenceDataVersion=1`` and a Google
OAuth client; that is the optional second step in docs/AGENT_UPGRADE_PLAN.md.)
"""
from __future__ import annotations

import datetime as _dt
import re
import urllib.parse

MEET_NEW_URL = "https://meet.new"
_CAL_BASE = "https://calendar.google.com/calendar/render"
_ADDR = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")


def parse_when(value) -> _dt.datetime | None:
    """ISO-like text -> naive local datetime. Accepts 'YYYY-MM-DDTHH:MM[:SS]', a space instead of T, a trailing Z or
    offset (converted to local time). Returns None for anything else (never guesses)."""
    if isinstance(value, _dt.datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else value.astimezone().replace(tzinfo=None)
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        parsed = _dt.datetime.fromisoformat(text.replace(" ", "T", 1) if "T" not in text and " " in text else text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def clean_guests(guests) -> list[str]:
    """Valid, de-duplicated addresses only; anything else is dropped (never invented, never 'fixed')."""
    if isinstance(guests, str):
        guests = re.split(r"[,;\s]+", guests)
    out: list[str] = []
    for g in guests or []:
        g = str(g).strip()
        if g and _ADDR.match(g) and g.lower() not in (o.lower() for o in out):
            out.append(g)
    return out


def event_url(title: str, start, end=None, guests=(), details: str = "", location: str = "") -> str:
    """The pre-filled 'new event' URL. ``start`` is required; ``end`` defaults to one hour later."""
    s = parse_when(start)
    if s is None:
        raise ValueError("start time must look like 2026-12-08T17:00")
    e = parse_when(end) if end else None
    if e is None or e <= s:
        e = s + _dt.timedelta(hours=1)
    fmt = "%Y%m%dT%H%M%S"
    params = {"action": "TEMPLATE", "text": (title or "Meeting").strip()[:200], "dates": f"{s.strftime(fmt)}/{e.strftime(fmt)}"}
    if details:
        params["details"] = details.strip()[:1500]
    if location:
        params["location"] = location.strip()[:200]
    people = clean_guests(guests)
    if people:
        params["add"] = ",".join(people)
    return _CAL_BASE + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
