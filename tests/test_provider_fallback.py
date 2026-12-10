"""Rate limiter, provider cooldowns and the brain's fallback chain (core/security/rate_limiter.py, core/brain.py)."""
from __future__ import annotations

from collections import OrderedDict
from types import SimpleNamespace

import pytest

import core.brain as brain_mod
from core.brain import Brain
from core.security.rate_limiter import (Cooldowns, FallbackState, RateLimiter, TokenBucket, classify_error,
                                        retry_after)
from core.telemetry.usage import UsageTracker, set_tracker
from utils.config import Config


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ------------------------------------------------------------------ unit
def test_token_bucket_limits_bursts_and_refills():
    c = Clock()
    b = TokenBucket(rate=1.0, capacity=2, clock=c)
    assert b.consume()[0] and b.consume()[0]
    ok, wait = b.consume()
    assert not ok and wait == pytest.approx(1.0)
    c.t += 1.0
    assert b.consume()[0]


def test_rate_limiter_is_per_provider():
    c = Clock()
    rl = RateLimiter({"groq": 2}, clock=c)
    assert rl.check("groq")[0] and rl.check("groq")[0] and not rl.check("groq")[0]
    assert rl.check("openai")[0]


class _Err(Exception):
    def __init__(self, msg, status=None, headers=None):
        super().__init__(msg)
        if status is not None:
            self.status_code = status
        if headers is not None:
            self.response = SimpleNamespace(headers=headers, status_code=status)


def test_classify_errors():
    assert classify_error(_Err("x", 429)) == "rate_limit"
    assert classify_error(RuntimeError("Error code: 429 - Rate limit reached")) == "rate_limit"
    assert classify_error(_Err("x", 503)) == "unavailable"
    assert classify_error(RuntimeError("503 service unavailable")) == "unavailable"
    assert classify_error(TimeoutError()) == "timeout"
    assert classify_error(type("APITimeoutError", (Exception,), {})("boom")) == "timeout"
    assert classify_error(RuntimeError("Request timed out.")) == "timeout"
    assert classify_error(RuntimeError("invalid api key")) is None
    assert classify_error(None) is None


def test_retry_after_sources():
    assert retry_after(_Err("x", 429, {"retry-after": "12"})) == 12.0
    assert retry_after(_Err("x", 429, {"retry-after-ms": "1500"})) == 1.5
    assert retry_after(RuntimeError("Rate limit reached. Please try again in 7.5s.")) == 7.5
    assert retry_after(RuntimeError("Please try again in 1m2.5s")) == pytest.approx(62.5)
    assert retry_after(RuntimeError("'retryDelay': '37s'")) == 37.0
    assert retry_after(RuntimeError("nothing")) is None


def test_cooldown_exponential_backoff_cap_and_reset():
    c = Clock()
    cd = Cooldowns(clock=c)
    assert [cd.cool("groq", "m", "rate_limit") for _ in range(7)] == [15, 30, 60, 120, 240, 300, 300]
    assert cd.remaining("groq", "m") == 300
    cd.clear("groq", "m")
    assert cd.remaining("groq", "m") == 0 and cd.cool("groq", "m", "rate_limit") == 15
    assert cd.cool("groq", "other", "rate_limit", seconds=7.5) == 7.5             # Retry-After wins
    c.t += 8
    assert cd.remaining("groq", "other") == 0


def test_fallback_state_describe():
    c = Clock()
    fb = FallbackState(clock=c)
    assert "No provider is rate limited" in fb.describe(["groq", "openai"])
    fb.failed("groq", "qwen", RuntimeError("429 rate limit"))
    fb.succeeded("openai", "gpt-4o-mini")
    text = fb.describe(["groq", "openai"])
    assert "openai (gpt-4o-mini)" in text and "groq qwen (rate limited" in text and "Next in line: openai" in text
    fb.failed("openai", "gpt-4o-mini", RuntimeError("503"))
    assert "local model" in fb.describe(["groq", "openai"])


# ------------------------------------------------------------------ brain integration (fakes only)
@pytest.fixture(autouse=True)
def world(monkeypatch):
    import core.inference.ollama as oll
    oll.reset_health_cache()
    monkeypatch.setattr(brain_mod, "is_online", lambda: True)
    monkeypatch.setattr(oll, "ollama_available", lambda *a, **k: False)
    monkeypatch.setattr(Config, "ACTIVE_PROVIDER", "auto", raising=False)
    monkeypatch.setattr(Config, "LOCAL_FIRST", False, raising=False)
    monkeypatch.setattr(Config, "ENGINE", "auto", raising=False)
    monkeypatch.setattr(Config, "HEDGE_DELAY", 0, raising=False)
    monkeypatch.setattr(Config, "GROQ_FALLBACK_MODELS", (), raising=False)
    monkeypatch.setattr(Brain, "_ddg_search", lambda self, p: "ddg-fallback")
    prev = set_tracker(UsageTracker(persist=False))
    yield
    set_tracker(prev)
    oll.reset_health_cache()


def make_brain():
    b = Brain.__new__(Brain)
    for name in ("groq_client", "openai_client", "deepseek_client", "mistral_client", "anthropic_client",
                 "gemini_new_client", "gemini_model", "gemini_chat", "provider_manager",
                 "context_compiler", "vector_store", "memory_manager"):
        setattr(b, name, None)
    b.system_prompt = "sys"
    b.groq_model = "qwen/qwen3.8-27b"
    b._cache, b._cache_max, b._cache_ttl = OrderedDict(), 64, 45.0
    return b


def client(*items):
    queue, calls = list(items), []

    def create(**kw):
        calls.append(kw)
        item = queue.pop(0) if queue else "default"
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item))], usage=None)
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), calls=calls)


def test_first_provider_working_is_unchanged():
    b = make_brain()
    b.groq_client, b.openai_client = client("from groq"), client("from openai")
    assert b.ask("hello there", use_rag=False) == "from groq"
    assert b.openai_client.calls == []
    assert b.fallback_status()["cooling"] == []


def test_429_parks_the_model_and_the_next_ask_skips_it_without_a_call():
    b = make_brain()
    b.groq_client = client(RuntimeError("Error code: 429 - Rate limit reached for model qwen/qwen3.8-27b"))
    b.openai_client = client("one", "two")
    assert b.ask("first question", use_rag=False) == "one"
    assert b.ask("second question", use_rag=False) == "two"
    assert len(b.groq_client.calls) == 1                                    # cooled: not called again
    cooling = b.fallback_status()["cooling"]
    assert cooling[0]["provider"] == "groq" and cooling[0]["reason"] == "rate_limit" and cooling[0]["seconds_left"] > 10
    assert "groq" in b.describe_fallback() and "openai" in b.describe_fallback()


def test_retry_after_header_is_respected():
    b = make_brain()
    b.groq_client = client(_Err("rate limited", 429, {"retry-after": "42"}))
    b.openai_client = client("ok")
    b.ask("q", use_rag=False)
    assert 40 < b.fallback_status()["cooling"][0]["seconds_left"] <= 42


def test_timeout_and_503_cool_down_too():
    b = make_brain()
    b.groq_client = client(type("APITimeoutError", (Exception,), {})("Request timed out."))
    b.openai_client = client(RuntimeError("503 service unavailable"), "x")
    b.deepseek_client = client("from deepseek")
    assert b.ask("q", use_rag=False) == "from deepseek"
    reasons = {c["provider"]: c["reason"] for c in b.fallback_status()["cooling"]}
    assert reasons == {"groq": "timeout", "openai": "unavailable"}


def test_other_errors_do_not_cool_down():
    b = make_brain()
    b.groq_client = client(RuntimeError("invalid api key"), "later")
    b.openai_client = client("ok")
    b.ask("q1", use_rag=False)
    assert b.fallback_status()["cooling"] == []
    assert b.ask("q2", use_rag=False) == "later"


def test_all_cloud_cooling_uses_local_ollama(monkeypatch):
    b = make_brain()
    b.groq_client = client(RuntimeError("429 rate limit"))
    b.openai_client = client(RuntimeError("429 too many requests"))
    local_calls = []
    monkeypatch.setattr(Brain, "_ask_local_engine",
                        lambda self, *a, **k: local_calls.append(a) or "local answer")
    assert b.ask("q1", use_rag=False) == "local answer"                     # both just hit 429: local stands in
    assert b.ask("q2", use_rag=False) == "local answer"                     # both cooling: no cloud call at all
    assert len(b.groq_client.calls) == 1 and len(b.openai_client.calls) == 1
    assert b.fallback_status()["local_fallbacks"] == 2
    assert "local model" in b.describe_fallback()


def test_fixed_provider_cooling_falls_to_local(monkeypatch):
    monkeypatch.setattr(Config, "ACTIVE_PROVIDER", "groq", raising=False)
    b = make_brain()
    b.groq_client = client(RuntimeError("429 rate limit"))
    monkeypatch.setattr(Brain, "_ask_local_engine", lambda self, *a, **k: "local")
    assert b.ask("q", use_rag=False) == "local"


def test_client_side_token_bucket_skips_a_burst(monkeypatch):
    monkeypatch.setattr(Config, "PROVIDER_RPM", {"groq": 2, "openai": 60}, raising=False)
    b = make_brain()
    b.groq_client = client("g1", "g2", "g3")
    b.openai_client = client("o1")
    got = [b.ask(f"question {i}", use_rag=False) for i in range(3)]
    assert got == ["g1", "g2", "o1"] and len(b.groq_client.calls) == 2


def test_skipped_provider_is_not_reported_as_a_circuit_failure(monkeypatch):
    b = make_brain()
    reports = []
    b.provider_manager = SimpleNamespace(allow=lambda n: True, report=lambda n, ok, err="": reports.append((n, ok)),
                                         query=lambda *a, **k: (None, None))
    b._fallback().cooldowns.cool("groq", "qwen/qwen3.8-27b", "rate_limit", 60)
    b.groq_client = client("never")
    b.openai_client = client("ok")
    assert b.ask("q", use_rag=False) == "ok"
    assert ("groq", False) not in reports and b.groq_client.calls == []


def test_stream_skips_cooling_provider_and_cools_on_429():
    b = make_brain()

    def stream_429(**kw):
        raise RuntimeError("429 rate limit")
    b.groq_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stream_429)))

    def stream_ok(**kw):
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))], usage=None)])
    b.openai_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stream_ok)))
    assert "".join(b.ask_stream("hello")) == "hi"
    assert b._fallback().cooling("groq", "qwen/qwen3.8-27b") > 0
