"""Voice routines: create / add / run / list / show / delete / schedule, safety at creation, macro-tagged steps."""
import importlib
import json
import threading

import pytest

from core import feature_registry as fr
from core.action_result import ActionResult
from core.features import routines as rt
from core.queue_item import source_of
from core.scheduler import Scheduler, ScheduleStore


class FakeQueue:
    """Runs each queued (cmd, done, holder) item at once with a scripted outcome."""

    def __init__(self, outcomes=None):
        self.items = []
        self.outcomes = outcomes or {}

    def put(self, item):
        self.items.append(item)
        cmd, done, holder = item
        status = self.outcomes.get(str(cmd), "ok")
        holder.append(ActionResult.ok(intent=str(cmd)) if status == "ok" else ActionResult.fail(message=status))
        done.set()


class Orch:
    def __init__(self, outcomes=None):
        self.spoken = []
        self.cmd_queue = FakeQueue(outcomes)
        self.stop_event = threading.Event()

    def speak(self, text, **kw):
        self.spoken.append(text)


@pytest.fixture(autouse=True)
def _store(tmp_path):
    fr.load_all()
    if fr.get("routine_run") is None:
        importlib.reload(rt)
    rt.set_store_path(str(tmp_path / "routines.json"))
    yield tmp_path / "routines.json"
    rt.set_store_path(None)


def _route(text):
    from core.router import IntentRouter
    return IntentRouter().route(text)[0]


def test_create_parses_name_and_steps_and_persists(_store):
    o = Orch()
    rt.handle_create(o, "create a routine called work mode: open vscode, play lofi music, set volume to 30")
    assert rt.load() == {"work mode": ["open vscode", "play lofi music", "set volume to 30"]}
    data = json.loads(_store.read_text(encoding="utf-8"))
    assert data["routines"]["work mode"]["steps"][0] == "open vscode"
    assert "3 steps" in o.spoken[-1] and "run work mode" in o.spoken[-1]


def test_create_refuses_dangerous_and_power_steps_with_reason():
    o = Orch()
    rt.handle_create(o, "create a routine called cleanup: open notepad, delete all my temp files, shut down the pc")
    assert rt.load()["cleanup"] == ["open notepad"]
    msg = o.spoken[-1]
    assert "delete all my temp files" in msg and "shut down the pc" in msg and "power action" in msg


def test_wait_steps_are_normalised_and_not_counted():
    o = Orch()
    rt.handle_create(o, "make a routine named focus: mute notifications, wait five seconds, open spotify")
    assert rt.load()["focus"] == ["mute notifications", "wait 5 seconds", "open spotify"]
    slept = []
    runner = Orch()
    runner.stop_event = None
    msg = rt.run_steps(runner, "focus", rt.load()["focus"], sleep=slept.append)
    assert "all 2 steps ran" in msg and slept == [5.0]


def test_run_puts_macro_tagged_steps_in_order_and_reports_failures():
    rt.save({"work mode": ["open vscode", "play lofi", "set volume to 30"]})
    o = Orch(outcomes={"play lofi": "failed"})
    o.stop_event = None
    rt.handle_run(o, "run work mode", background=False)
    cmds = [i[0] for i in o.cmd_queue.items]
    assert [str(c) for c in cmds] == ["open vscode", "play lofi", "set volume to 30"]
    assert all(source_of(c) == "macro" for c in cmds)
    assert o.spoken[-1] == "Routine 'work mode': 2 of 3 steps ran; 'play lofi' failed."


def test_blocked_step_is_explained_and_interrupt_stops():
    rt.save({"r": ["open vscode", "email bob"]})
    o = Orch(outcomes={"email bob": "blocked"})
    rt.handle_run(o, "start my r routine", background=False)
    assert "needs your OK" in o.spoken[-1]
    o2 = Orch(outcomes={"a": "interrupted"})
    assert rt.run_steps(o2, "x", ["a", "b"]).startswith("Stopped routine 'x' after 0 of 2")


def test_builtin_macros_are_listed_and_runnable_but_read_only():
    o = Orch()
    rt.handle_list(o, "list my routines")
    assert "start coding mode" in o.spoken[-1] and "research mode" in o.spoken[-1]
    rt.handle_run(o, "run research mode", background=False)
    assert [str(i[0]) for i in o.cmd_queue.items] == ["open browser", "new tab"]
    rt.handle_delete(o, "delete routine research mode")
    assert "built-in" in o.spoken[-1]


def test_add_show_delete():
    o = Orch()
    rt.handle_create(o, "create a routine called work mode: open vscode")
    rt.handle_add_step(o, "add set volume to 30 to work mode")
    assert rt.load()["work mode"] == ["open vscode", "set volume to 30"]
    rt.handle_add_step(o, "add uninstall chrome to work mode")
    assert rt.load()["work mode"] == ["open vscode", "set volume to 30"] and "left out" in o.spoken[-1]
    rt.handle_show(o, "show work mode")
    assert "1. open vscode, 2. set volume to 30" in o.spoken[-1]
    rt.handle_delete(o, "delete routine work mode")
    assert "work mode" not in rt.load()


def test_routine_cannot_start_a_routine():
    rt.save({"work mode": ["open vscode"]})
    o = Orch()
    rt.handle_create(o, "create a routine called loop: run work mode, open notepad")
    assert rt.load()["loop"] == ["open notepad"]


def test_schedule_uses_scheduler_and_delete_cancels_it(tmp_path):
    rt.save({"work mode": ["open vscode"]})
    s = Scheduler(ScheduleStore(str(tmp_path / "sched.json")), is_dangerous=lambda p: False)
    o = Orch()
    rt.handle_schedule(o, "run work mode every weekday at 9", scheduler=s)
    (task,) = s.active()
    assert task.prompt == "run routine work mode" and task.kind == "cron" and task.spec.endswith("1-5")
    assert _route(task.prompt) == "routine_run"
    rt.handle_delete(o, "delete routine work mode", scheduler=s)
    assert not s.active()


def test_router_phrases():
    rt.save({"work mode": ["open vscode"]})
    assert _route("create a routine called work mode: open vscode, play lofi music, set volume to 30") == "routine_create"
    assert _route("add mute notifications to work mode") == "routine_add_step"
    assert _route("run work mode") == "routine_run"
    assert _route("start my work mode routine") == "routine_run"
    assert _route("list my routines") == "routine_list"
    assert _route("show work mode") == "routine_show"
    assert _route("delete routine work mode") == "routine_delete"
    assert _route("run work mode every weekday at 9") == "routine_schedule"
    # unknown names and everyday phrasings are left alone
    assert _route("run notepad") != "routine_run"
    assert _route("add milk to my shopping list") != "routine_add_step"
    assert _route("show my screen") != "routine_show"


def test_store_never_touches_real_file_under_pytest(monkeypatch, tmp_path):
    rt.set_store_path(None)
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    rt.save({"x": ["open notepad"]})
    assert rt.load() == {"x": ["open notepad"]}
    assert not (tmp_path / rt.FILE_NAME).exists()
