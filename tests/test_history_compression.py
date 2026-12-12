"""Conversation compression (core/sessions/compression.py) and the time-context line in prompts."""
import datetime as dt

import pytest

from core.sessions import compression as comp
from core.sessions import time_context


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("FLEXIE_HISTORY_SUMMARY", raising=False)
    comp.clear_cache()
    comp.set_default_llm(None)
    yield
    comp.set_default_llm(None)


def _long_history():
    h = [
        {"role": "user", "content": "Hi there! My name is Priya."},
        {"role": "assistant", "content": "Nice to meet you, Priya. How can I help?"},
        {"role": "user", "content": "um can you help me plan a trip to Goa next month"},
        {"role": "assistant", "content": "Sure. There is a Friday flight and a Saturday train. "
                                         "We'll go with the Friday flight since it is cheaper."},
        {"role": "user", "content": "thanks"},
    ]
    for i in range(12):
        h.append({"role": "user", "content": f"tell me about beach number {i} " + "and its details " * 15})
        h.append({"role": "assistant", "content": f"Beach {i} is lovely. " + "Lots of sand and sun. " * 20})
    return h


def test_under_budget_is_untouched():
    msgs = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
    assert comp.compress_history(msgs, 1000) == ("", msgs)


def test_long_history_keeps_name_and_decision_within_budget():
    h = _long_history()
    budget = 2000
    summary, kept = comp.compress_history(h, budget)
    assert summary.startswith("Earlier in this conversation: ")
    assert "Priya" in summary and "Friday flight" in summary and "Goa" in summary
    assert "thanks" not in summary.lower()
    assert len(summary) + sum(len(m["content"]) for m in kept) <= budget
    assert kept and kept[-1] == h[-1]                      # newest turns are kept verbatim


def test_summary_is_cached(monkeypatch):
    calls = []
    real = comp.rule_summary
    monkeypatch.setattr(comp, "rule_summary", lambda *a, **k: calls.append(1) or real(*a, **k))
    h = _long_history()
    first = comp.compress_history(h, 2000)
    second = comp.compress_history(h, 2000)
    assert first == second and len(calls) == 1


def test_llm_mode_uses_llm_and_falls_back(monkeypatch):
    monkeypatch.setenv("FLEXIE_HISTORY_SUMMARY", "llm")
    s, _ = comp.compress_history(_long_history(), 2000, llm=lambda p: "Priya is planning a Goa trip; Friday flight.")
    assert s == "Earlier in this conversation: Priya is planning a Goa trip; Friday flight."
    comp.clear_cache()
    s, _ = comp.compress_history(_long_history(), 2000, llm=lambda p: 1 / 0)
    assert "Priya" in s                                     # rule-based fallback


def test_never_raises_and_falls_back_to_truncation(monkeypatch):
    monkeypatch.setattr(comp, "summarize", lambda *a, **k: 1 / 0)
    h = _long_history()
    summary, kept = comp.compress_history(h, 2000)
    assert summary == "" and kept == comp.truncate(h, 2000)
    assert comp.compress_history(None, 100) == ("", [])


def test_brain_build_messages_puts_summary_in_system_prompt(monkeypatch):
    from core.brain import Brain
    from utils.config import Config
    monkeypatch.setattr(Config, "CONVERSATION_HISTORY_TURNS", 100, raising=False)
    monkeypatch.setattr(Config, "CONVERSATION_HISTORY_CHARS", 2000, raising=False)
    msgs = Brain._build_messages("sys", "what was my name?", _long_history())
    assert msgs[0]["role"] == "system" and "Priya" in msgs[0]["content"] and msgs[0]["content"].startswith("sys")
    assert msgs[-1] == {"role": "user", "content": "what was my name?"}
    assert sum(len(m["content"]) for m in msgs[1:-1]) <= 2000
    no_sys = Brain._build_messages("", "q", _long_history())
    assert no_sys[0]["role"] == "user" and no_sys[0]["content"].startswith("Earlier in this conversation")
    assert "Priya" in Brain._history_as_text(_long_history())


def test_agent_history_text_keeps_early_facts():
    from core.agent import loop

    class FakeOrch:
        def get_conversation_history(self, current_query=None, limit=None):
            return _long_history()
    text = loop._history_text(FakeOrch(), "q")
    assert len(text) <= 2600 and "Priya" in text


def test_time_context_line_has_weekday_date_time_and_zone():
    now = dt.datetime(2026, 12, 8, 14, 5, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30), "IST"))
    line = time_context.time_context_line(now)
    assert line == "Current local date and time: Tuesday 2026-12-08 14:05 IST (UTC+05:30)."
    assert "UTC" in time_context.now_text()                   # local zone always present
    from core.agent import loop
    assert "UTC" in loop._now_text()
