"""Morning digest: parallel collection with timeouts, summary (brain or template, <= 90 words), daily auto-run."""
import importlib
import time
from datetime import datetime

import pytest

from core import feature_registry as fr
from core.connectors.ics_calendar import CalEvent, IcsCalendar
from core.features import calendar as cal
from core.features import digest


class Orch:
    def __init__(self, brain=None):
        self.spoken = []
        self.brain = brain
        self.email = None
        self.weather = None
        self.news = None
        self.memory = None

    def speak(self, text, **kw):
        self.spoken.append(text)


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    fr.load_all()
    if fr.get("morning_digest") is None:
        importlib.reload(digest)
    if fr.get("calendar_read") is None:
        importlib.reload(cal)
    store = IcsCalendar(None)
    cal.set_backend_for_tests(store)
    now = datetime(2026, 12, 8, 7, 30)
    monkeypatch.setattr(cal, "_now", lambda: now)
    monkeypatch.setattr(digest, "_now", lambda: now)
    yield store
    cal.set_backend_for_tests(None)


def test_collect_parallel_skips_slow_failing_and_empty():
    def slow(o):
        time.sleep(2)
        return {"x": 1}

    t0 = time.monotonic()
    got = digest.collect(None, timeout=0.5, sources={
        "ok": lambda o: {"v": 1}, "slow": slow, "boom": lambda o: 1 / 0, "none": lambda o: None})
    assert got == {"ok": {"v": 1}} and time.monotonic() - t0 < 1.5


def test_sources_with_fakes(_setup):
    _setup.add_event(CalEvent("Standup", datetime(2026, 12, 8, 9), datetime(2026, 12, 8, 9, 15)))

    class Mem:
        def list_reminders(self):
            return ["call mom", "pay rent"]

    class News:
        def _fetch_feed(self, cat, n):
            return [{"title": "A"}, {"title": "B"}, {"title": "C"}, {"title": "D"}][:n]

    class Weather:
        def get_current(self, city):
            return "It's 24 degrees and sunny."

    class Mail:
        def _is_configured(self):
            return False

    o = Orch()
    o.memory, o.news, o.weather, o.email = Mem(), News(), Weather(), Mail()
    data = digest.collect(o)
    assert data["calendar"] == {"count": 1, "items": ["Standup at 9 AM"]}
    assert data["reminders"]["reminders"] == ["call mom", "pay rent"]
    assert data["news"]["headlines"] == ["A", "B", "C"]
    assert "sunny" in data["weather"]["text"]
    assert "mail" not in data                                      # not configured: left out, no error


def test_mail_source_uses_peek_without_touching_last_inbox(monkeypatch):
    from core.connectors import mail_peek

    class Mail:
        _last_inbox = ["keep"]

        def _is_configured(self):
            return True

        def get_email_count(self):
            return {"unread": 7, "total": 100}

    monkeypatch.setattr(mail_peek, "peek_unread", lambda e, count=10: [
        {"id": "1", "from": "Old <o@x.com>", "subject": "old"}, {"id": "2", "from": "Alice <a@x.com>", "subject": "Invoice"}])
    o = Orch()
    o.email = Mail()
    got = digest.src_mail(o)
    assert got == {"unread": 7, "top": ["Alice: Invoice", "Old: old"]} and o.email._last_inbox == ["keep"]


DATA = {"calendar": {"count": 2, "items": ["Standup at 9 AM", "Review at 5 PM"]},
        "mail": {"unread": 4, "top": ["Alice: Invoice"]},
        "weather": {"text": "It's 24 degrees and sunny"},
        "reminders": {"reminders": ["call mom"], "count": 1},
        "news": {"headlines": ["A happened", "B happened", "C happened"]}}


def test_template_summary_is_short_and_complete():
    s = digest.template_summary(DATA)
    assert s.startswith("Good morning") and "2 events today" in s and "4 unread emails" in s
    assert "call mom" in s and "A happened" in s and len(s.split()) <= digest.MAX_WORDS
    assert "couldn't reach" in digest.template_summary({})


def test_brain_summary_used_capped_and_fallbacks():
    class Brain:
        def __init__(self, reply):
            self.reply, self.prompts = reply, []

        def ask(self, prompt, **kw):
            self.prompts.append(prompt)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    b = Brain("**Morning!** " + "word " * 200)
    out = digest.make_summary(Orch(b), DATA)
    assert len(out.split()) <= digest.MAX_WORDS and "*" not in out and "Alice: Invoice" in b.prompts[0]
    assert digest.make_summary(Orch(Brain(RuntimeError("x"))), DATA).startswith("Good morning")
    assert digest.make_summary(Orch(Brain("Error: offline")), DATA).startswith("Good morning")
    assert digest.make_summary(Orch(None), DATA).startswith("Good morning")


def test_handle_digest_speaks_once_summary(monkeypatch):
    monkeypatch.setattr(digest, "collect", lambda orch: DATA)
    o = Orch()
    assert digest.handle_digest(o, "brief me")
    assert o.spoken[-1].startswith("Good morning")


def test_schedule_daily_briefing_replaces_old(tmp_path):
    from core.scheduler import Scheduler, ScheduleStore
    s = Scheduler(ScheduleStore(str(tmp_path / "sched.json")))
    o = Orch()
    digest.handle_schedule(o, "brief me every morning at 8", scheduler=s)
    assert [(t.prompt, t.kind, t.spec) for t in s.active()] == [("brief me", "cron", "0 8 * * *")]
    assert "every day at 08:00" in o.spoken[-1]
    digest.handle_schedule(o, "brief me every day at 7:30", scheduler=s)
    assert [(t.prompt, t.spec) for t in s.active()] == [("brief me", "30 7 * * *")] and o.spoken[-1].startswith("Updated")


@pytest.mark.parametrize("phrase,intent", [
    ("brief me", "morning_digest"), ("give me my briefing", "morning_digest"), ("morning digest", "morning_digest"),
    ("what's my day look like", "morning_digest"), ("good morning", "morning_digest"),
    ("brief me every morning at 8", "digest_schedule"),
])
def test_routes(phrase, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == intent


def test_controller_phrases_untouched():
    from core.router import IntentRouter
    assert IntentRouter().route("good morning flexie")[0] == "daily_briefing"
    assert IntentRouter().route("schedule morning briefing every day at 8am")[0] != "morning_digest"
