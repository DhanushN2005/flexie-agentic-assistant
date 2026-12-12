"""Synonym second chance (core/router_synonyms.py), the exit guard, and "quit <app>" closing the app."""
import logging

import pytest

from core.router import IntentRouter
from core.router_synonyms import rewrite

logging.disable(logging.CRITICAL)
ROUTER = IntentRouter()


@pytest.mark.parametrize("text, plain", [
    ("bring up the calculator", "open calculator"),
    ("pull up the task manager for me", "open task manager"),
    ("get vscode running", "open vscode"),
    ("shut word", "close word"),
    ("exit out of notepad", "close notepad"),
    ("crank up the volume", "volume up"),
    ("turn it down", "volume down"),
    ("it's way too loud", "volume down"),
    ("silence the pc", "mute"),
    ("skip this song", "next song"),
])
def test_phrasal_verbs_become_plain_commands(text, plain):
    assert rewrite(text) == plain


@pytest.mark.parametrize("text", [
    "shut down the pc", "get rid of the pc", "kill the computer",          # never a device
    "don't bring up chrome", "never open spotify",                         # negations stay with the guards
    "how do i pull up task manager", "what does crank it up mean",         # questions stay with the agent
    "", "hello there",
])
def test_rewrite_leaves_devices_negations_and_questions_alone(text):
    assert rewrite(text) is None


def test_second_chance_only_for_unrecognised_commands(monkeypatch):
    assert ROUTER.route("bring up the calculator")[0] == "app_op"
    assert ROUTER.route("open calculator") == ("app_op", 1.0)               # exact commands are not rewritten
    monkeypatch.setenv("FLEXIE_ROUTER_SYNONYMS", "off")
    assert ROUTER.route("bring up the calculator")[0] != "app_op"


@pytest.mark.parametrize("text, intent", [
    ("exit", "exit"), ("quit", "exit"), ("goodbye", "exit"), ("exit flexie", "exit"), ("quit yourself", "exit"),
    ("exit notepad", "app_op"), ("exit chrome", "app_op"), ("exit the browser", "app_op"),
    ("exit out of notepad", "app_op"),
])
def test_exit_only_quits_flexie_without_another_target(text, intent):
    assert ROUTER.route(text)[0] == intent


def test_quit_app_closes_instead_of_opening(monkeypatch):
    from core.handlers import system
    closed, opened = [], []
    monkeypatch.setattr(system, "_close_target", lambda orch, target, silent: closed.append(target))
    monkeypatch.setattr(system.SystemCtrl, "is_close_all", staticmethod(lambda t: False), raising=False)

    class Orch:
        def speak(self, *a, **k):
            pass
    monkeypatch.setattr(system, "_open_app", lambda *a, **k: opened.append(a), raising=False)
    system.handle_app_op(Orch(), "quit spotify", True)
    assert closed and "spotify" in closed[0] and not opened
