"""Calendar: read your day and add meetings, with Google Calendar or an offline local calendar.

    "what's on my calendar today / tomorrow / this week"     -> calendar_read
    "am I free at 5", "what's my next meeting"               -> calendar_read
    "schedule a meeting with Ravi tomorrow at 5 for 30 minutes" -> calendar_event (says the event back, waits)
    "confirm event" / "cancel event"                          -> calendar_confirm / calendar_discard
    "set up google calendar"                                  -> calendar_setup

Creating is effect "send": Flexie always reads the parsed event back and only creates it after "confirm event".

Google Calendar is used when google-api-python-client + google-auth are installed and the token file exists (made by
``python -m core.features.calendar setup``, which also needs google-auth-oauthlib and the OAuth client file
``google_credentials.json`` in the data folder). Otherwise everything works against ``flexie_calendar.ics`` in the
data folder. "remind me ..." (reminders) and "schedule X every day" (core.scheduler) are not handled here.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time
from datetime import datetime, timedelta

from core.connectors import google_calendar as gcal
from core.connectors import when
from core.connectors.ics_calendar import CalEvent, IcsCalendar
from core.connectors.jsonstore import under_pytest
from core.feature_registry import register

logger = logging.getLogger("Flexie.Calendar")

ICS_FILE = "flexie_calendar.ics"
PENDING_TTL = 300.0
DEFAULT_MINUTES = 60

_lock = threading.RLock()
_PENDING: dict = {}
_backend_override = None
ics_path_override: str | None = None
_told_setup = False


def _now() -> datetime:
    return datetime.now()


# ------------------------------------------------------------------------------------------------------ backend
def _data(name: str) -> str:
    from utils.paths import data_file
    return data_file(name)


def ics_path() -> str | None:
    if ics_path_override:
        return ics_path_override
    if under_pytest():
        return None                                   # tests: in-memory calendar, never the real file
    return _data(ICS_FILE)


_mem_calendar = IcsCalendar(None)


def set_backend_for_tests(backend) -> None:
    global _backend_override, _told_setup
    _backend_override = backend
    _told_setup = True


def google_ready() -> bool:
    if under_pytest():
        return False
    return gcal.is_configured(_data(gcal.TOKEN_FILE))


def local_backend():
    p = ics_path()
    return _mem_calendar if p is None else IcsCalendar(p)


def get_backend():
    if _backend_override is not None:
        return _backend_override
    if google_ready():
        return gcal.GoogleCalendar(_data(gcal.TOKEN_FILE))
    return local_backend()


def setup_hint() -> str:
    missing = gcal.missing_packages(for_setup=True)
    if missing:
        return ("Google Calendar isn't set up, so I'm using your local Flexie calendar. To connect Google, install "
                + ", ".join(missing) + " and run: python -m core.features.calendar setup")
    return ("Google Calendar isn't set up, so I'm using your local Flexie calendar. To connect Google, put your "
            "OAuth client file google_credentials.json in the data folder and run: python -m core.features.calendar setup")


def status() -> list[tuple[bool, str]]:
    """Doctor-style lines: (ok, message)."""
    out = []
    missing = gcal.missing_packages(for_setup=True)
    out.append((not missing, "Google Calendar packages installed" if not missing
                else "Google Calendar needs: pip install " + " ".join(missing)))
    token = _data(gcal.TOKEN_FILE)
    import os
    out.append((os.path.isfile(token), "Google Calendar connected" if os.path.isfile(token)
                else "Google Calendar not connected: run python -m core.features.calendar setup"))
    out.append((True, f"Local calendar file: {_data(ICS_FILE)}"))
    return out


def events_between(start: datetime, end: datetime) -> tuple[list[CalEvent], object, str]:
    """(events, backend used, note). A Google failure falls back to the local calendar with a note."""
    backend = get_backend()
    try:
        return backend.list_events(start, end), backend, ""
    except Exception as e:  # noqa: BLE001
        if getattr(backend, "kind", "") != "google":
            raise
        logger.warning("Google Calendar read failed: %s", type(e).__name__)
        local = local_backend()
        return (local.list_events(start, end), local,
                f"I couldn't reach Google Calendar ({type(e).__name__}), so this is your local calendar.")


def _setup_note(backend) -> str:
    global _told_setup
    if getattr(backend, "kind", "") == "local" and not _told_setup:
        _told_setup = True
        return " " + setup_hint()
    return ""


# ------------------------------------------------------------------------------------------------------ speaking
def _event_phrase(ev: CalEvent, now: datetime, with_day: bool) -> str:
    if ev.all_day:
        return f"{ev.title} (all day{', ' + when.day_label(ev.start.date(), now) if with_day else ''})"
    day = f" {when.day_label(ev.start.date(), now)}" if with_day else ""
    return f"{ev.title}{day} at {when.clock_label(ev.start)}"


def describe_event(ev: CalEvent, now: datetime | None = None) -> str:
    now = now or _now()
    mins = int(round((ev.end - ev.start).total_seconds() / 60))
    text = f"{ev.title}, {when.day_label(ev.start.date(), now)} at {when.clock_label(ev.start)} for {when.duration_label(mins)}"
    extra = [a for a in ev.attendees if str(a).lower() not in ev.title.lower()]
    if extra:
        text += ", with " + _join(extra)
    return text


def _join(items) -> str:
    items = [str(i) for i in items]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _in_words(delta: timedelta) -> str:
    mins = max(0, int(round(delta.total_seconds() / 60)))
    if mins < 1:
        return "now"
    return "in " + when.duration_label(mins if mins < 120 else (mins // 30) * 30)


def summarize_events(events: list[CalEvent], label: str, now: datetime, limit: int = 8) -> str:
    if not events:
        return f"Nothing on your calendar {label}."
    multi_day = len({e.start.date() for e in events}) > 1 or label not in ("today", "tomorrow")
    parts = [_event_phrase(e, now, multi_day) for e in events[:limit]]
    more = f", and {len(events) - limit} more" if len(events) > limit else ""
    n = len(events)
    return f"You have {n} event{'s' if n != 1 else ''} {label}: " + "; ".join(parts) + more + "."


# ------------------------------------------------------------------------------------------------------ read
_NEXT = re.compile(r"\bnext\s+(?:meeting|event|appointment|call)\b")
_FREE = re.compile(r"\b(?:am\s+i|are\s+we)\s+(?:free|busy|available)\b|\bdo\s+i\s+have\s+anything\s+at\b")


def handle_read(orch, command: str) -> bool:
    from utils.voice_parse import strip_wake
    text = strip_wake(command).lower()
    now = _now()
    if _NEXT.search(text):
        events, backend, note = events_between(now, now + timedelta(days=30))
        upcoming = [e for e in events if e.end > now and not e.all_day] or [e for e in events if e.end > now]
        if not upcoming:
            msg = "You have no meetings in the next 30 days."
        else:
            e = upcoming[0]
            if e.start <= now:
                msg = f"You're in {e.title} right now, until {when.clock_label(e.end)}."
            else:
                msg = (f"Your next meeting is {e.title}, {when.day_label(e.start.date(), now)} at "
                       f"{when.clock_label(e.start)}, {_in_words(e.start - now)}.")
        orch.speak(" ".join(x for x in (note, msg) if x) + _setup_note(backend))
        return True
    if _FREE.search(text):
        start, end_given = when.parse_span(text, now)
        if start is not None:
            mins = when.parse_minutes(text) or 30
            end = end_given or start + timedelta(minutes=mins)
            events, backend, note = events_between(start, end)
            busy = [e for e in events if not e.all_day]
            slot = f"{when.day_label(start.date(), now)} at {when.clock_label(start)}"
            if not busy:
                msg = f"Yes, you're free {slot}."
            else:
                e = busy[0]
                msg = (f"No, you have {e.title} from {when.clock_label(e.start)} to {when.clock_label(e.end)}"
                       + (f", and {len(busy) - 1} more" if len(busy) > 1 else "") + ".")
            orch.speak(" ".join(x for x in (note, msg) if x) + _setup_note(backend))
            return True
    start, end, label = when.parse_range(text, now)
    events, backend, note = events_between(start, end)
    orch.speak(" ".join(x for x in (note, summarize_events(events, label, now)) if x) + _setup_note(backend))
    return True


# ------------------------------------------------------------------------------------------------------ create
_LEAD = re.compile(r"^(?:(?:please|can\s+you|could\s+you|would\s+you|hey)\s+)+")
_VERB = re.compile(r"^(?:schedule|book|set\s+up|arrange|create|add|put|make)\s+(?:(?:a|an|the|new|my)\s+)*"
                   r"(?P<kind>calendar\s+event|meeting|event|appointment|call)?\b\s*", re.I)
_STOP = r"(?=\s+(?:tomorrow|today|tonight|on|at|from|next|this|for|about|called|titled|named|in|to|into|day\s+after)\b|[,;]|\.(?:\s|$)|$)"
_WITH = re.compile(r"\bwith\s+(?P<w>.+?)" + _STOP, re.I)
_TITLE = re.compile(r"\b(?:called|titled|named|about)\s+[\"']?(?P<t>.+?)[\"']?(?=\s+(?:with|tomorrow|today|tonight|on|at|"
                    r"from|next|this|for|in|to\s+my|day\s+after)\b|[,;]|\.(?:\s|$)|$)", re.I)
_DAY_WORDS = re.compile(
    r"\b(?:day\s+after\s+tomorrow|tomorrow|today|tonight|this\s+(?:morning|afternoon|evening)|"
    r"(?:on\s+|next\s+|this\s+|coming\s+)?(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|"
    r"(?:on\s+)?\d{4}-\d{2}-\d{2}|"
    r"(?:on\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?|"
    r"(?:on\s+)?(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*|"
    r"(?:on\s+)?the\s+\d{1,2}(?:st|nd|rd|th))\b", re.I)
_CAL_TAIL = re.compile(r"\b(?:to|in|on|into)\s+(?:my\s+|the\s+)?(?:google\s+)?calendar\b", re.I)
_FROM_TO = re.compile(r"\bfrom\s+\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?\s*(?:to|until|till|-)\s*\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?", re.I)
_FOR_DUR = re.compile(r"\bfor\s+(?:about\s+)?(?:half\s+an?\s+hour|[\w.\-]+(?:\s+[\w\-]+)?\s*(?:hours?|hrs?|minutes?|mins?)"
                      r"(?:\s+and\s+a\s+half)?)\b", re.I)
_ADDR = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s or "").strip(" ,.;:-")
    s = re.sub(r"^(?:(?:a|an|the|to|for|and|at|on|in)\s+)+", "", s, flags=re.I)
    s = re.sub(r"(?:\s+(?:at|on|in|for|and|to|from|with))+$", "", s, flags=re.I)
    return s.strip(" ,.;:-")


def parse_event_command(command: str, now: datetime | None = None) -> CalEvent:
    """Parse a create command into a CalEvent (not saved). Raises ValueError with a spoken message."""
    from utils.voice_parse import remove_time_phrases, strip_wake
    now = now or _now()
    original = _LEAD.sub("", strip_wake(command).strip()).strip()
    start, end = when.parse_span(original, now)
    m = _VERB.match(original)
    kind = (m.group("kind") or "").lower() if m else ""
    rest = original[m.end():] if m else original

    people: list[str] = []
    mw = _WITH.search(rest)
    if mw:
        people = [p.strip() for p in re.split(r"\s*(?:,|\band\b|&)\s*", mw.group("w")) if p.strip()]
        rest = rest[:mw.start()] + " " + rest[mw.end():]
    explicit = ""
    mt = _TITLE.search(rest)
    if mt:
        explicit = mt.group("t").strip()
        rest = rest[:mt.start()] + " " + rest[mt.end():]
    rest = _CAL_TAIL.sub(" ", rest)
    rest = _FROM_TO.sub(" ", rest)
    rest = _FOR_DUR.sub(" ", rest)
    rest = _DAY_WORDS.sub(" ", rest)
    rest = remove_time_phrases(rest)
    leftover = _tidy(rest)

    names = [p for p in people if not _ADDR.match(p)]
    label = kind.replace("calendar event", "event").capitalize() if kind else ""
    if explicit:
        title = explicit[:1].upper() + explicit[1:]
    elif leftover and len(leftover) <= 80:
        title = leftover[:1].upper() + leftover[1:]
    else:
        title = label or "Meeting"
    if names and not explicit and not leftover:
        title = f"{label or 'Meeting'} with {_join([n[:1].upper() + n[1:] for n in names])}"
    attendees = [p if _ADDR.match(p) else p[:1].upper() + p[1:] for p in people]

    if start is None:
        raise ValueError(f"What time should {title} start? Say it again with a time, for example "
                         f"'schedule a meeting with Ravi tomorrow at 5'.")
    if end is None:
        end = start + timedelta(minutes=when.parse_minutes(original) or DEFAULT_MINUTES)
    if start < now - timedelta(minutes=1):
        raise ValueError("That time has already passed. Please give a time in the future.")
    return CalEvent(title=title[:120], start=start, end=end, attendees=attendees)


def handle_create(orch, command: str) -> bool:
    now = _now()
    try:
        ev = parse_event_command(command, now)
    except ValueError as e:
        orch.speak(str(e))
        return True
    backend = get_backend()
    clash = ""
    try:
        overlapping = [e for e in backend.list_events(ev.start, ev.end) if not e.all_day]
        if overlapping:
            clash = f" Note: it overlaps with {overlapping[0].title} at {when.clock_label(overlapping[0].start)}."
    except Exception as e:  # noqa: BLE001
        logger.debug("overlap check failed: %s", type(e).__name__)
    with _lock:
        _PENDING.clear()
        _PENDING.update({"event": ev, "since": time.monotonic()})
    orch.speak(f"I'll add {describe_event(ev, now)} to {backend.name}.{clash} "
               "Say 'confirm event' to add it, or 'cancel event'.")
    return True


def pending_event() -> CalEvent | None:
    with _lock:
        if not _PENDING:
            return None
        if time.monotonic() - _PENDING["since"] > PENDING_TTL:
            _PENDING.clear()
            return None
        return _PENDING["event"]


def handle_confirm(orch, command: str) -> bool:
    ev = pending_event()
    if ev is None:
        orch.speak("There's no event waiting to be added. Tell me the meeting again, for example "
                   "'schedule a meeting with Ravi tomorrow at 5'.")
        return True
    backend = get_backend()
    try:
        saved = backend.add_event(ev)
    except Exception as e:  # noqa: BLE001
        logger.warning("calendar add failed: %s", type(e).__name__)
        orch.speak(f"I couldn't add it to {backend.name} ({type(e).__name__}). Nothing was created.")
        return True
    with _lock:
        _PENDING.clear()
    orch.speak(f"Done. {saved.title} is on {backend.name}, {when.day_label(saved.start.date(), _now())} at "
               f"{when.clock_label(saved.start)}." + _setup_note(backend))
    return True


def handle_discard(orch, command: str) -> bool:
    with _lock:
        had = bool(_PENDING)
        _PENDING.clear()
    if had:
        orch.speak("Okay, I didn't add that event.")
    else:
        orch.speak("There's no new event waiting. I can't cancel events that are already on your calendar yet; "
                   "please do that in your calendar app.")
    return True


# ------------------------------------------------------------------------------------------------------ setup
def _start_setup_thread(orch) -> None:
    def _run():
        try:
            msg = gcal.run_setup(_data(gcal.CREDENTIALS_FILE), _data(gcal.TOKEN_FILE))
        except Exception as e:  # noqa: BLE001
            msg = f"Google Calendar setup didn't finish: {type(e).__name__}."
        try:
            orch.speak(msg)
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=_run, daemon=True, name="flexie-gcal-setup").start()


def handle_setup(orch, command: str) -> bool:
    import os
    missing = gcal.missing_packages(for_setup=True)
    if missing:
        try:
            from core.features.packages import suggest
            suggest(missing, then_intent="calendar_setup", then_cmd="set up google calendar")
            ask = " Say 'install them and set it up' and I'll do both."
        except Exception:  # noqa: BLE001
            ask = " Install them, then say 'set up google calendar' again."
        orch.speak("To connect Google Calendar I need the Python packages " + _join(missing) + "." + ask)
        return True
    if not os.path.isfile(_data(gcal.CREDENTIALS_FILE)):
        orch.speak("I need your Google OAuth client file first. In Google Cloud Console, enable the Calendar API, create "
                   "an OAuth client of type Desktop app, download it and save it as google_credentials.json in "
                   "Flexie's data folder. Then say 'set up google calendar' again.")
        return True
    orch.speak("Opening Google sign-in in your browser. Approve calendar access and I'll tell you when it's connected.")
    _start_setup_thread(orch)
    return True


# ------------------------------------------------------------------------------------------------------ routes
_NOT_RECURRING = r"(?!.*\b(?:every|each|daily|weekly|remind(?:er)?s?)\b)"
_HAS_CLOCK = r"(?=.*(?:\bat\s+\d|\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m|p\.m)\b|\bnoon\b|\bmidnight\b|\bfrom\s+\d))"

register(
    "calendar_read", handle_read,
    patterns=[
        (r"^" + _NOT_RECURRING + r".*\b(?:what(?:'s|s|\s+is)|whats|anything|is\s+there\s+anything)\s+(?:on|in)\s+"
         r"(?:my|the)\s+(?:google\s+)?(?:calendar|agenda)\b", 0.96),
        (r"^\s*(?:please\s+)?(?:show|read|check|list|tell)\s+(?:me\s+)?(?:my|the)\s+(?:google\s+)?(?:calendar|agenda)"
         r"(?:\s+(?:for|today|tomorrow|this|next|on)\b|\W*$)", 0.95),
        (r"\b(?:what(?:'s|s|\s+is)|whats|when(?:'s|s|\s+is)|tell\s+me|read)\s+(?:me\s+)?(?:my\s+|the\s+)?next\s+"
         r"(?:meeting|event|appointment|call)\b", 0.96),
        (r"^\s*(?:my\s+)?next\s+(?:meeting|event|appointment)\W*$", 0.95),
        (r"^\s*(?:hey\s+)?(?:am\s+i|are\s+we)\s+(?:free|busy|available)\b", 0.95),
        (r"\bdo\s+i\s+have\s+(?:any\s+)?(?:meetings?|events?|appointments?)\b", 0.95),
        (r"\bwhat\s+(?:meetings|events|appointments)\s+(?:do\s+i\s+have|are\s+there|have\s+i\s+got)\b", 0.95),
        (r"^\s*(?:what\s+are|show|list|read)\s+(?:me\s+)?my\s+(?:meetings|events|appointments)\b", 0.95),
    ],
    summary="read the user's calendar: events today/tomorrow/this week, next meeting, or whether they are free at a time",
    effect="read", online=False, example="what's on my calendar tomorrow")

register(
    "calendar_event", handle_create,
    patterns=[
        (r"^\s*(?:(?:please|can\s+you|could\s+you|would\s+you)\s+)*(?:schedule|book|set\s+up|arrange|create|add|put)\s+"
         r"(?:(?:a|an|the|new|my)\s+)*(?:calendar\s+event|meeting|event|appointment|call)\b"
         r"(?!.*\b(?:every|each|daily|weekly|reminder|app|application|website|site|page|project|mode)\b)" + _HAS_CLOCK, 0.96),
        (r"^\s*(?:please\s+)?(?:add|put)\s+" + _NOT_RECURRING + r".+?\s+(?:to|in|on|into)\s+(?:my\s+|the\s+)?"
         r"(?:google\s+)?calendar\b", 0.95),
    ],
    summary="create a calendar event or meeting (title, day, time, length, people); reads it back and waits for 'confirm event'",
    effect="send", online=False, example="schedule a meeting with Ravi tomorrow at 5 for 30 minutes")

register(
    "calendar_confirm", handle_confirm,
    patterns=[(r"^\s*(?:yes\W*\s*)?(?:please\s+)?(?:confirm|create|add|book|save)\s+(?:the\s+|that\s+|this\s+)?"
               r"(?:new\s+)?(?:event|meeting|appointment)\W*$", 0.97)],
    summary="create the calendar event Flexie just read back", effect="send", online=False, example="confirm event")

register(
    "calendar_discard", handle_discard,
    patterns=[(r"^\s*(?:no\W*\s*)?(?:cancel|discard|scrap|forget|drop)\s+(?:the\s+|that\s+|this\s+)?(?:new\s+)?"
               r"(?:event|meeting|appointment)\W*$", 0.96)],
    summary="drop the calendar event Flexie was about to create", effect="write", online=False, example="cancel event")

register(
    "calendar_setup", handle_setup,
    patterns=[(r"^\s*(?:please\s+)?(?:set\s*up|connect|link|configure)\s+(?:my\s+)?google\s+calendar\b", 0.97)],
    summary="connect Google Calendar (opens Google sign-in)", effect="write", online=True,
    example="set up google calendar")


def _main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "setup":
        print(gcal.run_setup(_data(gcal.CREDENTIALS_FILE), _data(gcal.TOKEN_FILE)))
        return 0
    if len(argv) >= 1 and argv[0] == "status":
        for ok, msg in status():
            print(("OK   " if ok else "WARN ") + msg)
        return 0
    print("usage: python -m core.features.calendar setup|status")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
