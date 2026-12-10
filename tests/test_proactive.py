"""Proactive alerts: meeting-soon once per event, VIP mail, quiet hours, busy queue, toggle, VIP voice commands."""
import importlib
import time
from datetime import datetime, timedelta

import pytest

from core import feature_registry as fr
from core.connectors.ics_calendar import CalEvent
from core.features import proactive as pa

NOW = datetime(2026, 12, 8, 14, 0)


class Orch:
    def __init__(self):
        self.spoken = []
        self.is_processing = False

    def speak(self, text, **kw):
        self.spoken.append(text)


@pytest.fixture(autouse=True)
def _mem():
    fr.load_all()
    if fr.get("proactive_toggle") is None:
        importlib.reload(pa)
    pa.STATE.path_override = None
    pa.VIPS.path_override = None
    pa.STATE.reset_memory()
    pa.VIPS.reset_memory()
    yield
    pa.STATE.reset_memory()
    pa.VIPS.reset_memory()


def _alerts(orch, events=(), mails=None, quiet="off"):
    calls = {"mail": 0}

    def mail_fn(o):
        calls["mail"] += 1
        return mails() if callable(mails) else mails

    a = pa.ProactiveAlerts(orch, clock=lambda: NOW, events_fn=lambda s, e: [x for x in events if x.start < e and x.end > s],
                           mail_fn=mail_fn, quiet_env=quiet)
    return a, calls


def _ev(title, minutes):
    return CalEvent(title, NOW + timedelta(minutes=minutes), NOW + timedelta(minutes=minutes + 30), uid=title)


def test_quiet_hours():
    assert pa.in_quiet_hours(datetime(2026, 1, 1, 23, 0), "22:00-07:00")
    assert pa.in_quiet_hours(datetime(2026, 1, 1, 6, 59), "22:00-07:00")
    assert not pa.in_quiet_hours(datetime(2026, 1, 1, 7, 0), "22:00-07:00")
    assert pa.in_quiet_hours(datetime(2026, 1, 1, 13, 30), "13:00-14:00")
    assert not pa.in_quiet_hours(datetime(2026, 1, 1, 23, 0), "off")
    assert pa.quiet_window("garbage") == (22 * 60, 7 * 60)


def test_meeting_alert_once_per_event():
    o = Orch()
    a, _ = _alerts(o, events=[_ev("Design review", 10), _ev("Later", 45)])
    assert a.tick() == ["Your meeting Design review starts in 10 minutes."]
    assert a.tick() == []                                           # dedupe
    b, _ = _alerts(o, events=[_ev("Design review", 10)])            # a new instance (restart) remembers too
    assert b.tick() == []


def test_busy_queues_then_speaks_and_stale_alert_dropped():
    o = Orch()
    o.is_processing = True
    a, _ = _alerts(o, events=[_ev("Sync", 5)])
    assert a.tick() == [] and len(a.queue) == 1
    o.is_processing = False
    assert a.flush() == ["Your meeting Sync starts in 5 minutes."]
    o2 = Orch()
    o2.is_processing = True
    c, _ = _alerts(o2, events=[_ev("Old", 3)])
    c.tick()
    o2.is_processing = False
    assert c.flush(NOW + timedelta(minutes=10)) == [] and c.queue == []   # meeting already started: not said late


def test_pending_confirmation_counts_as_busy():
    o = Orch()
    o.controller = type("C", (), {"pending_confirmation": "delete x"})()
    a, _ = _alerts(o, events=[_ev("Sync", 5)])
    assert a.tick() == [] and a.queue


def test_quiet_hours_hold_alerts():
    o = Orch()
    a, _ = _alerts(o, events=[_ev("Late call", 5)], quiet="00:00-23:59")
    assert a.tick() == [] and o.spoken == []


def test_toggle_off_stops_everything_and_persists(tmp_path):
    pa.STATE.path_override = str(tmp_path / "p.json")
    o = Orch()
    pa.handle_toggle(o, "stop proactive alerts")
    assert not pa.is_enabled() and "off" in o.spoken[-1]
    assert '"enabled": false' in (tmp_path / "p.json").read_text()
    a, _ = _alerts(o, events=[_ev("Sync", 5)])
    assert a.tick() == []
    pa.handle_toggle(o, "turn on proactive alerts")
    assert pa.is_enabled() and a.tick() == ["Your meeting Sync starts in 5 minutes."]


def test_vip_mail_primes_then_announces_only_vips():
    o = Orch()
    box = [{"id": "1", "from": "Boss <boss@corp.com>", "subject": "old one"}]
    a, calls = _alerts(o, mails=lambda: list(box))
    assert a.tick(force_mail=True) == [] and calls["mail"] == 0     # no VIPs: mail is never polled
    pa.add_vip("boss@corp.com")
    pa.add_vip("Alice")
    assert a.tick(force_mail=True) == []                            # first poll only remembers what is there
    box += [{"id": "2", "from": "Alice Smith <alice@x.com>", "subject": "Lunch?"},
            {"id": "3", "from": "Spam <deals@shop.com>", "subject": "50% off"},
            {"id": "4", "from": "Malice <m@x.com>", "subject": "not a vip"}]
    assert a.tick(force_mail=True) == ["New email from Alice Smith: Lunch?."]
    assert a.tick(force_mail=True) == []


def test_mail_poll_is_rate_limited():
    o = Orch()
    pa.add_vip("alice")
    a, calls = _alerts(o, mails=lambda: [])
    a.tick(force_mail=True)
    a.tick()
    assert calls["mail"] == 1


def test_vip_voice_commands():
    o = Orch()
    pa.handle_vip(o, "list my vips")
    assert "empty" in o.spoken[-1]
    pa.handle_vip(o, "add Alice to my VIP list")
    assert pa.list_vips() == ["Alice"] and "Added Alice" in o.spoken[-1]
    pa.handle_vip(o, "add alice to my vips")
    assert "already" in o.spoken[-1]
    pa.handle_vip(o, "add bob@x.com to my vip list")
    pa.handle_vip(o, "list my vips")
    assert "Alice, bob@x.com" in o.spoken[-1]
    pa.handle_vip(o, "remove alice from my vip list")
    assert pa.list_vips() == ["bob@x.com"]
    pa.handle_vip(o, "remove carol from my vips")
    assert "isn't on" in o.spoken[-1]


def test_startup_hook_returns_fast_with_daemon_thread(monkeypatch):
    monkeypatch.setattr(pa, "_instance", None)
    monkeypatch.setattr(pa.ProactiveAlerts, "tick", lambda self, *a, **k: [])
    t0 = time.monotonic()
    pa.start(Orch())
    assert time.monotonic() - t0 < 0.5
    inst = pa._instance
    assert inst._thread.daemon and inst._thread.is_alive()
    inst.stop()


@pytest.mark.parametrize("phrase,intent", [
    ("stop proactive alerts", "proactive_toggle"), ("turn on proactive alerts", "proactive_toggle"),
    ("add alice to my vip list", "vip_manage"), ("remove alice from my vips", "vip_manage"), ("list my vips", "vip_manage"),
])
def test_routes(phrase, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == intent
