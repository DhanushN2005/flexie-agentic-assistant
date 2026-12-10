"""Grounded answers to "do you have X?" and "how do you decide what to do?".

Both read live data instead of a hand-written list, so a feature added later (core/features/*) is known at once:
* capability questions search the agent catalogue (core/agent/catalogue.py, which merges the feature registry);
* the "how do you work" answer reads the current switches (FLEXIE_LAYA, FLEXIE_AGENT, FLEXIE_TRANSLATOR).
"""
from __future__ import annotations

import re

CAPABILITY_Q = re.compile(
    r"^\s*(?:hey\s+|hi\s+)?(?:flexi(?:e|ee)?\W*\s*)?(?:so\s+)?(?:"
    r"do\s+you\s+(?:have|support|know\s+how\s+to|offer)|are\s+you\s+able\s+to|is\s+there\s+(?:a|an|any)\s+"
    r"(?:way|command|feature|option)\s+(?:to|for)|can\s+you\s+(?:also\s+|even\s+)?(?:do|handle|support|manage)"
    r")\b\s*(?P<what>.*?)\W*$", re.I)
HOW_Q = re.compile(
    r"\bhow\s+(?:do|does)\s+(?:you|flexie)\s+(?:decide|choose|pick|understand|know\s+what|work|process|handle\s+"
    r"(?:a|my)\s+command)|\bhow\s+(?:are|is)\s+(?:my\s+)?commands?\s+(?:handled|processed|routed)\b"
    r"|\bwhat\s+(?:model|ai|llm|brain)\s+are\s+you\s+using\b|\bis\s+laya\s+(?:on|off|running|enabled)\b", re.I)

_STOP = set("""a an the any some to for of on in at with and or me my your you i it this that do does have has
support know how able there is are can also even handle manage way command feature option please flexie flexi
flexiee like thing things something""".split())
_WORD = re.compile(r"[a-z0-9]+")
# words too generic to prove a capability on their own ("time travel" must not match "a set time")
_WEAK = set("time way task tasks stuff app apps use make get run feature features tool tools work job jobs".split())
_SYNONYMS = {"website": ("web", "page", "site"), "monitoring": ("monitor", "watch"), "monitor": ("watch",),
             "music": ("song", "youtube", "play"), "mail": ("email",), "email": ("mail",), "notes": ("note", "obsidian"),
             "message": ("whatsapp", "telegram"), "alarm": ("timer",), "pc": ("computer",), "scheduling": ("schedule",),
             "whatsapp": ("message", "contact"), "sms": ("message",), "calculator": ("calc", "arithmetic", "math"),
             "maths": ("calc", "math"), "math": ("calc", "arithmetic"), "reminder": ("remind",), "screenshot": ("capture", "screen"),
             "voice": ("speech", "speak"), "browser": ("chrome", "web"), "files": ("file",), "weather": ("forecast",)}


def _content_words(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 1]


def _you(summary: str) -> str:
    return (summary.replace("the user says", "you say").replace("the user's", "your").replace("the user", "you"))


def capability_answer(question: str) -> str | None:
    m = CAPABILITY_Q.search(question or "")
    if not m:
        return None
    words = _content_words(m.group("what"))
    if not words:
        return None
    try:
        from core.agent.catalogue import _all_caps as _all
    except Exception:  # noqa: BLE001
        return None
    def stem(w: str) -> str:
        return re.sub(r"(?:ing|ed|es|s)$", "", w) if len(w) > 4 else w

    def hits(w: str, hay: set) -> int:
        """How many of the word's forms (itself + synonyms) appear in the capability text; 0 = no match."""
        found = 0
        for alt in {w, *_SYNONYMS.get(w, ()), *_SYNONYMS.get(stem(w), ())}:
            sw = stem(alt)
            for h in hay:
                sh = stem(h)
                short, long_ = sorted((sw, sh), key=len)
                if sw == sh or (len(short) >= 5 and long_.startswith(short) and len(short) >= 0.75 * len(long_)):
                    found += 2 if alt == w else 1          # the user's own word counts more than a synonym
                    break
        return found

    strong = [w for w in words if w not in _WEAK] or words
    need = len(strong) if len(strong) <= 2 else max(2, -(-2 * len(strong) // 3))   # all of 1-2 words, else two thirds
    scored = []
    for idx, cap in enumerate(_all()):
        hay = set(_WORD.findall((cap.summary + " " + cap.example + " " + cap.intent.replace("_", " ")).lower()))
        per = [hits(w, hay) for w in strong]
        n = sum(1 for x in per if x)
        if n >= need:
            scored.append((-n, -sum(per), idx, cap))
    scored.sort(key=lambda t: t[:3])
    good, seen = [], set()
    for *_k, c in scored:
        if "(alias)" in c.summary or c.summary in seen:
            continue
        seen.add(c.summary)
        good.append(c)
        if len(good) == 3:
            break
    if not good:
        return (f"I don't have a dedicated command for {' '.join(words)}. If an AI model is online I can still try "
                "it through my agent, and I'll ask before anything risky.")
    first = good[0]
    summ = _you(first.summary)
    reply = f"Yes: {summ}."
    if first.example:
        reply += f" Try saying: '{first.example}'."
    extra = [c for c in good[1:] if c.summary != first.summary]
    if extra:
        reply += " Related: " + "; ".join(_you(c.summary) for c in extra) + "."
    return reply


def how_i_work() -> str:
    def _mode(mod, fn="mode"):
        try:
            return getattr(__import__(mod, fromlist=[fn]), fn)()
        except Exception:  # noqa: BLE001
            return "off"

    laya = _mode("core.agent.decision")
    agent = _mode("core.agent.gate", "agent_mode")
    translator = _mode("core.agent.translator")
    parts = ["First my keyword router reads your words; a precise match runs straight away."]
    if laya == "on":
        parts.append("My Laya model votes with the router: when both agree I act, when the router is sure of a "
                     "harmless command it wins, a calibrated Laya can pick when the router is unsure, and any risky "
                     "disagreement makes me ask you.")
    elif laya == "shadow":
        parts.append("My Laya model is in shadow mode: it only logs what it would have done, it doesn't decide yet.")
    else:
        parts.append("My Laya decision model is switched off right now, so the router decides on its own.")
    if translator == "on":
        parts.append("A small local Qwen model rewrites unusual phrasings into commands I know.")
    if agent != "off":
        parts.append("When nothing is sure, or you ask for several steps, an AI agent plans it using only my own "
                     "commands.")
    parts.append("Deleting, shutting down, sending or running commands always waits for your yes.")
    return " ".join(parts)


def features_payload() -> dict:
    """What the dashboard's Features page shows: the capability groups and every command with an example, read
    live from Flexie's own self-knowledge and command catalogue (so new features appear without editing the page)."""
    groups = []
    try:
        from engines.self_awareness import CAPABILITY_GROUPS
        groups = [{"name": n, "text": d} for n, d in CAPABILITY_GROUPS]
    except Exception:  # noqa: BLE001
        pass
    commands = []
    try:
        from core.agent.catalogue import _all_caps
        seen = set()
        for cap in _all_caps():
            if not cap.example or cap.example in seen or "(alias)" in cap.summary:
                continue
            seen.add(cap.example)
            commands.append({"intent": cap.intent, "summary": _you(cap.summary), "example": cap.example,
                             "online": bool(cap.online)})
    except Exception:  # noqa: BLE001
        pass
    return {"groups": groups, "commands": commands, "how": how_i_work()}
