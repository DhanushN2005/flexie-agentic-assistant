"""Spoken dates and times for calendar commands: "tomorrow at 5", "on friday 3:30 pm", "this week", "for 30 minutes".

Clock times reuse utils/voice_parse (the same parser reminders use). Calendar-specific rules added here:
* a bare hour from 1 to 7 with no am/pm ("at 5") means the afternoon/evening, since meetings at 5 am are rare;
* days: today, tonight, tomorrow, day after tomorrow, (this|next|on) <weekday>, "december 12", "12th of december",
  "the 12th", ISO "2026-12-12".
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from utils import voice_parse as vp

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD_RX = r"(?P<wd>mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
_MON_RX = r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"


def _wd_index(tok: str) -> int:
    tok = tok.lower()[:3]
    return [w[:3] for w in WEEKDAYS].index(tok)


def _mon_index(tok: str) -> int:
    tok = tok.lower()[:3]
    return [m[:3] for m in _MONTHS].index(tok) + 1


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _future_month_day(now: datetime, mon: int, day: int) -> date | None:
    d = _safe_date(now.year, mon, day)
    if d is not None and d < now.date():
        d = _safe_date(now.year + 1, mon, day)
    return d


def parse_day(text: str, now: datetime) -> date | None:
    t = (text or "").lower()
    today = now.date()
    if re.search(r"\bday\s+after\s+tomorrow\b", t):
        return today + timedelta(days=2)
    if re.search(r"\btomorrow\b", t):
        return today + timedelta(days=1)
    if re.search(r"\b(?:today|tonight|this\s+(?:morning|afternoon|evening))\b", t):
        return today
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\b" + _MON_RX + r"\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b", t)
    if m:
        return _future_month_day(now, _mon_index(m["mon"]), int(m["d"]))
    m = re.search(r"\b(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON_RX + r"\b", t)
    if m:
        return _future_month_day(now, _mon_index(m["mon"]), int(m["d"]))
    m = re.search(r"\b(?:(?P<next>next)\s+|this\s+|on\s+|coming\s+)?" + _WD_RX + r"\b", t)
    if m:
        target = _wd_index(m["wd"])
        delta = (target - today.weekday()) % 7
        if m["next"] and delta == 0:
            delta = 7
        return today + timedelta(days=delta)
    m = re.search(r"\b(?:on\s+)?the\s+(?P<d>\d{1,2})(?:st|nd|rd|th)\b", t)
    if m:
        d = _safe_date(today.year, today.month, int(m["d"]))
        if d is not None and d < today:
            nm = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            d = _safe_date(nm.year, nm.month, int(m["d"]))
        return d
    return None


def parse_clock(text: str) -> tuple[int, int] | None:
    """(hour, minute) of the clock time in ``text`` or None. "at 5" -> 17:00, "at 10" -> 10:00, "5:30 am" -> 5:30."""
    s = text or ""
    try:
        found = vp._find_clock(s)
    except vp.TimeParseError:
        return None
    if not found:
        return None
    h, mi, (a, b) = found[:3]
    frag = s[a:b].lower()
    explicit = bool(re.search(r"[ap]\.?m|noon|midday|midnight", frag)) or h > 12 or h == 0
    if not explicit and 1 <= h <= 7:
        h += 12
    return h, mi


def parse_minutes(text: str) -> int | None:
    """Length from "for 30 minutes", "for an hour", "for 1.5 hours", "for half an hour"."""
    m = re.search(r"\bfor\s+((?:about\s+)?(?:half\s+an?\s+hour|[\w.\-]+(?:\s+[\w\-]+)?\s*(?:hours?|hrs?|minutes?|mins?)"
                  r"(?:\s+and\s+a\s+half)?(?:\s+(?:and\s+)?\d+\s*(?:minutes?|mins?))?))", (text or "").lower())
    if not m:
        return None
    secs = vp.parse_duration(m.group(1))
    if not secs or secs <= 0:
        return None
    return max(1, int(round(secs / 60.0)))


_FROM_TO = re.compile(r"\bfrom\s+(?P<a>\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?)\s*(?:to|until|till|-)\s*"
                      r"(?P<b>\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?)", re.I)


def parse_span(text: str, now: datetime) -> tuple[datetime | None, datetime | None]:
    """(start, end) for an event. end is None when only a start was given. start None when no clock time."""
    day = parse_day(text, now)
    m = _FROM_TO.search(text or "")
    if m:
        a_txt, b_txt = m["a"].strip(), m["b"].strip()
        if re.search(r"[ap]\.?m", b_txt, re.I) and not re.search(r"[ap]\.?m", a_txt, re.I):
            a_txt += " " + re.search(r"[ap]\.?m\.?", b_txt, re.I).group(0)          # "from 3 to 4 pm"
        ca, cb = parse_clock("at " + a_txt), parse_clock("at " + b_txt)
        if ca and cb:
            base = day or now.date()
            s = datetime.combine(base, datetime.min.time()).replace(hour=ca[0], minute=ca[1])
            e = datetime.combine(base, datetime.min.time()).replace(hour=cb[0], minute=cb[1])
            if e <= s:
                e += timedelta(days=1)                                              # "from 10 pm to 1 am"
            if day is None and s <= now:
                s, e = s + timedelta(days=1), e + timedelta(days=1)
            return s, e
    clock = parse_clock(_strip_durations(text))
    if clock is None:
        return None, None
    base = day or now.date()
    s = datetime.combine(base, datetime.min.time()).replace(hour=clock[0], minute=clock[1])
    if day is None and s <= now:
        s += timedelta(days=1)
    return s, None


def _strip_durations(text: str) -> str:
    return re.sub(r"\bfor\s+[\w.\-]+(?:\s+[\w\-]+)?\s*(?:hours?|hrs?|minutes?|mins?)\b", " ", text or "", flags=re.I)


def parse_range(text: str, now: datetime) -> tuple[datetime, datetime, str]:
    """The period a "what's on my calendar ..." question asks about: (start, end, spoken label)."""
    t = (text or "").lower()
    today = datetime.combine(now.date(), datetime.min.time())
    if re.search(r"\bnext\s+week\b", t):
        start = today + timedelta(days=7 - now.weekday())
        return start, start + timedelta(days=7), "next week"
    if re.search(r"\b(?:this|the)\s+week\b|\bweek\s+ahead\b|\brest\s+of\s+the\s+week\b", t):
        end = today + timedelta(days=7 - now.weekday())
        return now, end, "this week"
    if re.search(r"\b(?:this\s+)?weekend\b", t):
        sat = today + timedelta(days=(5 - now.weekday()) % 7)
        return sat, sat + timedelta(days=2), "this weekend"
    d = parse_day(t, now)
    if d is not None and d != now.date():
        s = datetime.combine(d, datetime.min.time())
        return s, s + timedelta(days=1), day_label(d, now)
    return today, today + timedelta(days=1), "today"


def day_label(d: date, now: datetime) -> str:
    delta = (d - now.date()).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if 1 < delta < 7:
        return WEEKDAYS[d.weekday()].capitalize()
    return f"{WEEKDAYS[d.weekday()].capitalize()} {_MONTHS[d.month - 1].capitalize()} {d.day}"


def clock_label(dt: datetime) -> str:
    if dt.hour == 12 and dt.minute == 0:
        return "noon"
    h = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{h} {ampm}" if dt.minute == 0 else f"{h}:{dt.minute:02d} {ampm}"


def duration_label(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    parts = []
    if h:
        parts.append(f"{h} hour{'s' if h != 1 else ''}")
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    return " ".join(parts) or "0 minutes"
