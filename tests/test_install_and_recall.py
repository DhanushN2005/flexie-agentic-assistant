"""'install that' really installs (or honestly fails), and memory questions recall instead of researching."""
import threading

import pytest

from core.features import packages as pk


class FakeOrch:
    def __init__(self):
        self.said = []
        self.done = threading.Event()

    def speak(self, text, *a, **k):
        self.said.append(text)
        if text.startswith(("Installed", "The install failed")):
            self.done.set()

    def send_to_ui(self, *a, **k):
        pass


@pytest.fixture(autouse=True)
def _clean():
    pk._suggestion.clear()
    pk._running.clear()
    yield
    pk._suggestion.clear()


def _run(orch, cmd, monkeypatch, result=(True, "")):
    calls = []
    monkeypatch.setattr(pk, "pip_install", lambda names: (calls.append(list(names)), result)[1])
    pk.handle_install(orch, cmd)
    orch.done.wait(5)
    return calls


def test_install_that_uses_the_suggestion_and_reports_real_result(monkeypatch):
    pk.suggest(["google-auth-oauthlib"], then_intent=None)
    o = FakeOrch()
    calls = _run(o, "install that", monkeypatch)
    assert calls == [["google-auth-oauthlib"]]
    assert any(s.startswith("Installed google-auth-oauthlib") for s in o.said)


def test_failed_pip_is_never_reported_as_installed(monkeypatch):
    o = FakeOrch()
    _run(o, "install google-auth-oauthlib", monkeypatch, result=(False, "ERROR: no network"))
    assert not any(s.startswith("Installed") for s in o.said)
    assert any("failed" in s for s in o.said)


def test_unknown_package_is_refused_without_pip(monkeypatch):
    o = FakeOrch()
    calls = []
    monkeypatch.setattr(pk, "pip_install", lambda names: (calls.append(names), (True, ""))[1])
    pk.handle_install(o, "pip install some-random-malware-pkg")
    assert calls == [] and "won't install" in o.said[0]


def test_install_and_set_up_runs_the_follow_up(monkeypatch):
    ran = []
    monkeypatch.setattr(pk, "dispatch", lambda orch, intent, cmd: ran.append((intent, cmd)))
    pk.suggest(["google-auth-oauthlib"], then_intent="calendar_setup", then_cmd="set up google calendar")
    o = FakeOrch()
    o.done = threading.Event()
    _run(o, "install them and set it up", monkeypatch)
    for _ in range(50):
        if ran:
            break
        threading.Event().wait(0.05)
    assert ran == [("calendar_setup", "set up google calendar")]


def test_install_with_nothing_pending_asks_which():
    o = FakeOrch()
    pk.handle_install(o, "install that")
    assert "Which package" in o.said[0]


@pytest.mark.parametrize("cmd,intent", [
    ("install that", "install_package"),
    ("install and setup", "install_package"),
    ("install python package google-auth-oauthlib", "install_package"),
    ("memory search for everything I asked you to remember", "memory"),
    ("hi tell me what are the things i asked to remember tell me fully", "memory"),
])
def test_routes(cmd, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(cmd)[0] == intent


def test_recall_question_lists_facts_and_does_not_store_one():
    from core.handlers import memory_system as ms

    class Mem:
        stored = []

        def all_facts(self):
            return [("favourite colour", "teal", 0), ("preferred drink", "green tea", 0)]

    o = FakeOrch()
    o.memory_manager = None
    o.awareness = None
    o.memory = Mem()
    assert ms._RECALL_Q.search("hi tell me what are the things i asked to remember tell me fully")
    assert not ms._RECALL_Q.search("remember that my car is blue")
    out = ms._recall_all(o, full=True)
    assert "2 things" in out and "teal" in out and "green tea" in out
