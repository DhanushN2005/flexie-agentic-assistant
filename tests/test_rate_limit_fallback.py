"""Rate limit / outage fallback (core/security/rate_limiter.py). Live test 2026-12-08: a Groq 429 should park that model
and move straight to the next provider; when every cloud model is parked, the local model answers."""
from core.security.rate_limiter import (
    BASE_COOLDOWN,
    MAX_COOLDOWN,
    FallbackState,
    TokenBucket,
    classify_error,
    retry_after,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Err429(Exception):
    status_code = 429

    def __init__(self, msg="Rate limit reached. Please try again in 7.5s", headers=None):
        super().__init__(msg)
        self.response = type("R", (), {"headers": headers or {}})()


def test_429_is_classified_and_retry_after_is_read():
    assert classify_error(Err429()) == "rate_limit"
    assert retry_after(Err429()) == 7.5
    assert classify_error(ValueError("bad json")) is None


def test_cooldown_uses_retry_after_then_clears_on_success():
    clock = FakeClock()
    fb = FallbackState(clock=clock)
    wait = fb.failed("groq", "qwen", Err429())
    assert 7 <= wait <= 8
    ok, why = fb.admit("groq", "qwen")
    assert not ok and "cooling" in why
    assert fb.take_skipped("groq") is True and fb.take_skipped("groq") is False    # a skip is not a provider failure
    clock.t += 8
    assert fb.admit("groq", "qwen")[0]
    fb.failed("groq", "qwen", Err429(msg="rate limited"))
    fb.succeeded("groq", "qwen")
    assert fb.cooling("groq", "qwen") == 0


def test_exponential_cooldown_is_capped():
    clock = FakeClock()
    fb = FallbackState(clock=clock)
    waits = [fb.failed("gemini", "flash", Err429(msg="quota exceeded")) for _ in range(8)]
    assert waits[0] == BASE_COOLDOWN and waits[1] > waits[0] and max(waits) <= MAX_COOLDOWN


def test_other_errors_do_not_park_a_provider():
    fb = FallbackState(clock=FakeClock())
    assert fb.failed("groq", "qwen", ValueError("bad request")) == 0
    assert fb.admit("groq", "qwen")[0]


def test_token_bucket_fails_fast_instead_of_sleeping():
    clock = FakeClock()
    b = TokenBucket(rate=1.0, capacity=2, clock=clock)
    assert b.consume()[0] and b.consume()[0]
    ok, wait = b.consume()
    assert not ok and wait > 0
    clock.t += 1.0
    assert b.consume()[0]


def test_describe_says_when_everything_is_cooling():
    fb = FallbackState(clock=FakeClock())
    fb.failed("groq", "qwen", Err429())
    text = fb.describe(["groq"])
    assert "Cooling down" in text and "local model" in text
    assert "No provider is rate limited" in FallbackState(clock=FakeClock()).describe(["groq"])
