"""Flexie's task scheduler: run a spoken command later, once or on a repeat.

    "schedule check the weather every day at 8am"     -> cron   "0 8 * * *"
    "schedule daily briefing every monday at 9"       -> cron   "0 9 * * 1"
    "schedule check my mail every 30 minutes"         -> interval "1800"
    "schedule open spotify tomorrow at 6pm"           -> once   "2026-12-09T18:00"

A due task's prompt is handed to ``submit_fn`` (the orchestrator's command queue), so it runs exactly like a typed or
spoken command: the keyword router sees it first. Rules:

* A prompt that ``DangerGate.detect()`` flags (deletes, sends, ...) is never auto-run: it is skipped, logged and the
  task's ``last_result`` says it needs the user. The same is true for power commands (shutdown / restart / log off).
* Runs missed while Flexie was closed fire once at startup at most (never a burst). A cron/once run that is more than
  ``MISSED_GRACE`` late is not run at all, only rescheduled ("8 am weather" at 11 pm is noise).
* Tasks live in ``flexie_schedule.json`` in the data folder (atomic write). Under pytest the default store is memory-only
  unless a path is given, so tests never touch the real file.

The task model (id, prompt, kind cron|interval|once, spec, next_run, last_run), the polling daemon thread and the
"next run is computed from now" rule. The cron parser and natural-phrase parser need no croniter dependency.

engines/automation.py (AutomationScheduler) keeps running the older automation jobs; this module does not touch it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

logger = logging.getLogger("Flexie.Scheduler")

KINDS = ("cron", "interval", "once")
MIN_INTERVAL = 60                 # seconds; "every 5 seconds" would flood the command queue
MISSED_GRACE = 12 * 3600          # a cron/once run later than this after Flexie restarts is skipped, not run
MAX_SLEEP = 60.0


# ==================================================================================================== cron parser
_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))     # minute hour day-of-month month day-of-week (0 = Sunday)
_DOW_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_MON_NAMES = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


class CronError(ValueError):
    pass


def _cron_value(tok: str, idx: int) -> int:
    low = tok.lower()
    if idx == 4 and low[:3] in _DOW_NAMES and not low.isdigit():
        return _DOW_NAMES[low[:3]]
    if idx == 3 and low[:3] in _MON_NAMES and not low.isdigit():
        return _MON_NAMES[low[:3]]
    if not tok.isdigit():
        raise CronError(f"bad value {tok!r}")
    v = int(tok)
    if idx == 4 and v == 7:              # 7 is Sunday too
        v = 0
    lo, hi = _FIELD_RANGES[idx]
    if not lo <= v <= hi:
        raise CronError(f"{v} out of range {lo}-{hi}")
    return v


def _parse_field(text: str, idx: int) -> set[int]:
    lo, hi = _FIELD_RANGES[idx]
    out: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError("empty list item")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            if not step_s.isdigit() or int(step_s) < 1:
                raise CronError(f"bad step {step_s!r}")
            step = int(step_s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a_s, b_s = part.split("-", 1)
            a = _cron_value(a_s, idx)
            b = 7 if (idx == 4 and b_s == "7") else _cron_value(b_s, idx)     # "1-7" = Monday..Sunday
            if a > b:
                raise CronError(f"bad range {part!r}")
        else:
            a = _cron_value(part, idx)
            b = hi if step > 1 else a    # "5/15" = from 5, every 15
        out.update(0 if (idx == 4 and v == 7) else v for v in range(a, b + 1, step))
    return out


@dataclass(frozen=True)
class Cron:
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset                  # 0 = Sunday
    dom_star: bool
    dow_star: bool

    def matches_day(self, d: datetime) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.days
        dow_ok = ((d.weekday() + 1) % 7) in self.weekdays
        if self.dom_star or self.dow_star:            # classic cron: when both are restricted, either may match
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def next_after(self, after: datetime) -> datetime:
        """First matching minute strictly after ``after`` (local naive datetime)."""
        start = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
        hours = sorted(self.hours)
        minutes = sorted(self.minutes)
        day = start.replace(hour=0, minute=0)
        for _ in range(366 * 5):                       # 5 years covers "Feb 29" style specs
            if self.matches_day(day):
                for h in hours:
                    for m in minutes:
                        cand = day.replace(hour=h, minute=m)
                        if cand >= start:
                            return cand
            day += timedelta(days=1)
        raise CronError("cron expression never fires")


def parse_cron(expr: str) -> Cron:
    fields = (expr or "").split()
    if len(fields) != 5:
        raise CronError("cron needs 5 fields: minute hour day month weekday")
    sets = [_parse_field(f, i) for i, f in enumerate(fields)]
    return Cron(*(frozenset(s) for s in sets), dom_star=fields[2] == "*", dow_star=fields[4] == "*")


def next_cron(expr: str, after: datetime) -> datetime:
    return parse_cron(expr).next_after(after)


# ================================================================================================= phrase parser
_WD = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?s?\b"
_TIME = r"(?P<time>\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)?|noon|midday|midnight)"
_PART_HOUR = {"morning": 8, "afternoon": 14, "evening": 18, "night": 21, "tonight": 21}
_N_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10,
            "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "half an": 0.5, "half": 0.5}
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class PhraseError(ValueError):
    pass


def _normalize(text: str) -> str:
    t = " " + (text or "").lower().strip() + " "
    t = re.sub(r"\b([ap])\.\s?m\.?", r"\1m", t)                       # "8 a.m." -> "8 am"
    t = re.sub(r"\b(\d{1,2})\s*o'?\s*clock\b", r"\1", t)
    t = t.replace("every single day", "every day").replace("everyday", "every day")
    return re.sub(r"\s+", " ", t).strip()


def parse_time(tok: str | None, default: tuple[int, int] = (9, 0), part: str | None = None) -> tuple[int, int]:
    """'8am' -> (8, 0); '8:30 pm' -> (20, 30); '20:15'; 'noon'. ``part`` (evening, tonight...) makes a bare 6 mean 18."""
    if not tok:
        return default
    tok = tok.strip()
    if tok in ("noon", "midday"):
        return 12, 0
    if tok == "midnight":
        return 0, 0
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?", tok)
    if not m:
        raise PhraseError(f"can't read the time {tok!r}")
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    elif ap is None and part in ("afternoon", "evening", "night", "tonight") and h < 12:
        h += 12
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise PhraseError(f"no such time {tok!r}")
    return h, mi


def _dow_list(text: str) -> list[int]:
    out = []
    for w in re.findall(_WD, text):
        out.append(_DOW_NAMES[w[:3]])
    return sorted(set(out))


def _num(tok: str | None) -> float:
    if not tok:
        return 1
    tok = tok.strip()
    return float(tok) if re.fullmatch(r"\d+", tok) else _N_WORDS.get(tok, 1)


_N = r"(?P<n>\d+|a|an|one|two|three|four|five|six|ten|fifteen|twenty|thirty|forty five|half an|half)"
_U = r"(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b"
_U_SHORT = r"(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?)\b"

# Each rule: (regex, builder(match, now) -> (kind, spec)). First match (in this order) wins.
_RULES: list[tuple[re.Pattern, Callable]] = []


def _rule(pattern: str):
    def deco(fn):
        _RULES.append((re.compile(pattern), fn))
        return fn
    return deco


@_rule(r"\bcron\s+(?P<expr>(?:\S+\s+){4}\S+)")
def _r_cron(m, now):
    expr = m.group("expr")
    parse_cron(expr)
    return "cron", expr


@_rule(rf"\bevery\s+(?:{_N}\s+)?{_U_SHORT}")
def _r_interval(m, now):
    secs = int(_num(m.group("n")) * _UNIT_SECONDS[m.group("unit")[0]])
    return "interval", str(max(MIN_INTERVAL, secs))


@_rule(r"\bevery\s+(?P<n>\d+|two|three|four|five|six|ten)\s+days\b")
def _r_every_n_days(m, now):
    return "interval", str(int(_num(m.group("n")) * 86400))


@_rule(r"\bevery\s+half\s+(?:an\s+)?hour\b")
def _r_half_hour(m, now):
    return "interval", "1800"


@_rule(r"\bhourly\b")
def _r_hourly(m, now):
    return "interval", "3600"


@_rule(rf"\b(?:every|each)\s+(?P<which>week\s*days?|weekends?)\b(?:\s+(?:at\s+)?{_TIME})?")
def _r_weekdays(m, now):
    h, mi = parse_time(m.group("time"))
    dow = "1-5" if m.group("which").startswith("week") and "end" not in m.group("which") else "0,6"
    return "cron", f"{mi} {h} * * {dow}"


@_rule(rf"\b(?:every|each|on)\s+(?P<days>{_WD}(?:\s*(?:,|and|&)?\s*{_WD})*)(?:\s+(?P<part>morning|afternoon|evening|night))?"
       rf"(?:\s+(?:at\s+)?{_TIME})?")
def _r_days(m, now):
    if m.group(0).startswith("on ") and not m.group("days").split()[0].endswith("days"):
        raise _NotThisRule                                    # "on friday" (once) is handled below
    part = m.group("part")
    h, mi = parse_time(m.group("time"), (_PART_HOUR.get(part, 9), 0), part)
    days = ",".join(str(d) for d in _dow_list(m.group("days")))
    return "cron", f"{mi} {h} * * {days}"


@_rule(rf"\b(?:at\s+{_TIME}\s+)?(?:every\s+day|each\s+day|daily(?!\s+briefing)|every\s+(?P<part>morning|afternoon|evening|night))\b"
       rf"(?:\s+(?:at\s+)?(?P<time2>\d{{1,2}}(?:[:.]\d{{2}})?\s*(?:am|pm)?|noon|midday|midnight))?")
def _r_daily(m, now):
    part = m.group("part")
    tok = m.group("time") or m.group("time2")
    h, mi = parse_time(tok, (_PART_HOUR.get(part, 9), 0), part)
    return "cron", f"{mi} {h} * * *"


@_rule(rf"\b(?:every\s+week|weekly)\b(?:\s+(?:at\s+)?{_TIME})?")
def _r_weekly(m, now):
    h, mi = parse_time(m.group("time"))
    return "cron", f"{mi} {h} * * 1"


@_rule(rf"\b(?:every\s+month|monthly)\b(?:\s+on\s+the\s+(?P<dom>\d{{1,2}})(?:st|nd|rd|th)?)?(?:\s+(?:at\s+)?{_TIME})?")
def _r_monthly(m, now):
    h, mi = parse_time(m.group("time"))
    dom = int(m.group("dom") or 1)
    if not 1 <= dom <= 31:
        raise PhraseError("no such day of the month")
    return "cron", f"{mi} {h} {dom} * *"


@_rule(rf"\bin\s+{_N}\s+{_U}")
def _r_in(m, now):
    secs = _num(m.group("n")) * _UNIT_SECONDS[m.group("unit")[0]]
    return "once", _iso(now + timedelta(seconds=max(60, secs)))


@_rule(rf"\b(?:(?P<day>today|tonight|tomorrow)(?:\s+(?P<part>morning|afternoon|evening|night))?(?:\s+(?:at\s+)?{_TIME})?"
       rf"|at\s+(?P<time2>\d{{1,2}}(?:[:.]\d{{2}})?\s*(?:am|pm)?|noon|midday|midnight)\s+(?P<day2>today|tonight|tomorrow))")
def _r_day(m, now):
    day = m.group("day") or m.group("day2")
    part = m.group("part") or ("tonight" if day == "tonight" else None)
    h, mi = parse_time(m.group("time") or m.group("time2"), (_PART_HOUR.get(part or "", 9), 0), part)
    base = now + timedelta(days=1) if day == "tomorrow" else now
    when = base.replace(hour=h, minute=mi, second=0, microsecond=0)
    if when <= now:
        raise PhraseError("that time has already passed today")
    return "once", _iso(when)


@_rule(rf"\bon\s+(?P<days>{_WD})(?:\s+(?:at\s+)?{_TIME})?")
def _r_on_day(m, now):
    h, mi = parse_time(m.group("time"))
    target = _dow_list(m.group("days"))[0]
    for add in range(0, 8):
        d = now + timedelta(days=add)
        if (d.weekday() + 1) % 7 == target:
            when = d.replace(hour=h, minute=mi, second=0, microsecond=0)
            if when > now:
                return "once", _iso(when)
    raise PhraseError("couldn't place that day")


@_rule(rf"\bat\s+{_TIME}")
def _r_at(m, now):
    h, mi = parse_time(m.group("time"))
    when = now.replace(hour=h, minute=mi, second=0, microsecond=0)
    if when <= now:
        when += timedelta(days=1)
    return "once", _iso(when)


class _NotThisRule(Exception):
    pass


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M")


def parse_when(text: str, now: datetime | None = None) -> tuple[str, str, tuple[int, int]]:
    """Find the schedule phrase in ``text``. Returns (kind, spec, (start, end)) over the normalized text.

    Raises PhraseError when there is no schedule phrase or it is invalid."""
    now = now or datetime.now()
    t = _normalize(text)
    for rx, build in _RULES:
        for m in rx.finditer(t):
            try:
                kind, spec = build(m, now)
            except _NotThisRule:
                continue
            except CronError as e:
                raise PhraseError(str(e)) from e
            return kind, spec, m.span()
    raise PhraseError("I couldn't find when to run it. Try 'every day at 8am' or 'tomorrow at 6pm'.")


_LEAD = re.compile(r"^(?:(?:please|hey flexie|flexie|can you|could you|schedule|automate|(?:a\s+)?(?:task|job)\s+to|"
                   r"to|and|then|,)\s+)+")
_TRAIL = re.compile(r"(?:\s+(?:and|then|to|please|for me|,))+$")


def parse_schedule_command(text: str, now: datetime | None = None) -> tuple[str, str, str]:
    """'schedule check the weather every day at 8am' -> ('check the weather', 'cron', '0 8 * * *')."""
    kind, spec, (a, b) = parse_when(text, now)
    t = _normalize(text)
    prompt = (t[:a] + " " + t[b:]).strip(" ,.")
    prompt = re.sub(r"\s+", " ", prompt)
    prompt = _LEAD.sub("", prompt + " ").strip()
    prompt = _TRAIL.sub("", prompt).strip(" ,.")
    if not prompt:
        raise PhraseError("What should I run? Say, for example, schedule check the weather every day at 8am.")
    return prompt, kind, spec


# ========================================================================================================= model
@dataclass
class ScheduledTask:
    id: str
    prompt: str
    kind: str                            # cron | interval | once
    spec: str                            # "0 8 * * *" | "1800" | "2026-12-09T18:00"
    next_run: Optional[float] = None     # epoch seconds; None = finished / never
    enabled: bool = True
    last_run: Optional[float] = None
    last_result: str = ""
    created: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ScheduledTask":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


def compute_next(kind: str, spec: str, after: float) -> Optional[float]:
    """Next run strictly after ``after`` (epoch). None for a once-task whose time has passed."""
    if kind == "interval":
        return after + max(MIN_INTERVAL, int(float(spec)))
    if kind == "cron":
        return next_cron(spec, datetime.fromtimestamp(after)).timestamp()
    if kind == "once":
        ts = datetime.strptime(spec, "%Y-%m-%dT%H:%M").timestamp()
        return ts if ts > after else None
    raise ValueError(f"unknown kind {kind!r}")


def describe(task: ScheduledTask) -> str:
    """Short spoken form: 'every day at 08:00', 'every 30 minutes', 'once on Wed 9 Dec at 18:00'."""
    if task.kind == "interval":
        s = int(float(task.spec))
        if s % 3600 == 0:
            n = s // 3600
            return "every hour" if n == 1 else f"every {n} hours"
        n = s // 60
        return "every minute" if n == 1 else f"every {n} minutes"
    if task.kind == "once":
        try:
            d = datetime.strptime(task.spec, "%Y-%m-%dT%H:%M")
            return "once on " + d.strftime("%a %d %b at %H:%M")
        except ValueError:
            return "once"
    f = task.spec.split()
    if len(f) == 5 and f[0].isdigit() and f[1].isdigit() and f[2] == "*" and f[3] == "*":
        at = f"{int(f[1]):02d}:{int(f[0]):02d}"
        names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
        if f[4] == "*":
            return f"every day at {at}"
        if f[4] == "1-5":
            return f"every weekday at {at}"
        if f[4] == "0,6":
            return f"every weekend day at {at}"
        try:
            days = [names[int(x) % 7] for x in f[4].split(",")]
            return f"every {' and '.join(days)} at {at}"
        except ValueError:
            pass
    return f"on cron {task.spec}"


# ========================================================================================================= store
def _default_path() -> str:
    from utils.paths import data_file
    return data_file("flexie_schedule.json")


class ScheduleStore:
    """JSON file with an atomic write. ``path=None`` under pytest = memory only (the real file is never touched)."""

    def __init__(self, path: str | None = None):
        if path is None and os.environ.get("PYTEST_CURRENT_TEST"):
            self.path = None
        else:
            self.path = path or _default_path()

    def load(self) -> tuple[list[ScheduledTask], int]:
        if not self.path or not os.path.exists(self.path):
            return [], 1
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            tasks = [ScheduledTask.from_dict(d) for d in data.get("tasks", []) if d.get("kind") in KINDS]
            return tasks, int(data.get("next_id", len(tasks) + 1))
        except Exception as e:  # noqa: BLE001  a corrupt file must not stop Flexie
            logger.warning("schedule store unreadable (%s); starting empty", e)
            return [], 1

    def save(self, tasks: list[ScheduledTask], next_id: int) -> None:
        if not self.path:
            return
        payload = {"version": 1, "next_id": next_id, "tasks": [t.to_dict() for t in tasks]}
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".flexie_schedule_", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


# ===================================================================================================== scheduler
_POWER = re.compile(r"\b(?:shut\s*down|shutdown|restart|reboot|log\s*off|sign\s*out|hibernate|format)\b", re.I)


def _default_danger(prompt: str) -> bool:
    if _POWER.search(prompt or ""):
        return True
    try:
        from core.danger_gate import DangerGate
        return bool(DangerGate().detect(prompt))
    except Exception as e:  # noqa: BLE001  if the gate can't load, fail CLOSED: nothing unattended
        logger.warning("DangerGate unavailable (%s); treating scheduled prompt as risky", e)
        return True


class Scheduler:
    def __init__(self, store: ScheduleStore | None = None, *, clock: Callable[[], float] = time.time,
                 is_dangerous: Callable[[str], bool] = _default_danger):
        self.store = store or ScheduleStore()
        self.clock = clock
        self.is_dangerous = is_dangerous
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._submit: Callable[[str], None] | None = None
        self.tasks, self._next_id = self.store.load()

    # -------------------------------------------------------------------------------- crud
    def _save(self) -> None:
        try:
            with self._lock:
                self.store.save(self.tasks, self._next_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("schedule save failed: %s", e)

    def add(self, prompt: str, kind: str, spec: str) -> ScheduledTask:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("empty prompt")
        nxt = compute_next(kind, spec, self.clock())
        if nxt is None:
            raise PhraseError("that time has already passed")
        with self._lock:
            task = ScheduledTask(id=str(self._next_id), prompt=prompt, kind=kind, spec=spec, next_run=nxt,
                                 created=self.clock())
            self._next_id += 1
            self.tasks.append(task)
        self._save()
        self._wake.set()
        logger.info("scheduled #%s %r %s %s", task.id, prompt, kind, spec)
        return task

    def add_from_text(self, text: str) -> ScheduledTask:
        prompt, kind, spec = parse_schedule_command(text, datetime.fromtimestamp(self.clock()))
        return self.add(prompt, kind, spec)

    def active(self) -> list[ScheduledTask]:
        with self._lock:
            return [t for t in self.tasks if t.enabled and t.next_run is not None]

    def get(self, ref: str | int) -> ScheduledTask | None:
        """By id ("3"), or by 1-based position in the spoken list when no id matches."""
        ref = str(ref).strip()
        with self._lock:
            for t in self.tasks:
                if t.id == ref:
                    return t
            if ref.isdigit():
                act = self.active()
                i = int(ref) - 1
                if 0 <= i < len(act):
                    return act[i]
        return None

    def cancel(self, ref: str | int) -> ScheduledTask | None:
        with self._lock:
            t = self.get(ref)
            if t is None:
                return None
            self.tasks.remove(t)
        self._save()
        self._wake.set()
        return t

    # -------------------------------------------------------------------------------- run
    def run_due(self, now: float | None = None) -> list[tuple[ScheduledTask, str]]:
        """Fire (or skip) each due task once, then move its next_run past ``now``. Returns [(task, outcome)].

        outcome: "submitted" | "skipped: needs your confirmation" | "missed while Flexie was closed" | "error: ..."
        """
        now = self.clock() if now is None else now
        fired: list[tuple[ScheduledTask, str]] = []
        with self._lock:
            due = [t for t in self.tasks if t.enabled and t.next_run is not None and t.next_run <= now]
            for t in due:
                late = now - t.next_run
                if t.kind in ("cron", "once") and late > MISSED_GRACE:
                    outcome = "missed while Flexie was closed"
                elif self.is_dangerous(t.prompt):
                    outcome = "skipped: needs your confirmation"
                    logger.warning("scheduled #%s %r not run: risky command needs the user", t.id, t.prompt)
                else:
                    outcome = "submitted"
                    if self._submit is not None:
                        try:
                            self._submit(t.prompt)
                        except Exception as e:  # noqa: BLE001
                            outcome = f"error: {type(e).__name__}: {e}"[:200]
                if outcome == "submitted" or outcome.startswith("error"):
                    t.last_run = now
                t.last_result = outcome
                # Next run is computed from NOW, not from the missed slot: one catch-up at most, never a burst.
                try:
                    t.next_run = compute_next(t.kind, t.spec, now)
                except Exception as e:  # noqa: BLE001
                    logger.warning("task #%s has a bad spec (%s); disabling", t.id, e)
                    t.next_run = None
                if t.next_run is None:
                    t.enabled = False
                fired.append((t, outcome))
        if fired:
            self._save()
        return fired

    def seconds_until_next(self, now: float | None = None) -> float:
        now = self.clock() if now is None else now
        times = [t.next_run for t in self.active()]
        if not times:
            return MAX_SLEEP
        return max(0.0, min(MAX_SLEEP, min(times) - now))

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_due()
            except Exception as e:  # noqa: BLE001
                logger.error("scheduler tick failed: %s", e)
            self._wake.wait(timeout=max(0.5, self.seconds_until_next()))
            self._wake.clear()

    def start(self, submit_fn: Callable[[str], None]) -> "Scheduler":
        """Begin the background thread. ``submit_fn(prompt)`` queues a command (e.g. ``orch.cmd_queue.put``)."""
        self._submit = submit_fn
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="flexie-scheduler")
        self._thread.start()
        logger.info("scheduler started with %d active task(s)", len(self.active()))
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


# ======================================================================================================= singleton
_instance: Scheduler | None = None
_instance_lock = threading.Lock()


def get_scheduler() -> Scheduler:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Scheduler()
        return _instance


def start(submit_fn: Callable[[str], None]) -> Scheduler:
    """Orchestrator hook: ``core.scheduler.start(self.cmd_queue.put)``."""
    return get_scheduler().start(submit_fn)
