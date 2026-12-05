"""Regression tests for the five bugs found in the project review.

1. a forgotten/remembered fact must not be answered from the 45 s response cache
2. the meeting summary must be saved as UTF-8 in the workspace (cp1252 crashed on arrows/emoji)
3. handle_status regexes need real word boundaries (they contained backspace characters)
4. opening Chrome must not use shell=True and must fall back to the default browser
5. the watchdog must replace a hung action worker so queued commands still run
"""
import logging
import queue
import threading
import time
import types
from collections import OrderedDict

import pytest

from core.brain import Brain
from core.memory_facade import MemoryFacade


# ----------------------------------------------------------------- 1. cache
def _brain(impl):
    b = Brain.__new__(Brain)
    b._cache = OrderedDict()
    b._cache_lock = threading.Lock()
    b._cache_ttl = 45.0
    b._cache_max = 64
    b.system_prompt = "sys"
    b._provider_sig = lambda: "p"
    b._ask_impl = impl
    return b


def test_forget_drops_cached_answers():
    calls = []

    def impl(prompt, *a, **k):
        calls.append(prompt)
        return "knows the dog" if len(calls) == 1 else "dog forgotten"

    b = _brain(impl)
    assert b.ask("what is my dog's name") == "knows the dog"
    assert b.ask("what is my dog's name") == "knows the dog"      # cached
    MemoryFacade(types.SimpleNamespace(brain=b)).forget("dog")
    assert b.ask("what is my dog's name") == "dog forgotten"      # not served from the stale cache


def test_remember_fact_drops_cached_answers():
    calls = []
    b = _brain(lambda p, *a, **k: calls.append(p) or f"answer {len(calls)}")
    b.ask("what is my favorite colour")
    MemoryFacade(types.SimpleNamespace(brain=b)).remember_fact("colour", "my favorite colour is blue")
    assert b.ask("what is my favorite colour") == "answer 2"


def test_answer_computed_while_memory_changes_is_not_cached():
    calls = []

    def impl(prompt, *a, **k):
        calls.append(prompt)
        b.invalidate_cache()          # memory changes while this answer is being computed
        return f"answer {len(calls)}"

    b = _brain(impl)
    assert b.ask("q") == "answer 1"
    assert b.ask("q") == "answer 2"   # the first (possibly stale) answer was not cached


def test_cache_still_works_without_memory_changes():
    calls = []
    b = _brain(lambda p, *a, **k: calls.append(p) or "x")
    b.ask("same")
    b.ask("same")
    assert len(calls) == 1


# ------------------------------------------------------------- 2. summary
def test_meeting_summary_is_saved_as_utf8_in_the_workspace(tmp_path, monkeypatch):
    from core.controller import FlexieController as Controller
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    c = Controller.__new__(Controller)
    text = "Action items \u2192 follow up with Priya \u2022 ship v2 \U0001F680"   # arrow, bullet, rocket
    assert c._save_meeting_summary(text) is True
    saved = tmp_path / "workspace" / "flexie_meeting_summary.md"
    assert saved.read_text(encoding="utf-8") == text


def test_meeting_summary_save_failure_returns_false(tmp_path, monkeypatch):
    from core.controller import FlexieController as Controller
    blocker = tmp_path / "workspace"
    blocker.write_text("a file where the folder should be")
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    assert Controller.__new__(Controller)._save_meeting_summary("x") is False


# ----------------------------------------------------------- 3. status regex
@pytest.fixture
def status(monkeypatch):
    from core.handlers import tools
    monkeypatch.setattr(tools.SystemCtrl, "wifi_status", staticmethod(lambda: "WIFI-OK"))
    monkeypatch.setattr(tools.SystemCtrl, "cpu_ram", staticmethod(lambda: (11, 22)))
    monkeypatch.setattr(tools.SystemCtrl, "battery_status", staticmethod(lambda: "77%"))
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t))
    return lambda q: (tools.handle_status(orch, q), said[-1])[1]


@pytest.mark.parametrize("q", ["am i online", "are we connected", "check internet", "wifi status"])
def test_connection_questions_report_the_connection(status, q):
    assert status(q) == "WIFI-OK"


def test_battery_with_cpu_is_not_hijacked_by_the_battery_branch(status):
    assert status("battery and cpu usage") == "CPU is at 11 percent, RAM at 22 percent, battery at 77%."
    assert status("battery and ram") == "CPU is at 11 percent, RAM at 22 percent, battery at 77%."


def test_battery_alone_still_gets_the_battery_answer(status):
    assert status("battery").startswith("Battery is at 77%")


def test_no_control_characters_left_in_handler_sources():
    import inspect

    from core.handlers import tools
    assert "\x08" not in inspect.getsource(tools)


# ------------------------------------------------------------ 4. chrome open
def test_open_url_in_chrome_uses_argv_list_without_a_shell(monkeypatch):
    from utils import helpers
    launched = []
    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setattr(helpers, "find_chrome", lambda: "C:/chrome.exe")
    monkeypatch.setattr(helpers.subprocess, "Popen", lambda argv, **k: launched.append((argv, k)))
    monkeypatch.setattr(helpers.webbrowser, "open", lambda u: pytest.fail("must not fall back"))
    assert helpers.open_url_in_chrome("https://example.com/?q=a&b=c") is True
    argv, kwargs = launched[0]
    assert argv == ["C:/chrome.exe", "https://example.com/?q=a&b=c"]
    assert not kwargs.get("shell")


def test_open_url_falls_back_to_default_browser_when_chrome_is_missing(monkeypatch):
    from utils import helpers
    opened = []
    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setattr(helpers, "find_chrome", lambda: None)
    monkeypatch.setattr(helpers.subprocess, "Popen", lambda *a, **k: pytest.fail("no Popen without Chrome"))
    monkeypatch.setattr(helpers.webbrowser, "open", lambda u: opened.append(u) or True)
    assert helpers.open_url_in_chrome("https://example.com") is True
    assert opened == ["https://example.com"]


def test_open_url_falls_back_when_chrome_fails_to_launch(monkeypatch):
    from utils import helpers
    opened = []

    def boom(*a, **k):
        raise OSError("cannot start")

    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setattr(helpers, "find_chrome", lambda: "C:/chrome.exe")
    monkeypatch.setattr(helpers.subprocess, "Popen", boom)
    monkeypatch.setattr(helpers.webbrowser, "open", lambda u: opened.append(u) or True)
    assert helpers.open_url_in_chrome("https://example.com") is True
    assert opened == ["https://example.com"]


def test_search_and_dispatch_sources_no_longer_use_shell_true():
    import inspect

    from core.handlers import dispatcher, search
    for mod in (search, dispatcher):
        assert "shell=True" not in inspect.getsource(mod)


# ------------------------------------------------------- 5. hung worker
def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _orchestrator(handled, gates):
    from core.orchestrator import FlexieOrchestrator as Orchestrator
    o = Orchestrator.__new__(Orchestrator)
    o.cmd_queue = queue.Queue()
    o.logger = logging.getLogger("test.worker")
    o.is_processing = False
    o.stop_event = threading.Event()

    def handle(cmd):
        gate = gates.get(cmd)
        if gate is not None:
            gate.wait(10)
        handled.append(cmd)
        return True

    o.handle_command = handle
    return o


def test_watchdog_replacement_lets_queued_commands_run_and_retires_the_old_worker():
    handled, gates = [], {"hang": threading.Event()}
    o = _orchestrator(handled, gates)
    old = threading.Thread(target=o._action_worker, daemon=True)
    old.start()
    o.cmd_queue.put("hang")
    o.cmd_queue.put("next")
    assert _wait(lambda: getattr(o, "last_command_name", None) == "hang")

    # Without a replacement "next" is stuck behind the hung command.
    time.sleep(0.2)
    assert "next" not in handled

    o._replace_action_worker()                      # what the watchdog does after 90 s
    assert _wait(lambda: "next" in handled), "queued command never ran after the worker was replaced"
    assert "hang" not in handled                    # still stuck

    gates["hang"].set()                             # the hung command finally returns
    assert _wait(lambda: "hang" in handled)
    old.join(3)
    assert not old.is_alive(), "stale worker must retire after its stuck command returns"
    o._worker_gen += 100                            # retire the replacement too


def test_stale_worker_does_not_clear_is_processing_of_the_new_workers_command():
    handled, gates = [], {"hang": threading.Event(), "slow": threading.Event()}
    o = _orchestrator(handled, gates)
    old = threading.Thread(target=o._action_worker, daemon=True)
    old.start()
    o.cmd_queue.put("hang")
    assert _wait(lambda: getattr(o, "last_command_name", None) == "hang")

    o._replace_action_worker()
    o.cmd_queue.put("slow")                         # the new worker starts this one
    assert _wait(lambda: getattr(o, "last_command_name", None) == "slow")
    assert o.is_processing is True

    gates["hang"].set()                             # stale worker finishes while "slow" still runs
    assert _wait(lambda: "hang" in handled)
    old.join(3)
    assert o.is_processing is True, "stale worker clobbered the flag of the command now running"

    gates["slow"].set()
    assert _wait(lambda: "slow" in handled and o.is_processing is False)
    o._worker_gen += 100
