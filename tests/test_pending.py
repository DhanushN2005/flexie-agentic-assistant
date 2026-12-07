"""One view over every question Flexie is waiting on, and stop clears all of them."""
import queue
import threading
import time
import types

from core import pending
from core.agent.tools import build_tools
from core.interrupts import InterruptibleQueue


def _orch(**over):
    o = types.SimpleNamespace(controller=None, mail_draft=None, agent_pending=None, _coding_agent_pending=None,
                              ui=[], send_to_ui=None)
    o.send_to_ui = lambda *a, **k: o.ui.append(a)
    o.__dict__.update(over)
    return o


def _ctl(cmd="delete file x", ago=0.0):
    c = types.SimpleNamespace(pending_confirmation=cmd, pending_since=time.monotonic() - ago, PENDING_TTL_SECONDS=60.0,
                              cleared=[])
    c._clear_pending = lambda reject=False: (c.cleared.append(reject), setattr(c, "pending_confirmation", None))
    return c


def test_nothing_open_by_default():
    o = _orch()
    assert pending.active(o) == [] and pending.current(o) is None and not pending.any_open(o)


def test_each_kind_is_reported_with_its_question():
    now = time.monotonic()
    o = _orch(controller=_ctl(),
              mail_draft={"to": "a@b.com", "subject": "Hi", "since": now},
              agent_pending={"transcript": ["USER: x", "ASSISTANT_ASKED: Who should I send it to?"], "since": now},
              _coding_agent_pending={"kind": "pick_agent", "since": now, "question": "Which agent should build it?"})
    kinds = [p.kind for p in pending.active(o)]
    assert kinds == ["confirm", "mail_draft", "agent_question", "coding_agent"]       # the controller's offering order
    by = {p.kind: p for p in pending.active(o)}
    assert "delete file x" in by["confirm"].asked and "a@b.com" in by["mail_draft"].asked
    assert by["agent_question"].asked == "Who should I send it to?" and by["coding_agent"].asked == "Which agent should build it?"
    assert pending.current(o).kind == "confirm"


def test_expired_questions_are_not_reported():
    o = _orch(controller=_ctl(ago=999), mail_draft={"to": "a@b.com", "since": 0.0},
              agent_pending={"transcript": [], "since": 0.0}, _coding_agent_pending={"kind": "x", "since": 0.0})
    assert pending.active(o) == []


def test_a_broken_source_does_not_hide_the_others(monkeypatch):
    now = time.monotonic()
    o = _orch(mail_draft={"to": "a@b.com", "since": now})
    monkeypatch.setitem(pending._SOURCES, "confirm", lambda orch: 1 / 0)
    assert [p.kind for p in pending.active(o)] == ["mail_draft"]


def test_clear_all_closes_everything_and_rejects_the_confirmation():
    now = time.monotonic()
    o = _orch(controller=_ctl(), mail_draft={"to": "a@b.com", "since": now},
              agent_pending={"transcript": [], "since": now}, _coding_agent_pending={"kind": "x", "since": now})
    kinds = pending.clear_all(o)
    assert set(kinds) == {"confirm", "mail_draft", "agent_question", "coding_agent"}
    assert o.controller.cleared == [True] and not pending.any_open(o)


def test_announce_sends_one_event_per_state():
    o = _orch(mail_draft={"to": "a@b.com", "subject": "Hi", "since": time.monotonic()})
    pending.announce(o)
    assert o.ui[-1][0] == "PENDING" and o.ui[-1][1]["kind"] == "mail_draft"
    pending.clear_all(o)
    pending.announce(o)
    assert o.ui[-1] == ("PENDING", {})


def test_waiting_for_tool():
    o = _orch(mail_draft={"to": "a@b.com", "subject": "Hi", "since": time.monotonic()})
    t = build_tools()["waiting_for"]
    assert "mail_draft" in t.fn(o, {}).text
    assert "not waiting" in t.fn(_orch(), {}).text


def test_stop_now_also_clears_the_coding_agent_question():
    """interrupt() used to clear the mail draft and agent question but never the coding-agent one."""
    from core.orchestrator import FlexieOrchestrator as O
    o = types.SimpleNamespace()
    o.logger = __import__("logging").getLogger("t")
    o.stop_event = threading.Event()
    o.is_processing = False
    o._barge_in = 0
    o.mail_draft = None
    o.agent_pending = None
    o._coding_agent_pending = {"kind": "pick_agent", "since": time.monotonic()}
    o.voice = types.SimpleNamespace(stop=lambda: None, is_speaking=False)
    o._speech_queue = queue.Queue()
    o.controller = None
    o.ui = []
    o.send_to_ui = lambda *a, **k: o.ui.append(a)
    o.cmd_queue = InterruptibleQueue(o)
    for n in ("_is_busy", "_flush_speech", "_on_incoming", "interrupt", "_controller_pending", "_any_pending_question",
              "_announce_pending"):
        setattr(o, n, types.MethodType(getattr(O, n), o))
    assert o._is_busy()                                   # an open coding-agent question counts as busy
    o._announce_pending()                                 # what speak() does when the question is asked
    assert o.ui[-1][0] == "PENDING" and o.ui[-1][1]["kind"] == "coding_agent"
    o.cmd_queue.put("stop")
    assert o._coding_agent_pending is None and not pending.any_open(o)
    assert ("PENDING", {}) in o.ui
