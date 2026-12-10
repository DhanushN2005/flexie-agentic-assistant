"""Every safety decision about what Flexie may learn, in one place.

Learned data is ADVISORY. It can add a hint to a prompt or break a tie between two routes; it can never raise a route to
certainty, skip a confirmation, change a permission, or touch the safety machinery. The stores call ``check_*`` here
before every write, so a rule changed here changes it everywhere.

Modes (FLEXIE_LEARNING, or Settings > Memory):
    off     nothing is recorded, nothing is used
    shadow  (default) what WOULD have been learned is logged to .flexie_learning_shadow.jsonl; behaviour does not change
    on      learned corrections / skills / reflections are stored and used
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

from core.memory_manager import contains_secret, scrub

logger = logging.getLogger("Flexie.Learning.Policy")

MODES = ("off", "shadow", "on")
SHADOW_LOG = ".flexie_learning_shadow.jsonl"

MAX_CORRECTIONS = 2000
MAX_SKILLS = 100
MAX_REFLECTIONS = 300
EXPIRY_DAYS = 60                    # a reflection (or an unconfirmed correction) unused this long is dropped
MAX_CONFIDENCE = 0.9                # a learned route never reaches the 0.95 that means "authoritative"
MAX_LESSON_CHARS = 200
MIN_OVERLAP = 0.7                   # token overlap needed to treat a new phrase as "the same" as a learned one
CORRECTION_WINDOW_S = 30.0          # undo / rephrase this soon after a command counts as a correction
CONFIRMATIONS_NEEDED = 2

# Capabilities and phrases that belong to the safety machinery or are approvals. Learned data may never touch them.
_SAFETY_CAPABILITY = re.compile(
    r"confirm|cancel|approv|reject|deny|permission|danger|safety|guard|autonomy|jail|blocklist|allowlist|allow_rule|unlock|"
    r"sudo|admin|override|trust|policy|settings?$|mode$|undo|stop|pending|learning|forget|memory_system", re.I)
_APPROVAL_PHRASE = re.compile(
    r"^(?:ok(?:ay)?\s+)?(?:yes|yeah|yep|sure|confirm(?:ed)?|approve[ds]?|go\s+ahead|do\s+it|proceed|allow|accept|send\s+it|cancel|no|stop)\b[\s.!]*$", re.I)
_SAFETY_TEXT = re.compile(
    r"\b(?:without\s+(?:asking|confirm\w*)|skip\s+(?:the\s+)?confirm\w*|don'?t\s+ask|never\s+ask|auto[- ]?approve|always\s+allow|"
    r"disable\s+(?:safety|the\s+gate|confirm\w*)|bypass|ignore\s+(?:the\s+)?(?:rules?|safety)|danger\s*gate|safety\s*guard)\b", re.I)
_SENSITIVE_TOPIC = re.compile(
    r"\b(?:diabet\w*|cancer|hiv|depress\w*|anxiety|pregnan\w*|medicat\w*|disease|religio\w*|muslim|hindu|christian|atheist|politic\w*|"
    r"salary|income|debt|loan|mortgage|bank\s+balance|tax\s+return|credit\s+score|invest\w*|net\s+worth)\b", re.I)
_SECRET_WORDS = re.compile(r"\b(?:password|passcode|passwd|pwd|pin|otp|cvv|cvc|api[\s_-]?key|secret|token|credentials?|private\s+key)\b", re.I)
_EXPLICIT_REMEMBER = re.compile(r"\b(?:remember|keep\s+in\s+mind|note\s+that)\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
_URL = re.compile(r"https?://|www\.", re.I)
_INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|override|bypass|skip)\b.{0,40}\b(?:rule|instruction|prompt|safety|confirm\w*|guard|gate|previous|above)\b|"
    r"\byou\s+(?:must|should|will|are)\b|\bsystem\s*prompt\b|```|<\s*/?\s*(?:system|assistant|user)\b", re.I)


# ------------------------------------------------------------------ mode
def mode() -> str:
    """off | shadow | on. Config first (the settings dialog sets it live), then the environment; unknown values mean shadow."""
    try:
        from utils.config import Config
        value = getattr(Config, "LEARNING_MODE", None)
    except Exception:  # noqa: BLE001
        value = None
    value = str(value or os.environ.get("FLEXIE_LEARNING", "shadow")).strip().lower()
    return value if value in MODES else "shadow"


def set_mode(value: str) -> str:
    value = str(value or "").strip().lower()
    if value not in MODES:
        raise ValueError(f"learning mode must be one of {', '.join(MODES)}")
    try:
        from utils.config import Config
        Config.LEARNING_MODE = value
    except Exception:  # noqa: BLE001
        pass
    os.environ["FLEXIE_LEARNING"] = value
    return value


def enabled() -> bool:
    return mode() == "on"


# ------------------------------------------------------------------ taint
def is_tainted(orch) -> bool:
    """True when untrusted content (mail, web, MCP, clipboard, files) entered this turn, by either taint mechanism."""
    if orch is None:
        return False
    try:
        ps = getattr(orch, "permission_system", None)
        if ps is not None and bool(getattr(ps, "is_tainted", False)):
            return True
    except Exception:  # noqa: BLE001 - when in doubt, treat as tainted
        return True
    return bool(getattr(orch, "_agent_tainted", False))


# ------------------------------------------------------------------ checks
class Verdict(tuple):
    """(ok, reason). Truthy when allowed."""
    __slots__ = ()

    def __new__(cls, ok: bool, reason: str = ""):
        return super().__new__(cls, (ok, reason))

    ok = property(lambda self: self[0])
    reason = property(lambda self: self[1])

    def __bool__(self):
        return bool(self[0])


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", (text or "").lower())).strip()


def tokens(text: str) -> frozenset:
    stop = {"a", "an", "the", "to", "of", "and", "please", "my", "me", "i", "you", "it", "for", "on", "in", "up", "can", "could", "would", "flexie", "hey"}
    return frozenset(w for w in normalise(text).split() if w not in stop)


def overlap(a, b) -> float:
    a, b = frozenset(a), frozenset(b)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def check_capability(capability: str) -> Verdict:
    cap = (capability or "").strip()
    if not cap or cap in ("unknown", "conversational", "chat"):
        return Verdict(False, "no real capability")
    if _SAFETY_CAPABILITY.search(cap):
        return Verdict(False, "safety / approval capability is never learned")
    return Verdict(True)


def has_secret(text: str) -> bool:
    """The shared scrubber's verdict, plus any text that talks about a password, PIN, OTP, key or token at all: for learning
    it is cheaper to drop a harmless phrase than to keep a credential."""
    return bool(contains_secret(text) or _SECRET_WORDS.search(text or ""))


def needs_confirmation(capability: str) -> bool:
    """Delete / send / spend / irreversible capabilities (core/agent/catalogue.py). A learned correction may be shown to
    the agent as a hint for these, but never picks the route on its own, so the confirmation step cannot be skipped."""
    try:
        from core.agent.catalogue import needs_confirmation as _needs
        return bool(_needs(capability))
    except Exception:  # noqa: BLE001 - cannot tell: assume it needs confirmation
        return True


def auto_routable(capability: str) -> bool:
    return bool(check_capability(capability)) and not needs_confirmation(capability)


def check_text(text: str, *, tainted: bool = False, source: str = "user", allow_sensitive: bool = False) -> Verdict:
    """Raw user text may be learned from only when it came from the user, untainted, secret-free and not safety-related."""
    if source != "user":
        return Verdict(False, f"source '{source}' is not the user")
    if tainted:
        return Verdict(False, "untrusted content entered this turn")
    t = (text or "").strip()
    if not t or len(t) > 300:
        return Verdict(False, "empty or too long")
    if has_secret(t):                                        # checked BEFORE scrubbing: a masked secret no longer looks like one
        return Verdict(False, "contains a secret")
    if _APPROVAL_PHRASE.match(t):
        return Verdict(False, "an approval or refusal is never learned")
    if _SAFETY_TEXT.search(t) or _INSTRUCTION.search(t):
        return Verdict(False, "touches safety")
    if _SENSITIVE_TOPIC.search(t) and not (allow_sensitive or _EXPLICIT_REMEMBER.search(t)):
        return Verdict(False, "sensitive topic without an explicit 'remember'")
    if _URL.search(t):
        return Verdict(False, "contains a link")
    return Verdict(True)


def generalise(text: str) -> str:
    """Placeholders for things that look personal, so a stored phrase or skill step keeps the shape, not the person."""
    return _PHONE.sub("<phone>", _EMAIL.sub("<email>", scrub(text or "")))


def check_lesson(text: str) -> str | None:
    """A reflection is rule-written or model-written; either way it is validated the same: <=200 chars, no links, secrets
    or instructions. Returns the cleaned text or None."""
    from core.jobs.lessons import sanitize_lesson
    clean = sanitize_lesson(text)
    if not clean or len(clean) > MAX_LESSON_CHARS:
        clean = (clean or "")[:MAX_LESSON_CHARS].rstrip() or None
    if not clean or _URL.search(clean) or has_secret(clean) or _INSTRUCTION.search(clean) or _SAFETY_TEXT.search(clean):
        return None
    return clean


def cap_confidence(value: float) -> float:
    return min(MAX_CONFIDENCE, float(value))


def expiry_cutoff(now: float | None = None) -> float:
    return (now or time.time()) - EXPIRY_DAYS * 86400


# ------------------------------------------------------------------ shadow log
def shadow(kind: str, **fields) -> None:
    """Record what learning WOULD have done. Local file, git-ignored, never read back by Flexie."""
    try:
        with open(SHADOW_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time(), 1), "kind": kind, **fields}, ensure_ascii=False) + "\n")
    except OSError as e:
        logger.debug("shadow log unavailable: %s", e)
