"""Flexie answers "do you have X?" from its live command list and "how do you decide?" from the live switches."""
import pytest

from core.capability_answers import capability_answer, how_i_work


@pytest.mark.parametrize("q,needle", [
    ("do you have a calendar", "calendar"),
    ("do you support google calendar", "Google Calendar"),
    ("are you able to install packages", "install"),
    ("is there a way to schedule tasks", "schedule"),
    ("can you also handle website monitoring", "web page"),
    ("can you also do screenshots", "capture the screen"),
    ("do you have a calculator", "arithmetic"),
    ("do you know how to translate", "translate"),
])
def test_known_capabilities_say_yes(q, needle):
    a = capability_answer(q)
    assert a.startswith("Yes") and needle in a, a


@pytest.mark.parametrize("q", ["do you have time travel", "are you able to fly a drone"])
def test_unknown_capabilities_are_not_invented(q):
    assert capability_answer(q).startswith("I don't have")


def test_not_a_capability_question():
    assert capability_answer("open notepad") is None


def test_how_i_work_reflects_the_laya_switch(monkeypatch):
    monkeypatch.setenv("FLEXIE_LAYA", "off")
    assert "switched off" in how_i_work()
    monkeypatch.setenv("FLEXIE_LAYA", "shadow")
    assert "shadow" in how_i_work()
    monkeypatch.setenv("FLEXIE_LAYA", "on")
    assert "votes with the router" in how_i_work()


@pytest.mark.parametrize("q,intent", [
    ("do you have a calendar", "awareness"),
    ("how do you decide what to do", "awareness"),
    ("is laya on", "awareness"),
    ("do you have any memories of me", "memory"),
    ("open notepad", "app_op"),
])
def test_routes(q, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(q)[0] == intent


def test_static_self_knowledge_is_current():
    from engines import self_awareness as sa
    text = sa._CAPABILITY_SPEECH + " ".join(d for _n, d in sa.CAPABILITY_GROUPS) + " ".join(sa.LIMITATIONS)
    for word in ("calendar", "routines", "monitors", "deep research", "install"):
        assert word in text, word
    assert "authorization phrase" not in text and "desktop-only" not in text
