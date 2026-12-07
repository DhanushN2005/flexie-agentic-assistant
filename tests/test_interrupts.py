"""Stop / barge-in and the staged-email lifecycle (the 'it keeps telling about the old task' bug)."""
import logging
import queue
import threading
import types

import pytest

from core.interrupts import InterruptibleQueue, classify_interrupt


@pytest.mark.parametrize("text", ["stop telli9ng", "stop talking", "shut up", "be quiet", "that's enough",
                                  "stop everything", "please stop reading that", "enough"])
def test_explicit_stops(text):
    r = classify_interrupt(text)
    assert r is not None and r.explicit


def test_bare_stop_is_not_explicit():
    r = classify_interrupt("stop")
    assert r is not None and not r.explicit


@pytest.mark.parametrize("text", ["stop the music", "stop timer", "stop mobile mode", "cancel", "confirm",
                                  "send the mail", "stop the old task and open chrome", "open chrome", ""])
def test_not_interrupts(text):
    assert classify_interrupt(text) is None


class _Voice:
    def __init__(self):
        self.stopped = 0
        self.is_speaking = False

    def stop(self):
        self.stopped += 1


def _orch():
    """A real Orchestrator method set on a light stand-in (the full orchestrator needs the whole desktop)."""
    from core.orchestrator import FlexieOrchestrator as O
    o = types.SimpleNamespace()
    o.logger = logging.getLogger("t")
    o.stop_event = threading.Event()
    o.is_processing = False
    o._barge_in = 0
    o.mail_draft = None
    o.voice = _Voice()
    o._speech_queue = queue.Queue()
    o.controller = None
    o.sent = []
    o.send_to_ui = lambda *a, **k: o.sent.append(a)
    o.cmd_queue = InterruptibleQueue(o)
    for n in ("_is_busy", "_flush_speech", "_on_incoming", "interrupt", "_controller_pending", "_any_pending_question",
              "_announce_pending"):
        setattr(o, n, types.MethodType(getattr(O, n), o))
    return o


def test_stop_jumps_the_queue_drops_old_commands_and_flushes_speech():
    o = _orch()
    o.is_processing = True
    o.cmd_queue.put("tell me a long story")
    o._speech_queue.put("chapter one ...")
    o._speech_queue.put("chapter two ...")
    o.cmd_queue.put("stop telli9ng")
    assert o.stop_event.is_set()
    assert o.cmd_queue.empty()                      # the stop was handled at once, not queued behind the story
    assert o.voice.stopped == 1
    drained = []
    while not o._speech_queue.empty():
        drained.append(o._speech_queue.get())
    assert drained == ["Okay, stopped."]            # old speech gone, only the acknowledgement remains


def test_new_command_after_stop_is_queued_normally():
    o = _orch()
    o.is_processing = True
    o.cmd_queue.put("stop talking")
    o.cmd_queue.put("open notepad")
    assert o.cmd_queue.get_nowait() == "open notepad"


def test_bare_stop_when_idle_keeps_normal_routing():
    o = _orch()
    o.cmd_queue.put("stop")
    assert o.cmd_queue.get_nowait() == "stop" and not o.stop_event.is_set()


def test_stop_abandons_a_staged_email():
    o = _orch()
    o.mail_draft = {"to": "a@b.com"}
    o.cmd_queue.put("stop")
    assert o.mail_draft is None and o.cmd_queue.empty()


def test_blocked_caller_is_released_when_its_command_is_dropped():
    o = _orch()
    o.is_processing = True
    done, holder = threading.Event(), []
    o.cmd_queue.put(("slow thing", done, holder))
    o.cmd_queue.put("shut up")
    assert done.is_set() and holder and not holder[0].success


def test_hook_failure_never_loses_a_command():
    o = _orch()
    o._on_incoming = lambda item: 1 / 0
    o.cmd_queue.put("open chrome")
    assert o.cmd_queue.get_nowait() == "open chrome"


# ---- staged email ----------------------------------------------------------------------------------------------
class _Eng:
    def __init__(self):
        self.sent = []

    def send_email(self, to, subject, body):
        self.sent.append((to, subject, body))
        return "Email sent."

    def save_draft(self, to, subject, body):
        return "Saved."


def _mail_orch():
    o = types.SimpleNamespace(email=_Eng(), spoken=[], mail_draft=None)
    o.speak = lambda t, **k: o.spoken.append(t)
    o.send_to_ui = lambda *a, **k: None
    return o


def _stage(o):
    from core.handlers.mail import _stage_draft
    _stage_draft(o, "send", "bob@corp.com", "Hello", "Body")


def test_send_it_sends_cancel_discards():
    from core.handlers.mail import handle_pending_mail_reply as h
    o = _mail_orch()
    _stage(o)
    assert h(o, "cancel") == "cancelled" and o.mail_draft is None and o.email.sent == []
    _stage(o)
    assert h(o, "confirm send the mail") == "executed"
    assert o.email.sent == [("bob@corp.com", "Hello", "Body")]


def test_edit_then_send_uses_new_text():
    from core.handlers.mail import handle_pending_mail_reply as h
    o = _mail_orch()
    _stage(o)
    h(o, "change the subject to Budget review")
    h(o, "change it to see you at noon")
    h(o, "send it")
    assert o.email.sent == [("bob@corp.com", "Budget review", "see you at noon")]


def test_unrelated_command_is_not_consumed_and_expired_draft_is_dropped(monkeypatch):
    import core.handlers.mail as m
    o = _mail_orch()
    _stage(o)
    assert m.handle_pending_mail_reply(o, "open chrome") is None and o.mail_draft is not None
    o.mail_draft["since"] -= m.DRAFT_TTL_SECONDS + 1
    assert m.handle_pending_mail_reply(o, "send it") is None and o.mail_draft is None


def test_send_it_without_a_draft_says_so_and_sends_nothing():
    from core.handlers.mail import handle_mail_send_pending
    o = _mail_orch()
    assert handle_mail_send_pending(o, "send the mail") is True
    assert "no email waiting" in o.spoken[-1] and o.email.sent == []


def test_router_sends_send_it_to_mail_send_pending():
    from core.router import IntentRouter
    r = IntentRouter()
    for phrase in ("send it", "confirm send the mail", "send the mail"):
        assert r.route(phrase)[0] == "mail_send_pending", phrase
