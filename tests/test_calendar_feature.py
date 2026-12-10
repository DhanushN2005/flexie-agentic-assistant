"""Calendar feature: offline ICS store, natural times, read/create/confirm handlers, Google connector with a fake service."""
import importlib
from datetime import datetime, timedelta

import pytest

from core import feature_registry as fr
from core.connectors import google_calendar as gcal
from core.connectors import when
from core.connectors.ics_calendar import CalEvent, IcsCalendar, parse_ics
from core.features import calendar as cal

NOW = datetime(2026, 12, 8, 10, 0)          # a Tuesday


class Orch:
    def __init__(self):
        self.spoken = []
        self.is_processing = False

    def speak(self, text, **kw):
        self.spoken.append(text)


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    fr.load_all()
    if fr.get("calendar_read") is None:          # another test reset the registry: register again
        importlib.reload(cal)
    store = IcsCalendar(str(tmp_path / "cal.ics"))
    cal.set_backend_for_tests(store)
    cal._PENDING.clear()
    monkeypatch.setattr(cal, "_now", lambda: NOW)
    yield store
    cal.set_backend_for_tests(None)
    cal._PENDING.clear()


# ------------------------------------------------------------------------------------------- ics
def test_ics_round_trip_and_range(tmp_path):
    store = IcsCalendar(str(tmp_path / "x.ics"))
    store.add_event(CalEvent("Standup, daily; team", NOW + timedelta(hours=1), NOW + timedelta(hours=1, minutes=15),
                             attendees=["ravi@example.com", "Ana"]))
    store.add_event(CalEvent("Tomorrow thing", NOW + timedelta(days=1), NOW + timedelta(days=1, hours=1)))
    text = (tmp_path / "x.ics").read_text(encoding="utf-8")
    assert text.startswith("BEGIN:VCALENDAR") and text.rstrip().endswith("END:VCALENDAR")
    assert text.count("BEGIN:VEVENT") == 2
    today = store.list_events(NOW.replace(hour=0), NOW.replace(hour=0) + timedelta(days=1))
    assert [e.title for e in today] == ["Standup, daily; team"]
    assert today[0].attendees == ["ravi@example.com", "Ana"] and today[0].uid.endswith("@flexie")


def test_ics_parse_folded_utc_allday_and_duration():
    raw = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:Long title that is\r\n  folded\r\n"
           "DTSTART;VALUE=DATE:20261209\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nUID:b\r\nSUMMARY:Dur\r\nDTSTART:20261209T090000\r\nDURATION:PT45M\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nUID:c\r\nSUMMARY:Utc\r\nDTSTART:20261209T120000Z\r\nDTEND:20261209T130000Z\r\nEND:VEVENT\r\n"
           "END:VCALENDAR\r\n")
    ev = {e.uid: e for e in parse_ics(raw)}
    assert ev["a"].title == "Long title that is folded" and ev["a"].all_day
    assert ev["b"].end - ev["b"].start == timedelta(minutes=45)
    assert ev["c"].end - ev["c"].start == timedelta(hours=1) and ev["c"].start.tzinfo is None


# ------------------------------------------------------------------------------------------- times
def test_clock_day_range_and_minutes():
    assert when.parse_clock("am i free at 5") == (17, 0)
    assert when.parse_clock("at 10") == (10, 0)
    assert when.parse_clock("5:30 am") == (5, 30)
    assert when.parse_day("on friday", NOW).weekday() == 4
    assert when.parse_day("next tuesday", NOW) == NOW.date() + timedelta(days=7)
    assert when.parse_day("december 12th", NOW).day == 12
    s, e, label = when.parse_range("what's on my calendar this week", NOW)
    assert label == "this week" and e.weekday() == 0 and e > s
    assert when.parse_range("anything tomorrow", NOW)[2] == "tomorrow"
    assert when.parse_minutes("for 30 minutes") == 30
    assert when.parse_minutes("for an hour") == 60
    assert when.parse_minutes("for half an hour") == 30


@pytest.mark.parametrize("cmd,title,start,minutes,people", [
    ("schedule a meeting with Ravi tomorrow at 5 for 30 minutes", "Meeting with Ravi", datetime(2026, 12, 9, 17), 30, ["Ravi"]),
    ("add an event dentist tomorrow at 5", "Dentist", datetime(2026, 12, 9, 17), 60, []),
    ("book a call called budget review on friday from 3 to 4 pm", "Budget review", datetime(2026, 12, 11, 15), 60, []),
    ("schedule a meeting with Ana and bob@x.com on december 12 at 10 for an hour", "Meeting with Ana",
     datetime(2026, 12, 12, 10), 60, ["Ana", "bob@x.com"]),
    ("schedule a meeting at 9am", "Meeting", datetime(2026, 12, 9, 9), 60, []),
])
def test_parse_event_command(cmd, title, start, minutes, people):
    ev = cal.parse_event_command(cmd, NOW)
    assert ev.title == title and ev.start == start
    assert ev.end - ev.start == timedelta(minutes=minutes) and ev.attendees == people


def test_parse_event_without_time_asks():
    with pytest.raises(ValueError, match="What time"):
        cal.parse_event_command("add dentist to my calendar", NOW)


# ------------------------------------------------------------------------------------------- handlers
def test_create_reads_back_and_only_confirm_creates(_iso):
    o = Orch()
    assert cal.handle_create(o, "schedule a meeting with Ravi tomorrow at 5 for 30 minutes")
    assert "Meeting with Ravi" in o.spoken[-1] and "confirm event" in o.spoken[-1] and "30 minutes" in o.spoken[-1]
    assert _iso.all_events() == []                                  # nothing created yet
    assert cal.handle_confirm(o, "confirm event")
    evs = _iso.all_events()
    assert len(evs) == 1 and evs[0].start == datetime(2026, 12, 9, 17) and "Done" in o.spoken[-1]
    cal.handle_confirm(o, "confirm event")                         # nothing waiting any more
    assert "no event waiting" in o.spoken[-1] and len(_iso.all_events()) == 1


def test_discard_and_expiry(_iso, monkeypatch):
    o = Orch()
    cal.handle_create(o, "add an event dentist tomorrow at 5")
    cal.handle_discard(o, "cancel event")
    assert "didn't add" in o.spoken[-1]
    cal.handle_create(o, "add an event dentist tomorrow at 5")
    cal._PENDING["since"] -= cal.PENDING_TTL + 1
    cal.handle_confirm(o, "confirm event")
    assert _iso.all_events() == [] and "no event waiting" in o.spoken[-1]


def test_create_warns_about_overlap(_iso):
    _iso.add_event(CalEvent("Lunch", datetime(2026, 12, 9, 17), datetime(2026, 12, 9, 18)))
    o = Orch()
    cal.handle_create(o, "schedule a meeting with Ravi tomorrow at 5:30 pm")
    assert "overlaps with Lunch" in o.spoken[-1]


def test_read_today_next_and_free(_iso):
    _iso.add_event(CalEvent("Standup", datetime(2026, 12, 8, 11), datetime(2026, 12, 8, 11, 30)))
    _iso.add_event(CalEvent("Review", datetime(2026, 12, 8, 17), datetime(2026, 12, 8, 18)))
    o = Orch()
    cal.handle_read(o, "what's on my calendar today")
    assert "2 events today" in o.spoken[-1] and "Standup at 11 AM" in o.spoken[-1]
    cal.handle_read(o, "what's my next meeting")
    assert "Standup" in o.spoken[-1] and "in 1 hour" in o.spoken[-1]
    cal.handle_read(o, "am i free at 5")
    assert o.spoken[-1].startswith("No, you have Review")
    cal.handle_read(o, "am i free at 3")
    assert o.spoken[-1].startswith("Yes, you're free")
    cal.handle_read(o, "what's on my calendar tomorrow")
    assert "Nothing on your calendar tomorrow" in o.spoken[-1]


def test_local_backend_mentions_google_setup_once(monkeypatch):
    cal.set_backend_for_tests(None)
    monkeypatch.setattr(cal, "_told_setup", False)
    monkeypatch.setattr(cal, "_mem_calendar", IcsCalendar(None))
    o = Orch()
    cal.handle_read(o, "what's on my calendar today")
    assert "core.features.calendar setup" in o.spoken[-1]
    cal.handle_read(o, "what's on my calendar today")
    assert "setup" not in o.spoken[-1]


# ------------------------------------------------------------------------------------------- google (fake service)
class _Req:
    def __init__(self, result):
        self.result = result

    def execute(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Events:
    def __init__(self, items, fail=False):
        self.items, self.fail, self.inserted = items, fail, []

    def list(self, **kw):
        assert kw["singleEvents"] is True and kw["calendarId"] == "primary"
        return _Req(RuntimeError("offline") if self.fail else {"items": self.items})

    def insert(self, calendarId, body, sendUpdates):
        self.inserted.append((body, sendUpdates))
        return _Req({"id": "g123"})


class _Service:
    def __init__(self, ev):
        self.ev = ev

    def events(self):
        return self.ev


def test_google_list_and_insert_with_fake_service():
    ev = _Events([{"id": "1", "summary": "Sync", "start": {"dateTime": "2026-12-08T15:00:00+00:00"},
                   "end": {"dateTime": "2026-12-08T15:30:00+00:00"}, "attendees": [{"email": "a@b.co"}]},
                  {"id": "2", "summary": "Holiday", "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}},
                  {"id": "3", "status": "cancelled", "start": {"date": "2026-12-08"}}])
    g = gcal.GoogleCalendar("unused-token.json", service=_Service(ev))
    got = g.list_events(NOW.replace(hour=0), NOW.replace(hour=0) + timedelta(days=1))
    assert {e.title for e in got} == {"Sync", "Holiday"}
    assert next(e for e in got if e.title == "Holiday").all_day
    saved = g.add_event(CalEvent("Meet", NOW + timedelta(hours=2), NOW + timedelta(hours=3), attendees=["x@y.com", "Ana"]))
    body, send = ev.inserted[0]
    assert saved.uid == "g123" and send == "all" and body["attendees"] == [{"email": "x@y.com"}]
    assert "T12:00:00" in body["start"]["dateTime"]


def test_google_failure_falls_back_to_local(monkeypatch):
    g = gcal.GoogleCalendar("unused", service=_Service(_Events([], fail=True)))
    cal.set_backend_for_tests(g)
    local = IcsCalendar(None)
    local.add_event(CalEvent("Local thing", datetime(2026, 12, 8, 12), datetime(2026, 12, 8, 13)))
    monkeypatch.setattr(cal, "local_backend", lambda: local)
    o = Orch()
    cal.handle_read(o, "what's on my calendar today")
    assert "couldn't reach Google Calendar" in o.spoken[-1] and "Local thing" in o.spoken[-1]


def test_setup_says_what_is_missing(monkeypatch):
    monkeypatch.setattr(gcal, "missing_packages", lambda for_setup=False: ["google-auth-oauthlib"])
    o = Orch()
    cal.handle_setup(o, "set up google calendar")
    assert "google-auth-oauthlib" in o.spoken[-1]
    assert "pip install google-auth-oauthlib" in gcal.run_setup("nope.json", "tok.json")


def test_setup_needs_client_file(monkeypatch, tmp_path):
    monkeypatch.setattr(gcal, "missing_packages", lambda for_setup=False: [])
    monkeypatch.setattr(cal, "_data", lambda name: str(tmp_path / name))
    started = []
    monkeypatch.setattr(cal, "_start_setup_thread", lambda orch: started.append(1))
    o = Orch()
    cal.handle_setup(o, "connect google calendar")
    assert "google_credentials.json" in o.spoken[-1] and not started
    (tmp_path / gcal.CREDENTIALS_FILE).write_text("{}")
    cal.handle_setup(o, "connect google calendar")
    assert started == [1]


# ------------------------------------------------------------------------------------------- routes
@pytest.mark.parametrize("phrase,intent", [
    ("what's on my calendar today", "calendar_read"),
    ("what's on my calendar this week", "calendar_read"),
    ("am i free at 5", "calendar_read"),
    ("what's my next meeting", "calendar_read"),
    ("do i have any meetings tomorrow", "calendar_read"),
    ("schedule a meeting with ravi tomorrow at 5 for 30 minutes", "calendar_event"),
    ("add an event dentist tomorrow at 5", "calendar_event"),
    ("add dentist at 5 to my calendar", "calendar_event"),
    ("confirm event", "calendar_confirm"),
    ("cancel event", "calendar_discard"),
    ("set up google calendar", "calendar_setup"),
])
def test_routes(phrase, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == intent


@pytest.mark.parametrize("phrase", [
    "remind me to call mom at 5", "schedule check the weather every day at 8am", "schedule a reminder at 5pm",
    "schedule a meeting with the team on friday", "create a calendar app", "schedule a meeting every monday at 9",
])
def test_does_not_steal(phrase):
    from core.router import IntentRouter
    assert not IntentRouter().route(phrase)[0].startswith("calendar_")


def test_catalogue_marks_create_as_asking_first():
    from core.agent.catalogue import needs_confirmation
    assert needs_confirmation("calendar_event") and not needs_confirmation("calendar_read")
