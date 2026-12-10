"""Voice routines: a named list of commands run one after another.

    "create a routine called work mode: open vscode, play lofi music, set volume to 30"   -> routine_create
    "add mute notifications to work mode" / "add <step> to routine <name>"                -> routine_add_step
    "run work mode" / "start my work mode routine" / "run routine work mode"              -> routine_run
    "list my routines" / "what routines do I have"                                        -> routine_list
    "show work mode" / "what's in my work mode routine"                                   -> routine_show
    "delete routine work mode"                                                            -> routine_delete
    "run work mode every weekday at 9"                                                    -> routine_schedule

Storage: data_file('flexie_routines.json'). The controller's voice macros (macros.json, or its two defaults) are shown
and run as read-only built-in routines; the controller still answers their exact names itself.

Each step is put on orch.cmd_queue as core.queue_item.tagged(step, "macro") and waited for, in order, on a background
thread, so a step can never answer an open question ("yes", "send it") and the controller refuses any step that would
need the user's approval. "wait 5 seconds" steps just pause. Failures are reported at the end
("2 of 3 steps ran; 'play lofi' failed").

Safety: when a routine is created (or a step added), a step that core.danger_gate.DangerGate flags, a power action
(shutdown, restart, log off...) or a step that starts another routine is NOT saved, and the user is told why.

Scheduled runs go through core.scheduler with the prompt "run routine <name>".

A routine is a
named, persisted list of steps, validated when it is built and run step by step with a per-step outcome.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

from core.feature_registry import register

logger = logging.getLogger("Flexie.Routines")

FILE_NAME = "flexie_routines.json"
MAX_STEPS = 20
MAX_WAIT_SECONDS = 300
STEP_TIMEOUT = 120.0
DEFAULT_MACROS = {"start coding mode": ["open vscode", "open browser"], "research mode": ["open browser", "new tab"]}

# ------------------------------------------------------------------------------------------------------ storage
_lock = threading.RLock()
_override_path: str | None = None
_mem: dict = {}                                   # used under pytest when no path is set: tests never touch real data
_cache: dict = {"mtime": None, "data": {}}
_macro_cache: dict = {}


def set_store_path(path: str | None) -> None:
    """Point the store at another file (tests). None = the default data file."""
    global _override_path
    with _lock:
        _override_path = path
        _cache.update(mtime=None, data={})
        _mem.clear()


def _enabled() -> bool:
    return _override_path is not None or "PYTEST_CURRENT_TEST" not in os.environ


def _path() -> str:
    if _override_path:
        return _override_path
    from utils.paths import data_file
    return data_file(FILE_NAME)


def load() -> dict[str, list[str]]:
    """{name: [steps]} of the user's routines."""
    with _lock:
        if not _enabled():
            return {k: list(v) for k, v in _mem.items()}
        p = _path()
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            return {}
        if _cache["mtime"] == mtime:
            return {k: list(v) for k, v in _cache["data"].items()}
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:  # noqa: BLE001
            logger.warning("could not read %s: %s", p, e)
            return {}
        items = raw.get("routines", raw) if isinstance(raw, dict) else {}
        data: dict[str, list[str]] = {}
        for name, val in (items or {}).items():
            steps = val.get("steps") if isinstance(val, dict) else val
            if isinstance(steps, list):
                data[_norm(name)] = [str(s) for s in steps if str(s).strip()]
        _cache.update(mtime=mtime, data=data)
        return {k: list(v) for k, v in data.items()}


def save(routines: dict[str, list[str]]) -> bool:
    with _lock:
        if not _enabled():
            _mem.clear()
            _mem.update({k: list(v) for k, v in routines.items()})
            return True
        p = _path()
        payload = {"version": 1, "routines": {k: {"steps": list(v)} for k, v in sorted(routines.items())}}
        tmp = f"{p}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp, p)
            _cache.update(mtime=os.path.getmtime(p), data={k: list(v) for k, v in routines.items()})
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("could not save routines: %s", e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False


def builtin_routines(orch=None) -> dict[str, list[str]]:
    """The controller's voice macros (read-only). Same source as Controller._load_macros."""
    macros = getattr(getattr(orch, "controller", None), "macros", None)
    if not isinstance(macros, dict):
        macros = None
        if "PYTEST_CURRENT_TEST" not in os.environ:
            try:
                mtime = os.path.getmtime("macros.json") if os.path.exists("macros.json") else None
                if mtime is not None and _macro_cache.get("mtime") == mtime:
                    macros = _macro_cache.get("data")
                elif mtime is not None:
                    with open("macros.json", encoding="utf-8") as f:
                        loaded = json.load(f)
                    macros = loaded if isinstance(loaded, dict) else None
                    _macro_cache.update(mtime=mtime, data=macros)
            except Exception as e:  # noqa: BLE001
                logger.debug("macros.json unreadable: %s", e)
        macros = macros if macros is not None else DEFAULT_MACROS
    out = {}
    for k, v in macros.items():
        if isinstance(v, list):
            out[_norm(k)] = [str(s) for s in v]
    return out


def all_routines(orch=None) -> dict[str, tuple[list[str], bool]]:
    """{name: (steps, is_builtin)}; a user routine with a built-in's name wins."""
    out = {k: (v, True) for k, v in builtin_routines(orch).items()}
    out.update({k: (v, False) for k, v in load().items()})
    return out


# ------------------------------------------------------------------------------------------------------ parsing
def _norm(name: str) -> str:
    n = re.sub(r"[\"'`.!?]+", "", str(name or "").lower())
    n = re.sub(r"[-_]+", " ", n)
    n = re.sub(r"\s+", " ", n).strip(" ,:;")
    n = re.sub(r"^(?:my|the|a|an)\s+", "", n)
    n = re.sub(r"\s+routine$", "", n).strip()
    n = re.sub(r"^routine\s+(?:called\s+|named\s+)?", "", n).strip()
    return n


_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "few": 3, "couple of": 2}
_WAIT = re.compile(r"^(?:wait|pause|sleep|hold)\s+(?:for\s+)?(?P<n>\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|"
                   r"eight|nine|ten|fifteen|twenty|thirty|few|couple\s+of)\s*(?P<u>seconds?|secs?|s|minutes?|mins?|m)\s*$",
                   re.I)
_STEP_SPLIT = re.compile(r"\s*(?:[,;\n]+|\s(?:and\s+)?then\s|\safter\s+that\s)\s*", re.I)


def wait_seconds(step: str) -> float | None:
    m = _WAIT.match(" ".join(str(step or "").split()))
    if not m:
        return None
    raw = re.sub(r"\s+", " ", m.group("n").lower())
    n = float(_WORDNUM.get(raw, raw)) if raw in _WORDNUM else float(raw)
    secs = n * 60 if m.group("u").lower().startswith("m") else n
    return max(0.0, min(float(MAX_WAIT_SECONDS), secs))


def split_steps(text: str) -> list[str]:
    out = []
    for part in _STEP_SPLIT.split(text or ""):
        p = re.sub(r"^(?:and|then|also)\s+", "", part.strip(" .,;:"), flags=re.I).strip(" .,;:")
        if not p:
            continue
        secs = wait_seconds(p)
        out.append(f"wait {int(secs) if secs == int(secs) else secs} seconds" if secs is not None else p)
    return out


_POWER = re.compile(r"\b(?:shut\s*down|shutdown|restart|reboot|log\s*off|log\s*out|sign\s*out|hibernate|power\s*off|"
                    r"turn\s+off\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|system)|sleep\s+(?:the\s+|my\s+)?"
                    r"(?:pc|computer|laptop|system)|format)\b", re.I)


def unsafe_reason(step: str) -> str | None:
    """Why ``step`` may not be saved in a routine, or None when it is fine."""
    if wait_seconds(step) is not None:
        return None
    if _POWER.search(step):
        return "it's a power action"
    try:
        from core.danger_gate import DangerGate
        if DangerGate().detect(step):
            return "it deletes, sends, buys or changes something that can't be undone"
    except Exception as e:  # noqa: BLE001  fail closed
        logger.warning("DangerGate unavailable (%s); refusing step %r", e, step)
        return "I couldn't check that it is safe"
    if _RUN_STATIC.match(step.lower()) or _RUN_KNOWN.search(step.lower()):
        return "a routine can't start another routine"
    return None


def _strip_lead(command: str) -> str:
    try:
        from utils.voice_parse import strip_wake
        text = strip_wake(command)
    except Exception:  # noqa: BLE001
        text = command or ""
    text = " ".join(str(text).split()).strip()
    return re.sub(r"^(?:(?:please|ok|okay|hey|flexie|flexi)\W*\s+)+", "", text, flags=re.I)


_CREATE_A = re.compile(r"^(?:create|make|build|set\s*up|save|add|new)\s+(?:me\s+)?(?:(?:a|an|new|the)\s+)*routine\s+"
                       r"(?:called\s+|named\s+)?(?P<rest>.+)$", re.I)
_CREATE_B = re.compile(r"^(?:create|make|build|set\s*up|save)\s+(?:me\s+)?(?:(?:a|an|new|the|my)\s+)*(?P<name>.+?)\s+"
                       r"routine\b\s*(?P<rest>.*)$", re.I)
_SEP = re.compile(r"\s*(?:\bwith\s+(?:the\s+)?steps?\b|\bthat\s+(?:will\s+)?(?:does|do|runs?)\b|"
                  r"\bwhich\s+(?:does|runs?)\b|\bto\b)\s*", re.I)


def parse_create(command: str) -> tuple[str, list[str]]:
    text = _strip_lead(command)
    m = _CREATE_A.match(text)
    if m:
        rest = m.group("rest")
        if ":" in rest:
            name, steps = rest.split(":", 1)
        else:
            s = _SEP.search(rest)
            name, steps = (rest[:s.start()], rest[s.end():]) if s else (rest, "")
        return _norm(name), split_steps(steps)
    m = _CREATE_B.match(text)
    if m:
        rest = m.group("rest").strip()
        rest = re.sub(r"^(?::|with\s+(?:the\s+)?steps?\b|that\s+(?:will\s+)?(?:does|do|runs?)\b|to\b)\s*", "", rest,
                      flags=re.I)
        return _norm(m.group("name")), split_steps(rest)
    return "", []


def _known_name_in(text: str, names) -> str | None:
    """Longest known routine name that equals ``text`` after normalising."""
    n = _norm(text)
    return n if n in names else None


# ------------------------------------------------------------------------------------------------------ routing
_P = r"^\s*(?:(?:please|hey|ok|okay|flexie|flexi)\W*\s+)*"
_VERB = r"(?:run|start|launch|begin|do|execute|activate|trigger|kick\s+off)"
_SCHED_WORDS = r"\b(?:every|each|daily|weekdays?|weekends?|hourly|tomorrow|tonight|mornings?|evenings?)\b"
_NO_SCHED = rf"(?!.*{_SCHED_WORDS})"
_RUN_STATIC = re.compile(_P + _NO_SCHED + _VERB + r"\s+(?:my\s+|the\s+)?(?:routine\s+\S.*|\S.*?\s+routine)\s*[.!]*$", re.I)


class _KnownNames:
    """A pattern stand-in whose ``search`` matches only the names of routines that exist right now.

    ``template`` holds ``{names}`` where the alternation of known names goes. Never raises."""

    def __init__(self, template: str):
        self.template = template
        self._compiled: dict = {}
        self.pattern = template

    def search(self, text: str):
        try:
            names = tuple(sorted(all_routines().keys(), key=len, reverse=True))
            if not names:
                return None
            rx = self._compiled.get(names)
            if rx is None:
                alt = "|".join(r"\s+".join(re.escape(w) for w in n.split()) for n in names if n)
                rx = re.compile(self.template.replace("{names}", f"(?:{alt})"), re.I)
                self._compiled = {names: rx}
            return rx.search(text or "")
        except Exception:  # noqa: BLE001
            return None


_RUN_KNOWN = _KnownNames(_P + _NO_SCHED + _VERB + r"\s+(?:my\s+|the\s+)?{names}(?:\s+routine)?\s*[.!]*$")


# ------------------------------------------------------------------------------------------------------ handlers
def _say(orch, text: str) -> None:
    try:
        orch.speak(text)
    except Exception as e:  # noqa: BLE001
        logger.debug("speak failed: %s", e)


def _steps_text(steps: list[str]) -> str:
    return ", ".join(steps)


def _check_steps(steps: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    ok, refused = [], []
    for s in steps:
        why = unsafe_reason(s)
        if why:
            refused.append((s, why))
        else:
            ok.append(s)
    return ok, refused


def _refused_text(refused: list[tuple[str, str]]) -> str:
    if not refused:
        return ""
    parts = "; ".join(f"'{s}', because {why}" for s, why in refused)
    return (f" I left out {parts}. Routine steps run without asking you, so risky steps are never saved; "
            "run those yourself when you need them.")


def handle_create(orch, command: str) -> bool:
    name, steps = parse_create(command)
    if not name:
        _say(orch, "What should the routine be called? Say, for example, "
                   "'create a routine called work mode: open vscode, play lofi music'.")
        return True
    ok, refused = _check_steps(steps)
    ok = ok[:MAX_STEPS]
    routines = load()
    existed = name in routines
    routines[name] = ok
    if not save(routines):
        _say(orch, "Sorry, I couldn't save that routine.")
        return True
    if ok:
        msg = (f"{'Updated' if existed else 'Saved'} routine '{name}' with {len(ok)} step{'s' if len(ok) != 1 else ''}: "
               f"{_steps_text(ok)}. Say 'run {name}' to start it.")
    else:
        msg = f"Created routine '{name}' with no steps yet. Add one with 'add open vscode to {name}'."
    msg += _refused_text(refused)
    if ok and not refused:
        msg += " Steps run without asking you, so anything that needs your OK is skipped."
    _say(orch, msg)
    return True


def handle_add_step(orch, command: str) -> bool:
    text = _strip_lead(command)
    m = re.match(r"^add\s+(?:a\s+|the\s+)?(?:step\s+)?(?P<body>.+)$", text, re.I)
    body = m.group("body") if m else text
    names = all_routines(orch)
    positions = [mm.start() for mm in re.finditer(r"\s+to\s+", body, re.I)]
    step = name = ""
    for pos in reversed(positions):                       # "set volume to 30 to work mode": try the last " to " first
        tail = re.sub(r"^\s+to\s+", "", body[pos:], flags=re.I)
        cand = _norm(tail)
        if cand in names:
            step, name = body[:pos], cand
            break
    if not name and positions:
        step, name = body[:positions[-1]], _norm(re.sub(r"^\s+to\s+", "", body[positions[-1]:], flags=re.I))
    step = step.strip(" .,")
    if not name or not step:
        _say(orch, "Say it like 'add open spotify to work mode'.")
        return True
    if name not in names:
        _say(orch, f"I don't have a routine called '{name}'. Say 'list my routines' to hear them.")
        return True
    if names[name][1] and name not in load():
        _say(orch, f"'{name}' is a built-in macro from macros.json, so I can't change it here. "
                   f"Create your own routine instead.")
        return True
    new_steps = split_steps(step)
    ok, refused = _check_steps(new_steps)
    routines = load()
    current = routines.get(name, [])
    room = max(0, MAX_STEPS - len(current))
    routines[name] = current + ok[:room]
    if ok and not save(routines):
        _say(orch, "Sorry, I couldn't save that.")
        return True
    if ok:
        msg = f"Added {_steps_text(ok[:room])} to '{name}'. It now has {len(routines[name])} steps."
    else:
        msg = f"I didn't change '{name}'."
    _say(orch, msg + _refused_text(refused))
    return True


def _name_from_run(command: str) -> str:
    text = _strip_lead(command).lower()
    m = re.match(_VERB + r"\s+(?:my\s+|the\s+)?(?:routine\s+(?:called\s+|named\s+)?)?(?P<name>.+?)(?:\s+routine)?\s*[.!]*$",
                 text, re.I)
    return _norm(m.group("name")) if m else ""


def run_steps(orch, name: str, steps: list[str], *, sleep=time.sleep, timeout: float = STEP_TIMEOUT) -> str:
    """Run ``steps`` in order through the command queue and return the spoken result. Blocks; call off the worker."""
    from core.queue_item import tagged
    real = [s for s in steps if wait_seconds(s) is None]
    ran, failed, stopped = 0, [], False
    stop_event = getattr(orch, "stop_event", None)
    for step in steps:
        secs = wait_seconds(step)
        if secs is not None:
            if stop_event is not None and hasattr(stop_event, "wait"):
                if stop_event.wait(secs):
                    stopped = True
                    break
            else:
                sleep(secs)
            continue
        done, holder = threading.Event(), []
        try:
            orch.cmd_queue.put((tagged(step, "macro"), done, holder))
        except Exception as e:  # noqa: BLE001
            failed.append((step, str(e)))
            continue
        if not done.wait(timeout):
            failed.append((step, "timed out"))
            continue
        res = holder[0] if holder else None
        if res is None or bool(getattr(res, "success", res)):
            ran += 1
            continue
        why = str(getattr(res, "message", "") or "failed")
        if why == "interrupted":
            stopped = True
            break
        failed.append((step, why))
    total = len(real)
    if stopped:
        return f"Stopped routine '{name}' after {ran} of {total} steps."
    if not failed:
        return f"Routine '{name}' done: {'the step' if total == 1 else f'all {total} steps'} ran."
    bits = []
    for step, why in failed:
        if why == "blocked":
            bits.append(f"'{step}' was skipped because it needs your OK")
        elif why == "timed out":
            bits.append(f"'{step}' timed out")
        else:
            bits.append(f"'{step}' failed")
    return f"Routine '{name}': {ran} of {total} steps ran; " + "; ".join(bits) + "."


def handle_run(orch, command: str, *, background: bool = True) -> bool:
    name = _name_from_run(command)
    routines = all_routines(orch)
    if name not in routines:
        _say(orch, f"I don't have a routine called '{name}'. Say 'list my routines' to hear them." if name else
             "Which routine? Say 'list my routines' to hear them.")
        return True
    steps = list(routines[name][0])
    if not steps:
        _say(orch, f"Routine '{name}' has no steps yet. Add one with 'add open vscode to {name}'.")
        return True
    n = len([s for s in steps if wait_seconds(s) is None])
    _say(orch, f"Running {name}: {n} step{'s' if n != 1 else ''}.")

    def _go():
        try:
            _say(orch, run_steps(orch, name, steps))
        except Exception as e:  # noqa: BLE001
            logger.exception("routine %s failed", name)
            _say(orch, f"Routine '{name}' stopped: {str(e)[:100]}")

    if background:
        threading.Thread(target=_go, daemon=True, name=f"flexie-routine-{name[:20]}").start()
    else:
        _go()
    return True


def handle_list(orch, command: str) -> bool:
    user = load()
    builtin = {k: v for k, v in builtin_routines(orch).items() if k not in user}
    if not user and not builtin:
        _say(orch, "You have no routines yet. Say 'create a routine called work mode: open vscode, play lofi music'.")
        return True
    parts = []
    if user:
        parts.append(f"You have {len(user)} routine{'s' if len(user) != 1 else ''}: "
                     + ", ".join(f"{k} ({len(v)} step{'s' if len(v) != 1 else ''})" for k, v in sorted(user.items())) + ".")
    else:
        parts.append("You haven't made any routines yet.")
    if builtin:
        parts.append("Built-in: " + ", ".join(sorted(builtin)) + ".")
    _say(orch, " ".join(parts))
    return True


def handle_show(orch, command: str) -> bool:
    text = _strip_lead(command).lower()
    m = re.match(r"(?:show|describe|read|tell\s+me|what(?:'s|s|\s+is)\s+in|what\s+does|what\s+is)\s+(?:me\s+)?"
                 r"(?:about\s+)?(?P<name>.+?)(?:\s+do)?\s*\??$", text, re.I)
    name = _norm(m.group("name")) if m else ""
    routines = all_routines(orch)
    if name not in routines:
        _say(orch, f"I don't have a routine called '{name}'. Say 'list my routines' to hear them.")
        return True
    steps, builtin = routines[name]
    if not steps:
        _say(orch, f"Routine '{name}' has no steps yet.")
        return True
    listed = ", ".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    _say(orch, f"{'Built-in routine' if builtin else 'Routine'} '{name}' has {len(steps)} "
               f"step{'s' if len(steps) != 1 else ''}: {listed}.")
    return True


def _schedule_prompt(name: str) -> str:
    return f"run routine {name}"


def handle_delete(orch, command: str, scheduler=None) -> bool:
    text = _strip_lead(command).lower()
    m = re.match(r"(?:delete|remove|erase|forget)\s+(?P<name>.+?)\s*[.!]*$", text, re.I)
    name = _norm(m.group("name")) if m else ""
    user = load()
    if name not in user:
        if name in builtin_routines(orch):
            _say(orch, f"'{name}' is a built-in macro from macros.json, so I can't delete it here.")
        else:
            _say(orch, f"I don't have a routine called '{name}'.")
        return True
    del user[name]
    if not save(user):
        _say(orch, "Sorry, I couldn't delete that routine.")
        return True
    cancelled = 0
    try:
        from core import scheduler as sched_mod
        s = scheduler or sched_mod.get_scheduler()
        for t in list(s.active()):
            if t.prompt.strip().lower() == _schedule_prompt(name):
                s.cancel(t.id)
                cancelled += 1
    except Exception as e:  # noqa: BLE001
        logger.debug("could not cancel schedules for %s: %s", name, e)
    _say(orch, f"Deleted routine '{name}'." + (" Its schedule is cancelled too." if cancelled else ""))
    return True


def handle_schedule(orch, command: str, scheduler=None) -> bool:
    from core import scheduler as sched_mod
    text = _strip_lead(command).lower()
    try:
        kind, spec, (a, b) = sched_mod.parse_when(text)
    except sched_mod.PhraseError as e:
        _say(orch, f"I couldn't tell when to run it. {e}")
        return True
    norm = sched_mod._normalize(text)
    rest = re.sub(r"\s+", " ", (norm[:a] + " " + norm[b:])).strip(" ,.")
    rest = re.sub(r"^(?:schedule|" + _VERB + r")\s+", "", rest, flags=re.I)
    rest = re.sub(r"\s+(?:on|at|for)$", "", rest)
    name = _norm(rest)
    routines = all_routines(orch)
    if name not in routines:
        hits = [n for n in sorted(routines, key=len, reverse=True) if re.search(rf"\b{re.escape(n)}\b", rest)]
        name = hits[0] if hits else name
    if name not in routines:
        _say(orch, f"I don't have a routine called '{name}'. Create it first.")
        return True
    s = scheduler or sched_mod.get_scheduler()
    try:
        task = s.add(_schedule_prompt(name), kind, spec)
    except Exception as e:  # noqa: BLE001
        _say(orch, f"I couldn't schedule that: {e}")
        return True
    try:
        when_text = sched_mod.describe(task)
    except Exception:  # noqa: BLE001
        when_text = f"{kind} {spec}"
    _say(orch, f"Done. I'll run '{name}' {when_text}. Say 'list my schedules' to see it or 'cancel schedule' to stop it.")
    return True


# ------------------------------------------------------------------------------------------------------ registration
register(
    "routine_create", handle_create,
    patterns=[
        (_P + r"(?:create|make|build|set\s*up|save|add|new)\s+(?:me\s+)?(?:(?:a|an|new|the)\s+)*routine\b(?!s)", 0.97),
        (_P + r"(?:create|make|build|set\s*up)\s+(?:me\s+)?(?:(?:a|an|new|the|my)\s+)*[\w' -]{1,40}?\s+routine\b(?!s)",
         0.97),
    ],
    summary="create a named voice routine: a list of commands run in order (risky steps are refused)",
    effect="write", online=False, example="create a routine called work mode: open vscode, play lofi music")

register(
    "routine_add_step", handle_add_step,
    patterns=[
        (_P + r"add\s+(?:a\s+)?(?:step\s+)?\S.*?\s+to\s+(?:the\s+|my\s+)?(?:routine\s+\S.*|\S.*?\s+routine)\s*$", 0.96),
        (_KnownNames(_P + r"add\s+(?:a\s+)?(?:step\s+)?\S.*?\s+to\s+(?:the\s+|my\s+)?{names}(?:\s+routine)?\s*$"), 0.97),
    ],
    summary="add a step to one of your routines", effect="write", online=False,
    example="add mute notifications to routine work mode")

register(
    "routine_run", handle_run,
    patterns=[(_RUN_STATIC, 0.96), (_RUN_KNOWN, 0.97)],
    summary="run one of your routines (its steps run in order; steps needing approval are skipped)",
    effect="write", online=False, example="run routine work mode")

register(
    "routine_list", handle_list,
    patterns=[
        (_P + r"(?:list|show|tell|read|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?(?:saved\s+)?routines\b",
         0.97),
        (_P + r"what\s+routines\s+(?:do\s+i\s+have|are\s+there|have\s+i\s+(?:got|saved|made))", 0.97),
    ],
    summary="list your routines", effect="read", online=False, example="list my routines")

register(
    "routine_show", handle_show,
    patterns=[
        (_P + r"(?:show|describe|read|what(?:'s|s|\s+is)\s+in|what\s+does)\s+(?:me\s+)?(?:my\s+|the\s+)?"
              r"(?:routine\s+\S.*|\S.*?\s+routine(?:\s+do)?)\s*\??$", 0.96),
        (_KnownNames(_P + r"(?:show|describe|what(?:'s|s|\s+is)\s+in)\s+(?:me\s+)?(?:my\s+|the\s+)?{names}"
                          r"(?:\s+routine)?\s*\??$"), 0.97),
    ],
    summary="read out the steps of a routine", effect="read", online=False, example="show routine work mode")

register(
    "routine_delete", handle_delete,
    patterns=[(_P + r"(?!.*\bfrom\b)(?:delete|remove|erase|forget)\s+(?:the\s+|my\s+)?(?:routine\s+\S.*|\S.*?\s+routine)"
                    r"\s*[.!]*$", 0.97)],
    summary="delete one of your routines", effect="write", online=False, example="delete routine work mode")

register(
    "routine_schedule", handle_schedule,
    patterns=[
        (_P + rf"(?=.*{_SCHED_WORDS})(?:schedule|{_VERB})\s+(?:my\s+|the\s+)?(?:routine\s+\S|\S.*?\s+routine\b)", 0.98),
        (_KnownNames(_P + rf"(?=.*{_SCHED_WORDS})(?:schedule|{_VERB})\s+(?:my\s+|the\s+)?{{names}}(?:\s+routine)?\s+\S"),
         0.98),
    ],
    summary="run a routine automatically on a schedule", effect="write", online=False,
    example="run routine work mode every weekday at 9")
