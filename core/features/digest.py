"""Morning digest: one short spoken summary of today's calendar, mail, weather, reminders and news.

    "brief me", "give me my briefing", "morning digest", "what's my day look like", "good morning"  -> morning_digest
    "brief me every morning at 8"                                                               -> digest_schedule

The sources are collected in parallel, each with a short timeout; a source that is not configured, slow or failing is
simply left out. The summary is made by the brain when it answers (at most 90 words), otherwise by a template.
"brief me every morning at 8" adds a core.scheduler task whose prompt is "brief me".

(The controller still answers the exact phrases "good morning flexie", "daily briefing" and "system report" itself.)

Collects each source into its own section, skips what isn't connected, then writes one short narrative.
"""
from __future__ import annotations

import concurrent.futures as cf
import logging
import re
from datetime import datetime, timedelta

from core.feature_registry import register

logger = logging.getLogger("Flexie.Digest")

MAX_WORDS = 90
SOURCE_TIMEOUT = 6.0          # seconds for all sources together
DIGEST_PROMPT = "brief me"


def _now() -> datetime:
    return datetime.now()


# ------------------------------------------------------------------------------------------------------ sources
def src_calendar(orch) -> dict | None:
    from core.features import calendar as cal
    now = _now()
    start = datetime.combine(now.date(), datetime.min.time())
    events, backend, _note = cal.events_between(start, start + timedelta(days=1))
    upcoming = [e for e in events if e.end > now]
    from core.connectors import when
    return {"count": len(upcoming),
            "items": [(e.title if e.all_day else f"{e.title} at {when.clock_label(e.start)}") for e in upcoming[:4]]}


def src_mail(orch) -> dict | None:
    from core.connectors import mail_peek
    engine = getattr(orch, "email", None)
    if not mail_peek.configured(engine):
        return None
    unread = mail_peek.unread_count(engine)
    top = mail_peek.peek_unread(engine, count=3)
    if unread is None and not top:
        return None
    return {"unread": unread if unread is not None else len(top),
            "top": [f"{mail_peek.sender_name(m['from'])}: {m['subject']}" for m in reversed(top)][:3]}


def src_weather(orch) -> dict | None:
    engine = getattr(orch, "weather", None)
    if engine is None:
        return None
    try:
        from utils.config import Config
        city = getattr(Config, "DEFAULT_CITY", "") or "Coimbatore"
    except Exception:  # noqa: BLE001
        city = "Coimbatore"
    text = str(engine.get_current(city) or "").strip()
    if not text or re.search(r"\b(?:couldn't|could not|unable|error|not found)\b", text, re.I):
        return None
    return {"text": text}


def src_reminders(orch) -> dict | None:
    out: dict = {}
    memory = getattr(orch, "memory", None)
    if memory is not None and hasattr(memory, "list_reminders"):
        items = list(memory.list_reminders() or [])
        out["reminders"] = items[:5]
        out["count"] = len(items)
    alarm = getattr(orch, "alarm", None)
    if alarm is not None and hasattr(alarm, "list_alarms"):
        text = str(alarm.list_alarms() or "")
        if text and not re.search(r"\bno\b", text, re.I):
            out["alarms"] = text
    return out or None


def src_news(orch) -> dict | None:
    engine = getattr(orch, "news", None)
    if engine is None:
        return None
    if hasattr(engine, "_fetch_feed"):
        items = engine._fetch_feed("general", 3) or []
        titles = [str(i.get("title", "")).strip() for i in items if isinstance(i, dict) and i.get("title")]
        return {"headlines": titles[:3]} if titles else None
    text = str(engine.get_headlines("general", 3) or "")
    return {"text": text} if text and "couldn't" not in text else None


SOURCES = {"calendar": src_calendar, "mail": src_mail, "weather": src_weather, "reminders": src_reminders,
           "news": src_news}


def collect(orch, timeout: float = SOURCE_TIMEOUT, sources: dict | None = None) -> dict:
    """Run every source in parallel; returns {name: data} for the ones that answered in time."""
    sources = sources or SOURCES
    pool = cf.ThreadPoolExecutor(max_workers=len(sources), thread_name_prefix="flexie-digest")
    futs = {pool.submit(fn, orch): name for name, fn in sources.items()}
    done, _pending = cf.wait(futs, timeout=timeout)
    pool.shutdown(wait=False)
    out: dict = {}
    for f in done:
        name = futs[f]
        try:
            data = f.result()
        except Exception as e:  # noqa: BLE001
            logger.debug("digest source %s failed: %s", name, type(e).__name__)
            continue
        if data:
            out[name] = data
    for f in _pending:
        logger.debug("digest source %s timed out", futs[f])
    return out


# ------------------------------------------------------------------------------------------------------ summary
def _cap_words(text: str, limit: int = MAX_WORDS) -> str:
    words = text.split()
    if len(words) <= limit:
        return text.strip()
    cut = " ".join(words[:limit])
    last = max(cut.rfind(". "), cut.rfind("; "))
    if last > len(cut) // 2:
        return cut[:last + 1].strip()
    return cut.rstrip(",;:") + "."


def facts_text(data: dict) -> str:
    lines = []
    c = data.get("calendar")
    if c is not None:
        lines.append(f"Calendar today: {c['count']} upcoming event(s)" + (": " + "; ".join(c["items"]) if c["items"] else ""))
    m = data.get("mail")
    if m:
        lines.append(f"Unread mail: {m['unread']}" + (". Latest: " + "; ".join(m["top"]) if m["top"] else ""))
    w = data.get("weather")
    if w:
        lines.append("Weather: " + w["text"][:200])
    r = data.get("reminders")
    if r:
        if r.get("reminders"):
            lines.append(f"Pending reminders ({r['count']}): " + "; ".join(r["reminders"]))
        if r.get("alarms"):
            lines.append("Alarms: " + r["alarms"][:150])
    n = data.get("news")
    if n:
        lines.append("Top headlines: " + ("; ".join(n["headlines"]) if n.get("headlines") else n.get("text", "")[:250]))
    return "\n".join(lines)


def template_summary(data: dict, now: datetime | None = None) -> str:
    now = now or _now()
    part = "morning" if now.hour < 12 else ("afternoon" if now.hour < 17 else "evening")
    out = [f"Good {part}."]
    c = data.get("calendar")
    if c is not None:
        if c["count"]:
            out.append(f"You have {c['count']} event{'s' if c['count'] != 1 else ''} today: " + ", ".join(c["items"][:3]) + ".")
        else:
            out.append("Your calendar is clear today.")
    m = data.get("mail")
    if m:
        s = f"{m['unread']} unread email{'s' if m['unread'] != 1 else ''}"
        if m["top"]:
            s += ", including " + m["top"][0]
        out.append(s + ".")
    w = data.get("weather")
    if w:
        out.append(w["text"].rstrip(".") + ".")
    r = data.get("reminders")
    if r and r.get("reminders"):
        out.append(f"Reminders: " + ", ".join(r["reminders"][:3]) + ".")
    n = data.get("news")
    if n and n.get("headlines"):
        out.append("Headlines: " + "; ".join(n["headlines"][:3]) + ".")
    if len(out) == 1:
        out.append("I couldn't reach any of your sources right now.")
    return _cap_words(" ".join(out))


_BAD_REPLY = re.compile(r"^\s*(?:error|sorry|i\s+(?:can't|cannot|couldn't)|\[)", re.I)


def make_summary(orch, data: dict) -> str:
    brain = getattr(orch, "brain", None)
    facts = facts_text(data)
    if brain is not None and hasattr(brain, "ask") and facts:
        prompt = ("Write a short spoken morning briefing for the user from these facts. At most 80 words, plain sentences, "
                  "no lists, no markdown, no emojis. Mention only what is in the facts; skip anything empty. Do not invent.\n"
                  f"Current time: {_now():%A %I:%M %p}\n\n{facts}")
        try:
            reply = str(brain.ask(prompt, use_rag=False, max_tokens=220) or "").strip()
        except TypeError:
            reply = str(brain.ask(prompt) or "").strip()
        except Exception as e:  # noqa: BLE001
            logger.debug("brain summary failed: %s", type(e).__name__)
            reply = ""
        reply = re.sub(r"[*#`_]+", "", reply).strip()
        if reply and not _BAD_REPLY.match(reply):
            return _cap_words(reply)
    return template_summary(data)


def handle_digest(orch, command: str) -> bool:
    try:
        orch.speak("Getting your briefing.", silent=True)
    except TypeError:
        pass
    data = collect(orch)
    orch.speak(make_summary(orch, data))
    return True


# ------------------------------------------------------------------------------------------------------ daily auto-run
def handle_schedule(orch, command: str, scheduler=None) -> bool:
    from core import scheduler as sched_mod
    from utils.voice_parse import strip_wake
    text = strip_wake(command).lower()
    try:
        kind, spec, _span = sched_mod.parse_when(text)
    except sched_mod.PhraseError as e:
        orch.speak(f"I couldn't tell when to brief you. {e}")
        return True
    s = scheduler or sched_mod.get_scheduler()
    replaced = 0
    for t in list(s.active()):
        if t.prompt.strip().lower() == DIGEST_PROMPT:
            s.cancel(t.id)
            replaced += 1
    try:
        task = s.add(DIGEST_PROMPT, kind, spec)
    except Exception as e:  # noqa: BLE001
        orch.speak(f"I couldn't schedule that: {e}")
        return True
    try:
        when_text = sched_mod.describe(task)
    except Exception:  # noqa: BLE001
        when_text = f"{kind} {spec}"
    orch.speak(("Updated. " if replaced else "Done. ") + f"I'll brief you automatically: {when_text}. "
               "Say 'list my schedules' to see it or 'cancel schedule' to stop it.")
    return True


_NO_SCHEDULE = r"(?!.*\b(?:every|each|daily\s+at|schedule[sd]?|weekdays?)\b)"

register(
    "morning_digest", handle_digest,
    patterns=[
        (r"^\s*(?:(?:please|hey|ok|okay|flexie|flexi)\W*\s+)*brief\s+me\b" + _NO_SCHEDULE, 0.96),
        (r"^" + _NO_SCHEDULE + r".*\bgive\s+me\s+(?:my|the|a|today's)\s+(?:morning\s+|daily\s+)?(?:briefing|brief|digest|rundown)\b", 0.96),
        (r"^" + _NO_SCHEDULE + r".*\bmorning\s+(?:digest|brief(?:ing)?)\b", 0.95),
        (r"^" + _NO_SCHEDULE + r".*\bwhat(?:'s|s|\s+is|\s+does)\s+my\s+day\s+look(?:s|ing)?\s+like\b", 0.96),
        (r"^\s*good\s+morning\W*$", 0.93),
    ],
    summary="spoken morning briefing: today's calendar, unread mail, weather, reminders and top headlines",
    effect="read", online=True, example="brief me")

register(
    "digest_schedule", handle_schedule,
    patterns=[(r"^\s*(?:please\s+)?(?:brief\s+me|(?:give\s+me\s+)?(?:my\s+|a\s+|the\s+)?(?:morning|daily)\s+"
               r"(?:digest|briefing|brief))\s+(?:every|each)\s+(?:day|morning|weekday)", 0.97)],
    summary="run the morning briefing automatically every day at a set time", effect="write", online=False,
    example="brief me every morning at 8")
