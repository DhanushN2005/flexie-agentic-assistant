"""Conversation awareness: topic after every kind of command, and short follow-ups made complete."""
from types import SimpleNamespace

import pytest

from core.conversation_state import ConversationState


class Ctx:
    def __init__(self):
        self.current_topic = None

    def update(self, **kw):
        self.current_topic = kw.get("current_topic", self.current_topic)


def state():
    return ConversationState(Ctx())


def test_topic_is_kept_after_a_search_and_survives_a_control_command():
    s = state()
    s.record("search for the smart phone under 25 k", "research", True, "here are phones")
    assert s.ctx.current_topic == "smartphone under 25k"
    s.record("stop song", "youtube", True, "paused")
    assert s.ctx.current_topic == "smartphone under 25k"          # a control does not replace the topic


@pytest.mark.parametrize("intent,cmd,topic", [("weather", "weather in delhi", "weather in delhi"), ("play_youtube", "play tamil song on youtube", "tamil song on youtube"),
                                              ("mail_summarize", "summarize my last mail", "my last mail")])
def test_every_kind_of_command_sets_a_topic(intent, cmd, topic):
    s = state()
    s.record(cmd, intent, True, "ok")
    assert s.ctx.current_topic and s.turns[-1]["subject"]


@pytest.mark.parametrize("follow,expected", [
    ("in amazon too", "search for smartphone under 25k amazon"),
    ("flipkart too", "search for smartphone under 25k flipkart"),
    ("also croma", "search for smartphone under 25k croma"),
    ("what about samsung", "search for samsung"),
])
def test_follow_up_after_a_search_becomes_a_complete_command(follow, expected):
    s = state()
    s.record("search for the smart phone under 25 k", "research", True, "x")
    assert s.resolve(follow) == expected and s.last_rewrite


def test_what_about_after_weather_asks_for_weather():
    s = state()
    s.record("what is the weather in delhi", "weather", True, "32 degrees")
    assert s.resolve("what about mumbai") == "weather in mumbai"


def test_again_repeats_only_safe_commands():
    s = state()
    s.record("tell me a joke", "jokes", True, "joke")
    assert s.resolve("another one") == "tell me a joke"
    s.record("send mail to bob", "comm", True, "sent")
    assert s.resolve("again") == "again"                          # never repeats a send / delete / pay
    s.record("what is the weather in delhi", "weather", True, "x")
    assert s.resolve("do that again") == "what is the weather in delhi"


def test_another_after_a_played_song_is_next_song():
    s = state()
    s.record("play song from jailer 2", "play_youtube", True, "playing")
    assert s.resolve("another one") == "next song"


def test_nothing_changes_without_a_recent_turn_or_for_normal_sentences():
    s = state()
    assert s.resolve("in amazon too") == "in amazon too"          # no history
    s.record("search for lofi beats", "search", True, "x")
    assert s.resolve("open notepad and write a long note about my trip to goa") == "open notepad and write a long note about my trip to goa"
    s.turns[-1]["t"] -= 3600
    assert s.resolve("flipkart too") == "flipkart too"            # too old


def test_failed_search_is_not_extended():
    s = state()
    s.record("search for x", "search", False, "failed")
    assert s.resolve("amazon too") == "amazon too"


def test_prompt_text_lists_recent_actions_and_topic():
    s = state()
    s.record("search for the smart phone under 25 k", "research", True, "x")
    s.record("stop song", "youtube", False, "failed")
    t = s.prompt_text()
    assert "Current topic: smartphone under 25k" in t and "FAILED" in t and "stop song" in t


def test_agent_context_includes_recent_actions():
    from core.agent.loop import _context_text
    s = state()
    s.record("search for lofi beats", "search", True, "x")
    orch = SimpleNamespace(convo=s, ctx=SimpleNamespace(last_spoken="", current_topic=None, last_query=None, last_response=None))
    assert "Recent actions" in _context_text(orch)
