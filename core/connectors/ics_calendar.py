"""A local, offline calendar stored as a plain iCalendar (.ics) file.

Used when Google Calendar is not set up, so "what's on my calendar" and "schedule a meeting ..." still work. The file
can be opened by Outlook, Thunderbird or imported into Google Calendar later. Only what Flexie needs is supported:
VEVENT with UID, SUMMARY, DTSTART, DTEND or DURATION, LOCATION, DESCRIPTION and ATTENDEE. Repeating events (RRULE)
are read as their first occurrence only. No third-party package is needed.

Times are naive local datetimes inside Flexie. A UTC time (trailing Z) is converted to local time; a TZID time is
converted when the zone is known to the system, otherwise read as local time.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime

logger = logging.getLogger("Flexie.Calendar")


@dataclass
class CalEvent:
    title: str
    start: datetime                       # naive local time
    end: datetime
    uid: str = ""
    location: str = ""
    attendees: list = field(default_factory=list)
    description: str = ""
    all_day: bool = False
    source: str = "local"

    def key(self) -> str:
        return f"{self.uid or self.title}|{self.start.isoformat()}"


# ----------------------------------------------------------------------------------------------------- parse
def _unescape(v: str) -> str:
    return (v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";")
            .replace("\\\\", "\\"))


def _escape(v: str) -> str:
    return (str(v).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "")
            .replace("\n", "\\n"))


def _to_local_naive(dt: datetime) -> datetime:
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo is not None else dt


def _parse_dt(value: str, params: dict) -> tuple[datetime | None, bool]:
    """(naive local datetime, all_day)."""
    v = value.strip()
    try:
        if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", v):
            d = datetime.strptime(v[:8], "%Y%m%d")
            return d, True
        utc = v.endswith("Z")
        d = datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
        if utc:
            return _to_local_naive(d.replace(tzinfo=timezone.utc)), False
        tzid = params.get("TZID")
        if tzid:
            try:
                from zoneinfo import ZoneInfo
                return _to_local_naive(d.replace(tzinfo=ZoneInfo(tzid.strip('"')))), False
            except Exception:  # noqa: BLE001  unknown zone (or no tzdata on Windows): treat as local
                pass
        return d, False
    except ValueError:
        return None, False


_DUR = re.compile(r"^(?P<sign>[+-])?P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$")


def _parse_duration(v: str) -> timedelta | None:
    m = _DUR.match(v.strip().upper())
    if not m:
        return None
    td = timedelta(weeks=int(m["w"] or 0), days=int(m["d"] or 0), hours=int(m["h"] or 0),
                   minutes=int(m["m"] or 0), seconds=int(m["s"] or 0))
    return -td if m["sign"] == "-" else td


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _split_prop(line: str) -> tuple[str, dict, str]:
    head, _, value = line.partition(":")
    parts = head.split(";")
    params = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        params[k.upper()] = v
    return parts[0].upper(), params, value


def parse_ics(text: str) -> list[CalEvent]:
    events: list[CalEvent] = []
    cur: dict | None = None
    for line in _unfold(text or ""):
        if not line.strip():
            continue
        name, params, value = _split_prop(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            cur = {"attendees": []}
            continue
        if cur is None:
            continue
        if name == "END" and value.upper() == "VEVENT":
            ev = _build(cur)
            if ev is not None:
                events.append(ev)
            cur = None
        elif name == "DTSTART":
            cur["start"], cur["all_day"] = _parse_dt(value, params)
        elif name == "DTEND":
            cur["end"], _ = _parse_dt(value, params)
        elif name == "DURATION":
            cur["duration"] = _parse_duration(value)
        elif name == "SUMMARY":
            cur["title"] = _unescape(value)
        elif name == "UID":
            cur["uid"] = value.strip()
        elif name == "LOCATION":
            cur["location"] = _unescape(value)
        elif name == "DESCRIPTION":
            cur["description"] = _unescape(value)
        elif name == "ATTENDEE":
            who = params.get("CN", "").strip('"') or re.sub(r"(?i)^mailto:", "", value).strip()
            if who:
                cur["attendees"].append(who)
    return events


def _build(cur: dict) -> CalEvent | None:
    start = cur.get("start")
    if start is None:
        return None
    end = cur.get("end")
    if end is None:
        dur = cur.get("duration")
        end = start + (dur if dur is not None else (timedelta(days=1) if cur.get("all_day") else timedelta(hours=1)))
    return CalEvent(title=cur.get("title") or "(no title)", start=start, end=end, uid=cur.get("uid", ""),
                    location=cur.get("location", ""), attendees=cur.get("attendees", []),
                    description=cur.get("description", ""), all_day=bool(cur.get("all_day")), source="local")


# ----------------------------------------------------------------------------------------------------- write
def _fold(line: str) -> list[str]:
    out = []
    while len(line) > 74:
        out.append(line[:74])
        line = " " + line[74:]
    out.append(line)
    return out


def event_to_ics(ev: CalEvent) -> list[str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VEVENT", f"UID:{ev.uid}", f"DTSTAMP:{stamp}"]
    if ev.all_day:
        lines += [f"DTSTART;VALUE=DATE:{ev.start:%Y%m%d}", f"DTEND;VALUE=DATE:{ev.end:%Y%m%d}"]
    else:
        lines += [f"DTSTART:{ev.start:%Y%m%dT%H%M%S}", f"DTEND:{ev.end:%Y%m%dT%H%M%S}"]
    lines.append(f"SUMMARY:{_escape(ev.title)}")
    if ev.location:
        lines.append(f"LOCATION:{_escape(ev.location)}")
    if ev.description:
        lines.append(f"DESCRIPTION:{_escape(ev.description)}")
    for a in ev.attendees or []:
        a = str(a)
        if "@" in a:
            lines.append(f"ATTENDEE:mailto:{a}")
        else:
            lines.append(f'ATTENDEE;CN="{a.replace(chr(34), "")}":invalid:nomail')
    lines.append("END:VEVENT")
    folded: list[str] = []
    for ln in lines:
        folded.extend(_fold(ln))
    return folded


_HEADER = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Flexie//Local Calendar//EN", "CALSCALE:GREGORIAN"]


class IcsCalendar:
    """Read/write a local .ics file. ``path=None`` keeps everything in memory (tests)."""

    name = "your local Flexie calendar"
    kind = "local"

    def __init__(self, path: str | None):
        self.path = path
        self._mem = ""
        self._lock = threading.RLock()

    def _read(self) -> str:
        if self.path is None:
            return self._mem
        try:
            with open(self.path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def _write(self, text: str) -> None:
        if self.path is None:
            self._mem = text
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, self.path)

    def all_events(self) -> list[CalEvent]:
        with self._lock:
            return parse_ics(self._read())

    def list_events(self, start: datetime, end: datetime) -> list[CalEvent]:
        out = [e for e in self.all_events() if e.start < end and e.end > start]
        return sorted(out, key=lambda e: e.start)

    def add_event(self, ev: CalEvent) -> CalEvent:
        if not ev.uid:
            ev.uid = f"{uuid.uuid4().hex}@flexie"
        ev.source = "local"
        with self._lock:
            text = self._read()
            lines = _unfold(text) if text.strip() else []
            lines = [ln for ln in lines if ln.strip()]
            if not lines or lines[0].upper() != "BEGIN:VCALENDAR":
                lines = list(_HEADER) + ["END:VCALENDAR"]
            # Insert before the LAST END:VCALENDAR
            idx = max(i for i, ln in enumerate(lines) if ln.upper() == "END:VCALENDAR") \
                if any(ln.upper() == "END:VCALENDAR" for ln in lines) else len(lines)
            # keep the rest folded the same way it was read (unfolded lines are re-folded)
            body: list[str] = []
            for ln in lines[:idx]:
                body.extend(_fold(ln))
            body.extend(event_to_ics(ev))
            for ln in lines[idx:] or ["END:VCALENDAR"]:
                body.extend(_fold(ln))
            self._write("\r\n".join(body) + "\r\n")
        return ev


def day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, dtime.min)
    return start, start + timedelta(days=1)
