"""Flexie's own voice on/off: muted replies are not spoken, they stream into the popup as text."""
import queue

from core.router import IntentRouter


def test_mute_phrases_route_to_flexies_voice_and_bare_mute_stays_pc_volume():
    r = IntentRouter()
    for t in ("mute yourself", "hey flexie, mute yourself", "voice off", "turn off your voice", "text only mode",
              "dont talk out loud", "do not speak aloud",
              "silent mode", "just show me the answers"):
        assert r.route(t)[0] == "voice_mute", t
    for t in ("unmute yourself", "voice on", "turn your voice back on", "speak again", "talk out loud"):
        assert r.route(t)[0] == "voice_unmute", t
    for t in ("mute", "unmute", "set volume to 30"):
        assert r.route(t)[0] == "media", t


class _Voice:
    muted = False

    def stop(self):
        pass


def _orch():
    from core.orchestrator import FlexieOrchestrator
    o = object.__new__(FlexieOrchestrator)
    import logging
    o.logger = logging.getLogger("t")
    o.voice = _Voice()
    o.voice_muted = False
    o._speech_queue = queue.Queue()
    o.ui = []
    o.send_to_ui = lambda tag, val: o.ui.append((tag, val))
    o.spoken = []
    o.speak = lambda text, **k: o.spoken.append(text)
    return o


def test_set_voice_muted_flushes_speech_tells_the_ui_and_flips_back():
    from core.orchestrator import FlexieOrchestrator
    o = _orch()
    o._speech_queue.put("old reply")
    FlexieOrchestrator.set_voice_muted(o, True)
    assert o.voice_muted and o.voice.muted and o._speech_queue.empty()
    assert ("VOICE_MUTED", "1") in o.ui and "screen" in o.spoken[-1]
    FlexieOrchestrator.set_voice_muted(o, False)
    assert not o.voice_muted and not o.voice.muted and ("VOICE_MUTED", "0") in o.ui


def test_muted_speak_shows_the_reply_but_queues_no_audio():
    from core.orchestrator import FlexieOrchestrator
    o = _orch()
    del o.speak
    o.voice_muted = True
    o.stop_event = type("E", (), {"is_set": lambda self: False})()
    o.tts_guard = type("G", (), {"should_speak": lambda self, t: True})()
    o.ctx = type("C", (), {})()
    o._announce_pending = lambda: None
    o._record_text = lambda t: None
    FlexieOrchestrator.speak(o, "The answer is 42.")
    assert ("SAY", "The answer is 42.") in o.ui and o._speech_queue.empty()


def test_voice_interface_says_nothing_while_muted():
    from interface.voice import VoiceInterface
    v = object.__new__(VoiceInterface)
    v.muted = True
    v.speech_queue = queue.Queue()
    v.speak("hello there")
    assert v.speech_queue.empty()


def test_streamed_markdown_closes_open_marks():
    import pytest
    pytest.importorskip("PyQt6")
    from interface.ui import _close_open_marks
    assert _close_open_marks("a **pain") == "a **pain**"
    assert _close_open_marks("run `pip") == "run `pip`"
    assert _close_open_marks("```py\nx = 1").endswith("\n```")
    assert _close_open_marks("done **bold** text") == "done **bold** text"


def test_timed_mute_phrases_and_durations():
    import datetime as dt

    from core.voice_mute import MAX_MUTE_SECONDS, mute_seconds
    r = IntentRouter()
    now = dt.datetime(2026, 12, 11, 16, 0)
    cases = {"mute for 5 min 30 sec": 330, "mute yourself for 10 minutes": 600, "voice off for an hour": 3600,
             "mute for half an hour": 1800, "silent mode for 90 seconds": 90, "mute until 6 pm": 7200,
             "mute until 6": 7200, "mute yourself until 9:30 am": 63000}
    for text, secs in cases.items():
        assert r.route(text)[0] == "voice_mute", text
        assert mute_seconds(text, now) == secs, text
    assert mute_seconds("mute yourself", now) is None                 # until I unmute
    assert mute_seconds("mute for 3 days", now) == MAX_MUTE_SECONDS


def test_timed_mute_comes_back_on_by_itself_and_unmute_cancels_the_timer():
    import time as _t

    from core.orchestrator import FlexieOrchestrator
    o = _orch()
    FlexieOrchestrator.set_voice_muted(o, True, seconds=1)
    assert o.voice_muted and o.ui[-1][0] == "VOICE_MUTED" and o.ui[-1][1].startswith("1:")
    assert "for 1 second" in o.spoken[-1]
    _t.sleep(1.5)
    assert not o.voice_muted and o.ui[-1] == ("VOICE_MUTED", "0") and o.spoken[-1] == "Voice is back on."

    FlexieOrchestrator.set_voice_muted(o, True, seconds=1)
    FlexieOrchestrator.set_voice_muted(o, False)                      # unmuted by hand first
    FlexieOrchestrator.set_voice_muted(o, True)                       # then muted "until I unmute"
    _t.sleep(1.5)
    assert o.voice_muted, "the old timer must not unmute a later, untimed mute"
    FlexieOrchestrator.set_voice_muted(o, False, announce=False)


def test_go_to_sleep_sleeps_instead_of_exiting_and_pc_sleep_is_unchanged():
    r = IntentRouter()
    for t in ("go to sleep", "flexie go to sleep", "hey flexie, go to sleep", "take a nap", "stop listening"):
        assert r.route(t)[0] == "flexie_sleep", t
    assert r.route("sleep")[0] == "power" and r.route("sleep the computer")[0] == "power"
    assert r.route("bye")[0] == "exit"


def test_what_did_i_ask_you_to_remember_is_a_memory_question():
    from core.self_model import classify
    for t in ("what did i ask you to remember", "what did i tell you to remember", "what have i asked you to remember"):
        assert classify(t) == "memory", t
    assert classify("what did i just ask") == "context"


def test_an_open_ended_mute_is_remembered_and_a_timed_one_is_not(monkeypatch):
    import os

    from core.orchestrator import FlexieOrchestrator
    from utils.config import Config
    written = []
    monkeypatch.setattr(Config, "set_many_keys", classmethod(lambda cls, m: written.append(dict(m)) or os.environ.update(m) or True))
    monkeypatch.setenv("FLEXIE_VOICE_MUTED", "")
    o = _orch()
    FlexieOrchestrator.set_voice_muted(o, True)                      # "mute yourself": survives a restart
    assert written[-1] == {"FLEXIE_VOICE_MUTED": "1"}
    FlexieOrchestrator.set_voice_muted(o, True, seconds=60)          # timed: ends by itself, so not saved
    assert written[-1] == {"FLEXIE_VOICE_MUTED": ""}
    FlexieOrchestrator.set_voice_muted(o, False, announce=False)
    assert len(written) == 2                                         # already "" -> nothing to write


def test_mute_for_zero_seconds_does_not_mute_forever():
    from core.voice_mute import mute_seconds
    assert mute_seconds("mute for 0 seconds") == 0.0 and mute_seconds("mute yourself") is None
