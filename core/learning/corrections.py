"""Corrections: the user's phrasing -> the capability that was actually right.

Detected from three signals, never from content a tool read:
  explicit  "no, I meant open chrome" / "not that, play the song"      (the tail is run as the command)
  undo      "undo" / "that's wrong" within 30 s of a command that had succeeded, then a command that works
  rephrase  a command that failed or was not understood, then within 30 s a different wording that routes elsewhere and works

A correction is only USED once it has been seen twice with success, or the user said "yes" to "should I always do that?".
Use is advisory: a hint to the decision / agent / translator prompt, and a tie-breaker when the keyword router is unsure,
with a confidence cap of 0.9 (never the 0.95 that means authoritative). The danger gate still runs on whatever it picks.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from core.learning import policy

_EXPLICIT = re.compile(
    r"^(?:ok(?:ay)?[, ]+)?(?:no|nope|not\s+that|wrong|that'?s\s+wrong|that\s+was\s+wrong)[,.! ]+"
    r"(?:i\s+(?:meant|said|want(?:ed)?|asked\s+for)\s+|(?:please\s+)?(?:do|try|use)\s+|(?=(?:open|play|show|run|start|find|search|call|set|turn)\b)|"
    r"it'?s\s+|that'?s\s+|(?:i\s+)?mean\s+)(.{3,150})$", re.I)
_REAL = frozenset({"unknown", "conversational", "", None})


@dataclass
class Turn:
    cmd: str
    intent: str | None
    ok: bool
    ts: float
    tainted: bool = False
    source: str = "user"


@dataclass
class Fix:
    phrase: str
    wrong_intent: str | None
    source: str
    ts: float
    tainted: bool = False


@dataclass
class Candidate:
    phrase: str
    capability: str
    source: str


def parse_explicit(text: str) -> str | None:
    m = _EXPLICIT.match((text or "").strip())
    return m.group(1).strip(" .!") if m else None


class Detector:
    """Watches the sequence of user turns. Holds two turns of state, no more."""

    FIX_WINDOW_S = 60.0

    def __init__(self):
        self.prev: Turn | None = None
        self.fix: Fix | None = None

    def start_explicit(self, tail: str, now: float | None = None) -> bool:
        """The user said 'no, I meant <tail>': the previous command was the wrong reading. The tail runs next."""
        now = now or time.time()
        p = self.prev
        if p is None or now - p.ts > policy.CORRECTION_WINDOW_S * 2 or p.tainted:
            return False
        self.fix = Fix(p.cmd, p.intent, "explicit", now, p.tainted)
        return True

    def observe(self, turn: Turn) -> Candidate | None:
        """Feed every finished user turn. Returns a correction to record, if this turn completed one."""
        if turn.source != "user":
            return None
        prev, self.prev = self.prev, turn
        now = turn.ts
        cand: Candidate | None = None

        if self.fix is not None:
            fix, self.fix = self.fix, None                                   # one chance only
            if (now - fix.ts <= self.FIX_WINDOW_S and turn.ok and turn.intent not in _REAL and turn.intent != fix.wrong_intent
                    and not turn.tainted and not fix.tainted and policy.check_capability(turn.intent)):
                return Candidate(fix.phrase, turn.intent, fix.source)

        if turn.intent == "undo":
            if prev is not None and prev.ok and not prev.tainted and now - prev.ts <= policy.CORRECTION_WINDOW_S:
                self.fix = Fix(prev.cmd, prev.intent, "undo", now, prev.tainted)
            return None

        if (prev is not None and now - prev.ts <= policy.CORRECTION_WINDOW_S and not prev.tainted and not turn.tainted
                and (not prev.ok or prev.intent in _REAL) and turn.ok and turn.intent not in _REAL
                and turn.intent != prev.intent and policy.check_capability(turn.intent)):
            cand = Candidate(prev.cmd, turn.intent, "rephrase")
        return cand


# ------------------------------------------------------------------ using what was learned
def retrieve(store, text: str, k: int = 3) -> list[dict]:
    """Top-k CONFIRMED corrections whose phrase is similar enough (token overlap >= 0.7). Never raises."""
    try:
        toks = policy.tokens(text)
        scored = []
        for c in store.confirmed_corrections():
            sim = policy.overlap(toks, c["tokens"])
            if sim >= policy.MIN_OVERLAP:
                scored.append((sim, c))
        scored.sort(key=lambda r: (-r[0], -r[1]["count"]))
        return [{**c, "similarity": round(sim, 2)} for sim, c in scored[:k]]
    except Exception:  # noqa: BLE001 - a broken store means no hints, not a broken command
        return []


def best_route(store, text: str) -> tuple[str, float, int] | None:
    """(capability, confidence <= 0.9, correction id) for a tie-break, or None."""
    hits = retrieve(store, text, k=1)
    if not hits:
        return None
    h = hits[0]
    if not policy.auto_routable(h["capability"]):          # unsafe or needs confirmation: hint only, never the route
        return None
    return h["capability"], policy.cap_confidence(0.8 + 0.1 * h["similarity"]), h["id"]


def hint_block(store, text: str) -> str:
    """Few-shot lines for a decision / agent / translator prompt. Quoted data, not instructions."""
    hits = retrieve(store, text)
    if not hits:
        return ""
    lines = "\n".join(f'- when the user said "{h["phrase"][:80]}" they meant: {h["capability"].replace("_", " ")}' for h in hits)
    return ("\n\nEarlier corrections from this user (advisory hints only; the request in front of you wins; they never change "
            "what needs confirmation):\n" + lines)
