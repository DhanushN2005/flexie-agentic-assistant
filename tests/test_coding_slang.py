"""Slangy coding requests must reach the coding paths; they used to be read as greetings, undo, or 'open an app'."""
import pytest

from core.router import IntentRouter

R = IntentRouter()


@pytest.mark.parametrize("text,intent", [
    ("yo flexie code me a snake game in python", "dev_build"),
    ("bro make me a todo app", "dev_build"),
    ("hey can you like, whip up a quick calculator app", "dev_build"),
    ("make a flask api with crud for users", "dev_build"),
    ("gimme a function to reverse a string", "code_gen"),
    ("write a function to sort a list", "code_gen"),
    ("show me a regex for emails", "code_gen"),
    ("write me a python script to rename files", "code_gen"),
])
def test_slangy_coding_requests_route_to_coding(text, intent):
    got, conf = R.route(text)[:2]
    assert got == intent and conf >= 0.9


@pytest.mark.parametrize("text", ["run the tests", "run pytest", "add dark mode toggle to my website"])
def test_ambiguous_dev_actions_are_left_to_the_agent_not_an_app_or_job(text):
    got, conf = R.route(text)[:2]
    assert got == "conversational" and conf < 0.9


@pytest.mark.parametrize("text,intent", [
    ("tell me a joke", "jokes"), ("hey flexie how are you", "social"), ("open chrome", "app_op"), ("undo that", "undo"),
    ("what is a closure in javascript", "search"), ("give me a quote", "quotes"),
])
def test_the_new_coding_rules_do_not_steal_other_requests(text, intent):
    assert R.route(text)[0] == intent
