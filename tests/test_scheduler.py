import json
import os
from datetime import datetime

import pytest

from core import scheduler as S
from core.scheduler import (
    CronError,
    PhraseError,
    ScheduledTask,
    Scheduler,
    ScheduleStore,
    compute_next,
    next_cron,
    parse_cron,
    parse_schedule_command,
)

NOW = datetime(2026, 12, 8, 10, 0)          # a Tuesday


class Clock:
    def __init__(self, dt):
        self.t = dt.timestamp()

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


# ------------------------------------------------------------------------------------------------ cron
def test_cron_fields():
    c = parse_cron("*/15 9-17 * * 1-5")
    assert c.minutes == {0, 15, 30, 45} and c.hours == set(range(9, 18)) and c.weekdays == {1, 2, 3, 4, 5}
    assert parse_cron("0 8 1,15 * *").days == {1, 15}
    assert parse_cron("0 0 * * 7").weekdays == {0}
    assert parse_cron("0 0 * * 1-7").weekdays == set(range(7))
    assert parse_cron("0 0 * * mon,fri").weekdays == {1, 5}
    assert parse_cron("5/20 * * * *").minutes == {5, 25, 45}


@pytest.mark.parametrize("bad", ["", "* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "*/0 * * * *", "5-1 * * * *", "x * * * *"])
def test_cron_rejects_bad(bad):
    with pytest.raises(CronError):
        parse_cron(bad)


def test_next_cron():
    assert next_cron("0 8 * * *", NOW) == datetime(2026, 12, 9, 8, 0)
    assert next_cron("*/15 * * * *", NOW) == datetime(2026, 12, 8, 10, 15)
    assert next_cron("0 9 * * 1", NOW) == datetime(2026, 12, 14, 9, 0)            # next Monday
    assert next_cron("30 10 * * *", NOW) == datetime(2026, 12, 8, 10, 30)
    assert next_cron("0 0 29 2 *", NOW) == datetime(2028, 2, 29, 0, 0)
    assert next_cron("0 9 13 * 5", NOW) == datetime(2026, 12, 11, 9, 0)           # dom OR dow when both are set


# ------------------------------------------------------------------------------------------------ phrases
@pytest.mark.parametrize("text,expected", [
    ("schedule check the weather every day at 8am", ("check the weather", "cron", "0 8 * * *")),
    ("every day at 8 a.m. check the weather", ("check the weather", "cron", "0 8 * * *")),
    ("schedule check my mail every 30 minutes", ("check my mail", "interval", "1800")),
    ("schedule play music every half hour", ("play music", "interval", "1800")),
    ("schedule status hourly", ("status", "interval", "3600")),
    ("schedule open spotify tomorrow at 6pm", ("open spotify", "once", "2026-12-09T18:00")),
    ("schedule daily briefing every monday at 9", ("daily briefing", "cron", "0 9 * * 1")),
    ("schedule news every weekday at 7:30", ("news", "cron", "30 7 * * 1-5")),
    ("schedule x every mon and wed at 9pm", ("x", "cron", "0 21 * * 1,3")),
    ("schedule backup every month on the 15th at 2am", ("backup", "cron", "0 2 15 * *")),
    ("schedule tell me a joke in 10 minutes", ("tell me a joke", "once", "2026-12-08T10:10")),
    ("schedule set volume to 20 every evening", ("set volume to 20", "cron", "0 18 * * *")),
    ("schedule weather tonight at 9", ("weather", "once", "2026-12-08T21:00")),
    ("schedule read news on friday at 5pm", ("read news", "once", "2026-12-11T17:00")),
    ("schedule z cron */15 9-17 * * 1-5", ("z", "cron", "*/15 9-17 * * 1-5")),
    ("schedule daily briefing daily at 7am", ("daily briefing", "cron", "0 7 * * *")),
])
def test_phrases(text, expected):
    assert parse_schedule_command(text, NOW) == expected


def test_phrase_errors():
    with pytest.raises(PhraseError):
        parse_schedule_command("schedule check the weather", NOW)          # no time
    with pytest.raises(PhraseError):
        parse_schedule_command("schedule every day at 8am", NOW)           # no prompt
    with pytest.raises(PhraseError):
        parse_schedule_command("schedule x today at 9am", NOW)             # already passed


# ------------------------------------------------------------------------------------------------ due / run
def _sched(clock, danger=lambda p: False, path=None):
    return Scheduler(ScheduleStore(path), clock=clock, is_dangerous=danger)


def test_due_computation_with_fake_clock():
    clock = Clock(NOW)
    s = _sched(clock)
    sent = []
    s._submit = sent.append
    s.add("check mail", "interval", "1800")
    s.add("weather", "cron", "0 8 * * *")
    s.add("open spotify", "once", "2026-12-08T10:05")
    assert s.run_due() == []
    clock.advance(5 * 60)
    assert [t.prompt for t, o in s.run_due()] == ["open spotify"] and sent == ["open spotify"]
    assert s.get("3").enabled is False and len(s.active()) == 2
    clock.advance(25 * 60)
    assert [t.prompt for t, _ in s.run_due()] == ["check mail"]
    clock.t = datetime(2026, 12, 9, 8, 0).timestamp()
    fired = [t.prompt for t, _ in s.run_due()]
    assert fired == ["check mail", "weather"]
    assert s.get("2").next_run == datetime(2026, 12, 10, 8, 0).timestamp()
    assert 0 < s.seconds_until_next() <= S.MAX_SLEEP


def test_missed_runs_fire_once_not_a_burst(tmp_path):
    path = str(tmp_path / "s.json")
    clock = Clock(NOW)
    s = _sched(clock, path=path)
    s.add("check mail", "interval", "600")
    clock.advance(10 * 3600)                             # Flexie closed for 10 h: 60 slots missed
    s2 = _sched(clock, path=path)                        # restart
    sent = []
    s2._submit = sent.append
    s2.run_due()
    s2.run_due()
    assert sent == ["check mail"]
    assert s2.get("1").next_run == clock() + 600


def test_stale_cron_is_skipped_not_run():
    clock = Clock(NOW)
    s = _sched(clock)
    sent = []
    s._submit = sent.append
    s.add("weather", "cron", "0 11 * * *")
    clock.t = datetime(2026, 12, 9, 2, 0).timestamp()    # 15 h late
    [(t, outcome)] = s.run_due()
    assert sent == [] and "missed" in outcome and t.next_run == datetime(2026, 12, 9, 11, 0).timestamp()


def test_dangerous_prompt_is_skipped_and_logged():
    clock = Clock(NOW)
    s = _sched(clock, danger=lambda p: "delete" in p)
    sent = []
    s._submit = sent.append
    s.add("delete all files on desktop", "interval", "600")
    s.add("check weather", "interval", "600")
    clock.advance(600)
    out = {t.prompt: o for t, o in s.run_due()}
    assert sent == ["check weather"]
    assert out["delete all files on desktop"].startswith("skipped")
    assert s.get("1").last_result.startswith("skipped") and s.get("1").last_run is None


def test_default_danger_uses_danger_gate():
    assert S._default_danger("delete all files on desktop") is True
    assert S._default_danger("shutdown the computer") is True
    assert S._default_danger("check the weather") is False


def test_submit_error_is_recorded():
    clock = Clock(NOW)
    s = _sched(clock)

    def bad(_):
        raise RuntimeError("queue closed")
    s._submit = bad
    s.add("x", "interval", "60")
    clock.advance(60)
    [(t, o)] = s.run_due()
    assert o.startswith("error") and t.next_run is not None


# ------------------------------------------------------------------------------------------------ store
def test_store_round_trip(tmp_path):
    path = str(tmp_path / "flexie_schedule.json")
    clock = Clock(NOW)
    s = _sched(clock, path=path)
    s.add("weather", "cron", "0 8 * * *")
    s.add("mail", "interval", "1800")
    s.cancel("1")
    data = json.load(open(path, encoding="utf-8"))
    assert data["next_id"] == 3 and [t["prompt"] for t in data["tasks"]] == ["mail"]
    s2 = _sched(clock, path=path)
    assert [t.to_dict() for t in s2.tasks] == [t.to_dict() for t in s.tasks]
    assert s2.add("news", "interval", "600").id == "3"
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]


def test_store_is_memory_only_under_pytest_without_path(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    st = ScheduleStore()
    assert st.path is None
    st.save([ScheduledTask("1", "x", "interval", "60")], 2)
    assert os.listdir(tmp_path) == []


def test_corrupt_store_starts_empty(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json", encoding="utf-8")
    assert ScheduleStore(str(p)).load() == ([], 1)


def test_compute_next_once_in_past_is_none():
    assert compute_next("once", "2026-12-08T09:00", NOW.timestamp()) is None


# ------------------------------------------------------------------------------------------------ handler + routing
class _Orch:
    def __init__(self):
        self.spoken = []

    def speak(self, t, **k):
        self.spoken.append(t)


@pytest.fixture
def fresh(monkeypatch):
    s = Scheduler(ScheduleStore(None), is_dangerous=lambda p: "delete" in p)
    monkeypatch.setattr(S, "_instance", s)
    return s


def test_handler_add_list_cancel(fresh):
    from core.handlers.schedule import handle_schedule
    o = _Orch()
    handle_schedule(o, "schedule check the weather every day at 8am")
    handle_schedule(o, "schedule check my mail every 30 minutes")
    assert "Scheduled check the weather" in o.spoken[0] and len(fresh.active()) == 2
    handle_schedule(o, "list my schedules")
    assert "2 scheduled tasks" in o.spoken[-1] and "every 30 minutes" in o.spoken[-1]
    handle_schedule(o, "cancel schedule 1")
    assert "Cancelled: check the weather" in o.spoken[-1]
    assert [t.prompt for t in fresh.active()] == ["check my mail"]
    handle_schedule(o, "cancel schedule 1")                     # positions renumber after a cancel
    assert fresh.active() == []


def test_handler_refuses_dangerous(fresh):
    from core.handlers.schedule import handle_schedule
    o = _Orch()
    handle_schedule(o, "schedule delete all files every day at 8am")
    assert fresh.active() == [] and "won't run" in o.spoken[-1]


@pytest.mark.parametrize("phrase", [
    "schedule check the weather every day at 8am", "schedule open spotify tomorrow at 6pm",
    "list my schedules", "what's scheduled", "cancel schedule 2", "cancel all schedules",
])
def test_schedule_phrases_route(phrase):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == "schedule"


@pytest.mark.parametrize("phrase,intent", [
    ("schedule a meeting with the team on friday", "automation"),
    ("schedule a reminder at 5pm", "remind_me"),
    ("list automations", "automation"),
])
def test_old_routes_unchanged(phrase, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == intent
