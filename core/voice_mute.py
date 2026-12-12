"""How long a spoken "mute" should last: "mute for 5 min 30 sec", "voice off for an hour", "mute until 6 pm"."""
from __future__ import annotations

import datetime as _dt
import re

MAX_MUTE_SECONDS = 24 * 3600          # a timed mute never outlives a day

_UNTIL = re.compile(r"\b(?:until|till)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", re.I)


def mute_seconds(text: str, now: _dt.datetime | None = None) -> float | None:
    """Seconds to stay muted, or None for "until I unmute"."""
    t = (text or "").lower()
    m = _UNTIL.search(t)
    if m:
        now = now or _dt.datetime.now()
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        mer = (m.group(3) or "").replace(".", "")
        if hour > 23 or minute > 59:
            return None
        if mer == "pm" and hour < 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not mer and hour <= 12 and target <= now:     # "until 6" said at 4 pm means 6 pm
            target += _dt.timedelta(hours=12)
        if target <= now:
            target += _dt.timedelta(days=1)
        return min((target - now).total_seconds(), MAX_MUTE_SECONDS)
    m = re.search(r"\bfor\s+(.+)$", t)
    if not m:
        return None
    from utils.voice_parse import parse_duration, parse_number
    rest = m.group(1)
    days = re.search(r"\b(\d+|an?|one|two|three|four|five|six|seven)\s+days?\b", rest)
    if days:                                   # the shared parser stops at hours; a day or more is the cap anyway
        n = 1 if days.group(1) in ("a", "an") else parse_number(days.group(1)) or 1
        return min(float(n) * 86400, MAX_MUTE_SECONDS)
    secs = parse_duration(rest)
    if secs is None:
        return None
    return 0.0 if secs <= 0 else min(float(secs), MAX_MUTE_SECONDS)     # 0.0 = "for no time at all": do nothing
