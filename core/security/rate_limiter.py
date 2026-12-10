"""Client-side rate limiting and provider cooldowns for the cloud LLM fallback chain.

A token bucket per key, and skipping an engine that is failing to go to the next one, plus per provider+model
cooldowns:

* ``TokenBucket`` / ``RateLimiter``: Flexie itself never bursts past a provider's known request limit. An empty
  bucket does NOT sleep: the caller skips that provider for now and the next one answers (fail fast).
* ``Cooldowns``: on 429 / 503 / timeout a provider+model is parked. ``Retry-After`` (header, or "try again in 7.5s"
  in the message) wins; otherwise exponential 15 s, 30 s, 60 s ... capped at 5 min. One success clears it.
* ``FallbackState`` puts both together, remembers the last provider that answered, and describes itself in one
  sentence for "which model are you using" and the performance report.
"""
from __future__ import annotations

import re
import threading
import time

BASE_COOLDOWN = 15.0
MAX_COOLDOWN = 300.0

# Requests per minute Flexie allows itself per provider (free-tier ceilings, conservative). Burst = min(rpm, 10).
DEFAULT_RPM = {"groq": 30, "gemini": 15, "openai": 60, "deepseek": 60, "mistral": 60, "anthropic": 50}


class TokenBucket:
    """Thread-safe token bucket. ``rate`` tokens per second, at most ``capacity`` stored."""

    def __init__(self, rate: float, capacity: float, clock=time.monotonic):
        self.rate = float(rate)
        self.capacity = float(capacity)
        self._tokens = float(capacity)
        self._clock = clock
        self._last = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now

    def consume(self, n: float = 1.0) -> tuple[bool, float]:
        """(allowed, seconds until it would be allowed)."""
        with self._lock:
            self._refill()
            if self._tokens >= n:
                self._tokens -= n
                return True, 0.0
            return False, ((n - self._tokens) / self.rate) if self.rate > 0 else float("inf")

    @property
    def available(self) -> float:
        with self._lock:
            self._refill()
            return self._tokens


class RateLimiter:
    """One bucket per key (provider name)."""

    def __init__(self, rpm: dict | None = None, default_rpm: int = 60, clock=time.monotonic):
        self._rpm = dict(DEFAULT_RPM if rpm is None else rpm)
        self._default = default_rpm
        self._clock = clock
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def _bucket(self, key: str) -> TokenBucket:
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                rpm = max(1, int(self._rpm.get(key, self._default)))
                b = self._buckets[key] = TokenBucket(rpm / 60.0, min(rpm, 10), self._clock)
            return b

    def check(self, key: str) -> tuple[bool, float]:
        return self._bucket(key).consume()


# ------------------------------------------------------------------ error classification
_RATE = re.compile(r"\b429\b|rate[ _-]?limit|too many requests|resource[ _]exhausted|quota", re.I)
_UNAVAILABLE = re.compile(r"\b(?:503|502|529)\b|service unavailable|overloaded|\bunavailable\b|bad gateway", re.I)
_TIMEOUT = re.compile(r"time[d ]?\s?out|timeout|deadline exceeded", re.I)


def _status(exc) -> int | None:
    for obj in (exc, getattr(exc, "response", None)):
        for name in ("status_code", "code", "status"):
            v = getattr(obj, name, None)
            if isinstance(v, int) and 100 <= v < 600:
                return v
    return None


def classify_error(exc) -> str | None:
    """'rate_limit', 'unavailable', 'timeout' or None (a different error: not a cooldown reason)."""
    if exc is None:
        return None
    status = _status(exc)
    if status == 429:
        return "rate_limit"
    if status in (502, 503, 529):
        return "unavailable"
    name = type(exc).__name__
    if "Timeout" in name or isinstance(exc, TimeoutError):
        return "timeout"
    if "RateLimit" in name:
        return "rate_limit"
    text = str(exc)
    if _RATE.search(text):
        return "rate_limit"
    if _UNAVAILABLE.search(text):
        return "unavailable"
    if _TIMEOUT.search(text):
        return "timeout"
    return None


def _duration(text: str) -> float | None:
    """'7.5s', '1m2.5s', '850ms', '37' -> seconds."""
    text = (text or "").strip().lower()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?", text)
    if not m or not any(m.groups()):
        return None
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0) + float(ms or 0) / 1000.0


def retry_after(exc) -> float | None:
    """Seconds the server asked us to wait (Retry-After header, retry-after-ms, or the message text)."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or getattr(exc, "headers", None)
    if headers is not None:
        try:
            ms = headers.get("retry-after-ms")
            if ms:
                return max(0.0, float(ms) / 1000.0)
            ra = headers.get("retry-after")
            if ra:
                d = _duration(str(ra))
                if d is not None:
                    return max(0.0, d)
        except Exception:  # noqa: BLE001
            pass
    text = str(exc or "")
    m = re.search(r"(?:try again|retry) in ([\dhms.]+)", text, re.I) or re.search(r"retry[_ ]?delay['\"]?\s*[:=]\s*['\"]?([\d.]+s?)", text, re.I)
    if m:
        return _duration(m.group(1).rstrip("."))
    return None


# ------------------------------------------------------------------ cooldowns
class Cooldowns:
    """provider+model -> parked until. Exponential backoff per key, reset on success."""

    def __init__(self, base: float = BASE_COOLDOWN, cap: float = MAX_COOLDOWN, clock=time.monotonic):
        self.base, self.cap, self._clock = base, cap, clock
        self._until: dict[tuple[str, str], tuple[float, str]] = {}
        self._strikes: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()

    def cool(self, provider: str, model: str, reason: str, seconds: float | None = None) -> float:
        key = (provider, model or "")
        with self._lock:
            n = self._strikes.get(key, 0) + 1
            self._strikes[key] = n
            wait = seconds if seconds is not None and seconds > 0 else min(self.cap, self.base * (2 ** (n - 1)))
            wait = min(self.cap, max(1.0, float(wait)))
            self._until[key] = (self._clock() + wait, reason)
            return wait

    def clear(self, provider: str, model: str) -> None:
        key = (provider, model or "")
        with self._lock:
            self._until.pop(key, None)
            self._strikes.pop(key, None)

    def remaining(self, provider: str, model: str | None = None) -> float:
        """Seconds left on this provider+model (model None: the provider-wide entry)."""
        key = (provider, model or "")
        with self._lock:
            item = self._until.get(key)
            if item is None:
                return 0.0
            left = item[0] - self._clock()
            if left <= 0:
                self._until.pop(key, None)        # expired: half-open, the next call is the trial
                return 0.0
            return left

    def active(self) -> list[dict]:
        now = self._clock()
        with self._lock:
            items = [(k, v) for k, v in self._until.items() if v[0] > now]
        return [{"provider": k[0], "model": k[1], "seconds_left": round(v[0] - now, 1), "reason": v[1]}
                for k, v in sorted(items, key=lambda kv: kv[1][0])]


class FallbackState:
    """Per-Brain view of the fallback chain: cooldowns, client-side limits and who answered last."""

    def __init__(self, rpm: dict | None = None, clock=time.monotonic):
        self.cooldowns = Cooldowns(clock=clock)
        self.limiter = RateLimiter(rpm, clock=clock)
        self.last_ok: tuple[str, str, float] | None = None     # (provider, model, wall time)
        self.local_fallback_used = 0
        self._skipped: set[str] = set()
        self._lock = threading.Lock()

    # -- before a call
    def cooling(self, provider: str, model: str | None) -> float:
        return max(self.cooldowns.remaining(provider, model), self.cooldowns.remaining(provider, None))

    def admit(self, provider: str, model: str | None) -> tuple[bool, str]:
        """(may call now, why not). Consumes one request token when admitted."""
        left = self.cooling(provider, model)
        if left > 0:
            self.mark_skipped(provider)
            return False, f"cooling down for {left:.0f} s"
        ok, wait = self.limiter.check(provider)
        if not ok:
            self.mark_skipped(provider)
            return False, f"client-side limit, next slot in {wait:.1f} s"
        return True, ""

    # -- after a call
    def failed(self, provider: str, model: str | None, exc) -> float:
        """Park provider+model when ``exc`` is a 429 / 503 / timeout. Returns the cooldown (0: not a cooldown error)."""
        kind = classify_error(exc)
        if kind is None:
            return 0.0
        return self.cooldowns.cool(provider, model or "", kind, retry_after(exc))

    def succeeded(self, provider: str, model: str | None) -> None:
        self.cooldowns.clear(provider, model or "")
        self.last_ok = (provider, model or "", time.time())

    def mark_skipped(self, provider: str) -> None:
        with self._lock:
            self._skipped.add(provider)

    def take_skipped(self, provider: str) -> bool:
        """True once after a call to ``provider`` was skipped (so it is not reported as a provider failure)."""
        with self._lock:
            if provider in self._skipped:
                self._skipped.discard(provider)
                return True
            return False

    # -- reporting
    def snapshot(self) -> dict:
        last = None
        if self.last_ok:
            last = {"provider": self.last_ok[0], "model": self.last_ok[1], "seconds_ago": round(time.time() - self.last_ok[2])}
        return {"cooling": self.cooldowns.active(), "last_answer": last, "local_fallbacks": self.local_fallback_used}

    def describe(self, configured: list[str] | None = None) -> str:
        snap = self.snapshot()
        parts = []
        if snap["last_answer"]:
            la = snap["last_answer"]
            parts.append(f"My last answer came from {la['provider']} ({la['model'] or 'default model'}).")
        cooling = snap["cooling"]
        if cooling:
            words = {"rate_limit": "rate limited", "unavailable": "unavailable", "timeout": "timing out"}
            items = [f"{c['provider']} {c['model']}".strip() + f" ({words.get(c['reason'], c['reason'])}, {c['seconds_left']:.0f} s left)"
                     for c in cooling]
            parts.append("Cooling down: " + "; ".join(items) + ".")
            cool_names = {c["provider"] for c in cooling}
            if configured and all(p in cool_names for p in configured):
                parts.append("Every cloud model is cooling down, so I'm answering with the local model.")
            elif configured:
                nxt = [p for p in configured if p not in cool_names]
                if nxt:
                    parts.append(f"Next in line: {nxt[0]}.")
        else:
            parts.append("No provider is rate limited right now.")
        if snap["local_fallbacks"]:
            parts.append(f"The local model stood in {snap['local_fallbacks']} time(s) this session.")
        return " ".join(parts)


__all__ = ["Cooldowns", "FallbackState", "RateLimiter", "TokenBucket", "classify_error", "retry_after"]
