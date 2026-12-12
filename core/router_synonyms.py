"""Second-chance rewrite for the keyword router: common phrasal verbs -> the plain verbs the rules know.

IntentRouter.route() tries a command as spoken first. Only when the rules do not recognise it (conversational, or
confidence below 0.8) does it retry ``rewrite(command)``; exact commands that already work are never touched.

The families are general English phrasal verbs for the actions Flexie has (open, close, louder, quieter, mute,
pause, resume, skip), not phrases copied from an eval set. Negations ("don't bring up chrome") and questions
("how do i pull up the task manager?") are never rewritten: they belong to the router's guards and the agent.
"""
from __future__ import annotations

import re

_NEGATION = re.compile(r"\b(?:don'?t|do\s+not|never|no\s+need|stop\s+(?:trying|asking))\b", re.I)
_QUESTION = re.compile(r"^\s*(?:how|why|what|when|where|which|who|can\s+i|should\s+i|is\s+it|does)\b", re.I)
_DEVICE = r"(?:pc|computer|laptop|system|machine|windows)"

# (pattern, replacement) applied in order; each pattern consumes the verb phrase and keeps the object (group "obj").
_RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), r) for p, r in [
    # open / start an app
    (r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:bring|pull|fire|boot|load|spin|pop|crack)\s+up\s+(?:the\s+|my\s+)?(?P<obj>.+?)"
     r"(?:\s+for\s+me)?(?:\s+please)?$", "open {obj}"),
    (r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:bring|pull|fire|boot|load|spin)\s+(?:the\s+|my\s+)?(?P<obj>.+?)\s+up"
     r"(?:\s+for\s+me)?(?:\s+please)?$", "open {obj}"),
    (r"^(?:please\s+)?(?:get|have)\s+(?:the\s+|my\s+)?(?P<obj>.+?)\s+(?:going|running|started|open|up)(?:\s+for\s+me)?$",
     "open {obj}"),
    (r"^(?:please\s+|can\s+you\s+)?(?:launch|start\s+up|open\s+up|crack\s+open|pop\s+open)\s+(?:the\s+|my\s+)?(?P<obj>.+?)"
     r"(?:\s+for\s+me)?(?:\s+please)?$", "open {obj}"),
    # close an app (never the computer: "shut down the pc" stays a power command)
    (r"^(?:please\s+|can\s+you\s+)?(?:kill|quit|exit(?:\s+out\s+of)?|terminate|close\s+out(?:\s+of)?|x\s+out\s+of|"
     r"get\s+rid\s+of|dismiss)\s+(?:the\s+|my\s+)?(?P<obj>(?!(?:the\s+|my\s+)?" + _DEVICE + r"\b).+?)(?:\s+please)?$", "close {obj}"),
    (r"^(?:please\s+)?(?:shut)\s+(?:the\s+|my\s+)?(?P<obj>(?!(?:the\s+|my\s+)?" + _DEVICE + r"\b|down\b|up\b).+?)(?:\s+down)?$", "close {obj}"),
    (r"^i'?m\s+(?:done|finished)\s+with\s+(?:the\s+|my\s+)?(?P<obj>(?!(?:the\s+|my\s+)?" + _DEVICE + r"\b)[\w .-]+?)(?:,\s*(?:close|shut|kill)\s+it.*)?$",
     "close {obj}"),
    # louder / quieter / mute
    (r"^(?:please\s+)?(?:crank|turn|pump|bump|boost)\s+(?:it|this|that|the\s+(?:volume|sound|music|audio))\s+up\b.*$", "volume up"),
    (r"^(?:please\s+)?(?:crank|turn|pump|bump|boost)\s+up\s+(?:the\s+)?(?:volume|sound|music|audio)\b.*$", "volume up"),
    (r"^(?:please\s+)?(?:turn|keep|bring)\s+(?:it|this|that|the\s+(?:volume|sound|music|audio))\s+down\b.*$", "volume down"),
    (r"^(?:it'?s|this\s+is|that'?s|the\s+(?:music|sound|volume)\s+is)\s+(?:way\s+|much\s+|far\s+)?too\s+loud\b.*$", "volume down"),
    (r"^(?:i\s+)?can'?t\s+hear\s+(?:it|anything|the\s+(?:music|sound|video))\b.*$", "volume up"),
    (r"^(?:please\s+)?(?:silence|hush)\s+(?:the\s+)?(?:pc|computer|laptop|sound|audio|speakers?)\b.*$", "mute"),
    # pause / resume / skip what is playing
    (r"^(?:please\s+)?(?:pause|hold|stop)\s+(?:the\s+)?(?:music|song|track|playback|video)(?:\s+for\s+a\s+(?:sec|second|bit|moment|minute))?$",
     "pause music"),
    (r"^(?:please\s+)?(?:resume|continue|unpause|keep)\s+(?:playing|playback|the\s+(?:music|song|track|video))$", "resume music"),
    (r"^(?:please\s+)?(?:skip|next)\s+(?:this|the)\s+(?:song|track)$", "next song"),
]]


def rewrite(command: str) -> str | None:
    """The plain-verb form of ``command``, or None when no family applies (or it is a negation / question)."""
    text = re.sub(r"\s+", " ", (command or "").strip().lower()).rstrip(".!")
    if not text or len(text) > 120 or _NEGATION.search(text) or _QUESTION.search(text):
        return None
    for rx, out in _RULES:
        m = rx.match(text)
        if m:
            obj = (m.groupdict().get("obj") or "").strip(" ,.")
            if "{obj}" in out and not obj:
                continue
            return out.format(obj=obj)
    return None
