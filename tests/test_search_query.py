"""The search box gets a real query, never the spoken sentence; follow-up questions do not start a new search."""
from types import SimpleNamespace

import pytest

from core.router import IntentRouter
from core.search_query import build, clean


class Brain:
    def __init__(self, answer="", boom=False):
        self.answer, self.boom, self.calls = answer, boom, []

    def ask(self, prompt, **kw):
        self.calls.append(prompt)
        if self.boom:
            raise RuntimeError("model down")
        return self.answer


def orch(brain=None, topic=None):
    return SimpleNamespace(brain=brain or Brain(), ctx=SimpleNamespace(current_topic=topic, last_search=None, last_query=None),
                           get_conversation_history=lambda **k: [{"role": "user", "content": "smart phone under 25 k"}],
                           _format_conversation_history=lambda h: "User: smart phone under 25 k")


@pytest.mark.parametrize("raw,expected", [
    ("search for lofi beats", "lofi beats"),
    ("google python decorators in chrome", "python decorators"),
    ("search for the smart phone under 25 k", "smartphone under 25k"),
    ("okay please search for best budget laptops and tell me the results", "best budget laptops"),
    ("show me teh prise comparisionnin chrome", "price comparison"),
    ("samsung company brand prize in amazon ., flipcart etc", "samsung company brand price in amazon, flipkart"),
    ("do web search and tell me teh results use any browser", ""),
])
def test_clean_removes_command_words_and_typos(raw, expected):
    assert clean(raw) == expected


def test_plain_topic_needs_no_model_call():
    b = Brain("should not be used")
    assert build(orch(b), "search for lofi beats") == "lofi beats"
    assert b.calls == []


def test_context_leaning_request_is_rewritten_by_the_model_using_the_conversation():
    b = Brain('"samsung smartphones under 25000 price amazon flipkart"')
    q = build(orch(b, topic="smartphone under 25k"), "samsung phones in amazon too, flipkart etc")
    assert q == "samsung smartphones under 25000 price amazon flipkart"
    assert "smartphone under 25k" in b.calls[0] and "Recent conversation" in b.calls[0]


@pytest.mark.parametrize("bad", ["", "Sorry, I can't search", "{\"tool\": \"search\"}", "word " * 30])
def test_bad_model_answer_falls_back_to_the_cleaned_text(bad):
    assert build(orch(Brain(bad)), "i asked about the samsung phone tosearch in chrome") == "i asked about the samsung phone to search"


def test_model_failure_never_blocks_the_search():
    assert build(orch(Brain(boom=True)), "search for it too in amazon") == "it too in amazon"


def test_empty_request_uses_context_through_the_model():
    b = Brain("smartphones under 25000")
    assert build(orch(b), "do web search and tell me the results use any browser") == "smartphones under 25000"


@pytest.mark.parametrize("phrase", [
    "what did u get from the search?", "what did you find", "tell me abt what we talking so far",
    "i asked about the samsung phone tosearch in chrome but what u have done", "in which chrome?",
])
def test_followups_are_conversation_not_a_new_search(phrase):
    assert IntentRouter().route(phrase)[0] == "conversational"


def test_real_requests_still_route_normally():
    r = IntentRouter()
    assert r.route("i asked you to open chrome")[0] == "app_op"
    assert r.route("search for the smart phone under 25 k")[0] == "research"
