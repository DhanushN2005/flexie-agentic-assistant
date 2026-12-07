"""Every mode has a defined character, reaches the model with it, keeps its brevity, and greets in its own style."""
import types

import pytest

from core import modes
from core.handlers import dispatcher
from core.handlers.system import handle_mode
from core.router import IntentRouter
from utils.config import Config

ALL = list(Config.MODES) + ["meeting"]


def _orch(mode):
    said, ui = [], []
    brain_calls = []

    class Brain:
        def ask_stream(self, text, **kw):
            brain_calls.append(kw)
            yield "Sure thing."

    o = types.SimpleNamespace(
        current_mode=mode, speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: ui.append(a),
        ctx=types.SimpleNamespace(update=lambda **k: None), brain=Brain(), router=None, preferences=None, _parse_tool_call=lambda r: None)
    o.said, o.ui, o.brain_calls = said, ui, brain_calls
    return o


def test_every_selectable_mode_has_a_profile():
    for m in Config.MODES:
        p = modes.profile(m)
        assert p.name == m and p.character.strip() and p.summary


@pytest.mark.parametrize("mode", ALL)
def test_prompt_is_the_config_prompt_plus_character_plus_slang_reading(mode):
    p = modes.prompt_for(mode)
    assert modes.profile(mode).character in p and "READING THE USER" in p
    base = {"meeting": Config.SYSTEM_PROMPT_FOCUS}.get(mode) or getattr(Config, f"SYSTEM_PROMPT_{'STANDARD' if mode == 'professional' else mode.upper()}")
    assert p.startswith(base)


def test_unknown_mode_falls_back_to_professional():
    assert modes.profile("nonsense").name == "professional" and modes.profile(None).name == "professional"
    assert modes.prompt_for("nonsense") == modes.prompt_for("professional")


@pytest.mark.parametrize("mode", ALL)
def test_conversation_sends_the_mode_prompt_and_token_cap_to_the_model(mode):
    o = _orch(mode)
    assert dispatcher.handle_conversational(o, "what is a closure in javascript") is True
    kw = o.brain_calls[0]
    assert modes.profile(mode).character in kw["system_override"]
    assert kw["max_tokens"] == modes.max_tokens_for(mode)


def test_token_caps_match_the_brevity_of_each_mode():
    assert modes.max_tokens_for("minimal") == 64 == modes.max_tokens_for("focus")
    assert modes.max_tokens_for("professional") is None
    assert modes.max_tokens_for("meeting") == 64


@pytest.mark.parametrize("mode", ["focus", "minimal", "hacker", "meeting"])
@pytest.mark.parametrize("text", ["hi", "hello", "how are you", "thanks", "good night", "are you there"])
def test_quiet_modes_greet_in_a_few_words(mode, text):
    o = _orch(mode)
    assert dispatcher.handle_social(o, text) is True
    assert len(o.said[0].split()) <= 4


def test_professional_keeps_the_original_friendly_greetings():
    o = _orch("professional")
    dispatcher.handle_social(o, "hi")
    assert o.said[0] == dispatcher.SOCIAL_RESPONSES["hi"]


def test_developer_greets_in_character():
    o = _orch("developer")
    dispatcher.handle_social(o, "hello")
    assert o.said[0] == "Hey. What are we shipping?"


@pytest.mark.parametrize("text,expected", [
    ("hacker mode", "hacker"), ("mode hacker", "hacker"), ("dev mode", "developer"), ("dev mode?", "developer"),
    ("switch to developer mode", "developer"), ("go to focus mode", "focus"), ("turn on focus mode", "focus"),
    ("normal mode", "professional"), ("quiet mode", "focus"), ("set minimal mode", "minimal"),
])
def test_mode_phrases_route_and_switch(text, expected, monkeypatch):
    monkeypatch.setattr(Config, "set_mode", lambda m: None, raising=False)
    got, conf = IntentRouter().route(text)[:2]
    assert got == "mode" and conf >= 0.8
    o = _orch("professional")
    assert handle_mode(o, text, False) is True
    assert o.current_mode == expected


def test_asking_for_the_modes_lists_them():
    assert IntentRouter().route("list modes")[0] == "mode"
    o = _orch("professional")
    handle_mode(o, "list modes", False)
    spoken = o.said[0]
    for m in Config.MODES:
        assert m in spoken


def test_plain_focus_timer_requests_are_not_stolen():
    assert IntentRouter().route("start a pomodoro")[0] == "pomodoro"
