"""Voice intent "schedule": add / list / cancel tasks of core/scheduler.py.

    "schedule check the weather every day at 8am"
    "schedule open spotify tomorrow at 6pm"
    "list my schedules" / "what's scheduled"
    "cancel schedule 2" / "cancel all schedules"
"""
import re

_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}

LIST_RX = re.compile(r"\b(?:list|show|read|tell\s+me|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?"
                     r"(?:schedules|scheduled\s+(?:tasks|commands))\b|\bwhat(?:'s|\s+is)\s+scheduled\b", re.I)
CANCEL_RX = re.compile(r"\b(?:cancel|delete|remove|stop|clear|drop)\s+(?:the\s+|my\s+)?(?P<all>all\s+(?:my\s+|the\s+)?)?"
                       r"(?:schedules?|scheduled\s+(?:tasks?|commands?))\b(?:\s*(?:number|no\.?|#)?\s*(?P<ref>\d+|"
                       + "|".join(_NUM_WORDS) + r"))?", re.I)


def _sched():
    from core.scheduler import get_scheduler
    return get_scheduler()


def _list_text(s) -> str:
    from core.scheduler import describe
    tasks = s.active()
    if not tasks:
        return "You have no scheduled tasks."
    head = f"You have {len(tasks)} scheduled task{'s' if len(tasks) != 1 else ''}. "
    return head + " ".join(f"{i}: {t.prompt}, {describe(t)}." for i, t in enumerate(tasks, 1))


def handle_schedule(orch, c):
    text = (c or "").strip()
    s = _sched()
    if LIST_RX.search(text):
        orch.speak(_list_text(s))
        return True
    m = CANCEL_RX.search(text)
    if m:
        if m.group("all") or re.search(r"\ball\b", text, re.I):
            n = len(s.active())
            for t in list(s.active()):
                s.cancel(t.id)
            orch.speak(f"Cancelled {n} scheduled task{'s' if n != 1 else ''}." if n else "There was nothing scheduled.")
            return True
        ref = (m.group("ref") or "").lower()
        if not ref:
            orch.speak("Which one? " + _list_text(s) + " Say cancel schedule and the number.")
            return True
        # The user hears list POSITIONS ("1: check the weather ..."), so the number is a position, not a store id.
        act = s.active()
        n = _NUM_WORDS[ref] if ref in _NUM_WORDS else int(ref)
        idx = len(act) - 1 if n == -1 else n - 1
        gone = s.cancel(act[idx].id) if 0 <= idx < len(act) else None
        orch.speak(f"Cancelled: {gone.prompt}." if gone else f"I don't have a schedule number {ref}. "
                   + _list_text(s))
        return True

    from core.scheduler import PhraseError, describe, parse_schedule_command
    try:
        prompt, kind, spec = parse_schedule_command(text)
    except PhraseError as e:
        orch.speak(str(e))
        return True
    if s.is_dangerous(prompt):
        orch.speak(f"I won't run '{prompt}' unattended, because it needs your confirmation each time. "
                   "Say it when you want it done.")
        return True
    try:
        task = s.add(prompt, kind, spec)
    except (PhraseError, ValueError) as e:
        orch.speak(f"I couldn't schedule that: {e}")
        return True
    orch.speak(f"Scheduled {task.prompt}, {describe(task)}. It's number {len(s.active())} in your list.")
    return True
