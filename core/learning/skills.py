"""Skills: a multi-step routine the user approved to save, replayed through the normal command path.

Offered once after a plan of 2+ steps finished with every step succeeding and no untrusted content anywhere in the turn
("Want me to save this as a skill? What should I call it?"). Saved only on a clear yes and a name.

A skill stores what the user asked for, as command text, never an approval and never a value that looks personal
(emails and phone numbers become placeholders; steps containing a secret are not saved at all). Replaying a skill hands each
step to ``orch.handle_command`` exactly as if the user had said it, so every step passes the same safety check and the
same confirmation as a typed command. If a step stops to ask for confirmation or fails, the replay stops there.
"""
from __future__ import annotations

import re
import time

from core.learning import policy

OFFER_TTL_S = 120.0
_YES = re.compile(r"^(?:ok(?:ay)?[, ]+)?(?:yes|yeah|yep|yup|sure|please|do\s+it|save\s+it|go\s+ahead|ok(?:ay)?)\b", re.I)
_NO = re.compile(r"^(?:no|nope|nah|not\s+now|don'?t|skip|cancel|never\s*mind|forget\s+it)\b", re.I)
_NAME_NOISE = re.compile(r"^(?:call\s+it|name\s+it|it'?s\s+called|its\s+called|the\s+name\s+is|call\s+that)\s+", re.I)
_RUN = re.compile(r"^(?:ok(?:ay)?[, ]+)?(?:please\s+)?(?:run|start|do|execute|use|play)\s+(?:my\s+|the\s+)?(?:skill\s+)?(.{2,60}?)(?:\s+skill)?[.!]?$", re.I)
_LIST = re.compile(r"^(?:what|which|list|show)\b.*\bskills\b", re.I)


def is_yes(text: str) -> bool:
    return bool(_YES.match((text or "").strip()))


def is_no(text: str) -> bool:
    return bool(_NO.match((text or "").strip()))


def eligible(steps: list[str], tainted: bool, ok: bool) -> bool:
    """Offer only after a fully successful, untainted multi-step plan made of ordinary user-derived commands."""
    if tainted or not ok or len(steps or []) < 2:
        return False
    return all(policy.check_text(s) for s in steps)


def clean_steps(steps: list[str]) -> list[str]:
    """Generalised step text. Approval-like and unsafe steps are dropped; an empty result means do not save."""
    out = []
    for s in steps or []:
        if not policy.check_text(s):
            continue
        out.append(policy.generalise(s)[:200])
    return out


def clean_name(reply: str) -> str | None:
    name = _NAME_NOISE.sub("", (reply or "").strip()).strip(" .!\"'")
    name = re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", "", name))[:40].strip()
    if len(name) < 2 or is_no(name) or not policy.check_text(name):
        return None
    return name


def match(skills: list[dict], text: str) -> dict | None:
    """The skill the user is asking to run: 'run morning setup', or a saved trigger phrase said again."""
    t = policy.normalise(text)
    m = _RUN.match((text or "").strip())
    asked = policy.normalise(m.group(1)) if m else ""
    for s in skills:
        if asked and policy.normalise(s["name"]) == asked:
            return s
        if t and any(policy.normalise(x) == t for x in s["triggers"]):
            return s
    return None


def is_list_request(text: str) -> bool:
    return bool(_LIST.match((text or "").strip()))


def replay(orch, skill: dict, store) -> str:
    """Run every step through the normal command path. Returns 'done', 'paused' (a step needs confirmation) or 'failed'."""
    store.touch_skill(skill["id"])
    steps = skill["steps"]
    for i, step in enumerate(steps, 1):
        try:
            result = orch.handle_command(step, is_subcommand=True, silent=False, source="skill", depth=1)
        except Exception as e:  # noqa: BLE001
            orch.speak(f"Step {i} of {skill['name']} failed: {type(e).__name__}. I stopped there.")
            return "failed"
        pending = getattr(orch, "_controller_pending", None)
        if callable(pending) and pending():
            left = len(steps) - i
            orch.speak(f"I stopped at step {i} because it needs your confirmation."
                       + (f" {left} more step{'s' if left != 1 else ''} will not run until you ask again." if left else ""))
            return "paused"
        if result is False or (isinstance(result, str) and result in ("failed", "blocked")):
            orch.speak(f"Step {i} of {skill['name']} did not work, so I stopped.")
            return "failed"
    return "done"


class Offer:
    """The one open 'save this as a skill?' question."""

    def __init__(self, steps: list[str], trigger: str):
        self.steps, self.trigger, self.stage, self.since = steps, trigger, "ask", time.monotonic()

    @property
    def expired(self) -> bool:
        return time.monotonic() - self.since > OFFER_TTL_S
