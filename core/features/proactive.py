"""Proactive alerts: Flexie speaks up on its own, briefly and rarely.

* "Your meeting X starts in 10 minutes"  - once per event (on by default);
* "New email from <VIP>: <subject>"       - only when the VIP list is not empty (mail is polled every 2 minutes).

Rules: nothing is said during quiet hours (default 22:00-07:00, env FLEXIE_QUIET_HOURS="22:00-07:00" or "off"), nothing
is said while Flexie is busy (``orch.is_processing`` or an open confirmation question): the alert waits in a queue and is
said when Flexie is free, unless it has gone stale. Every alert is said at most once (keys are kept for two days).

Voice:
    "stop proactive alerts" / "turn on proactive alerts"           -> proactive_toggle (saved)
    "add Alice to my VIP list", "remove Alice from my VIPs",
    "list my VIPs"                                                -> vip_manage

Files in the data folder: flexie_proactive.json (on/off, what was already announced), flexie_vip.json (the VIP list).

A background pass over connected
sources that remembers which items it has already seen, so the user is told about each one only once.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta

from core.connectors.jsonstore import JsonFile
from core.feature_registry import on_startup, register

logger = logging.getLogger("Flexie.Proactive")

TICK_SECONDS = 60
FLUSH_SECONDS = 5
MAIL_EVERY_SECONDS = 120
LEAD_MINUTES = 10
KEEP_KEYS_SECONDS = 2 * 86400
MAX_QUEUE = 20
DEFAULT_QUIET = "22:00-07:00"

STATE = JsonFile("flexie_proactive.json", {})
VIPS = JsonFile("flexie_vip.json", [])


# ------------------------------------------------------------------------------------------------------ settings
def is_enabled() -> bool:
    return bool(STATE.load().get("enabled", True))


def set_enabled(on: bool) -> None:
    st = STATE.load()
    st["enabled"] = bool(on)
    STATE.save(st)


def _parse_hhmm(tok: str) -> int:
    h, _, m = tok.strip().partition(":")
    h, m = int(h), int(m or 0)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(tok)
    return h * 60 + m


def quiet_window(env: str | None = None) -> tuple[int, int] | None:
    """(start_minute, end_minute) of the day, or None when quiet hours are off."""
    raw = (os.environ.get("FLEXIE_QUIET_HOURS", DEFAULT_QUIET) if env is None else env).strip().lower()
    if raw in ("", "off", "none", "no", "0", "false"):
        return None
    try:
        a, b = raw.replace(" ", "").split("-", 1)
        return _parse_hhmm(a), _parse_hhmm(b)
    except ValueError:
        logger.warning("FLEXIE_QUIET_HOURS=%r is not like 22:00-07:00; using %s", raw, DEFAULT_QUIET)
        return _parse_hhmm("22:00"), _parse_hhmm("07:00")


def in_quiet_hours(now: datetime, env: str | None = None) -> bool:
    win = quiet_window(env)
    if win is None:
        return False
    a, b = win
    t = now.hour * 60 + now.minute
    if a == b:
        return False
    return a <= t < b if a < b else (t >= a or t < b)


# ------------------------------------------------------------------------------------------------------ VIPs
def list_vips() -> list[str]:
    return [str(v) for v in VIPS.load() if str(v).strip()]


def add_vip(who: str) -> bool:
    who = who.strip().strip(".,!?\"'")
    vips = list_vips()
    if not who or who.lower() in (v.lower() for v in vips):
        return False
    vips.append(who)
    VIPS.save(vips)
    return True


def remove_vip(who: str) -> bool:
    who = who.strip().strip(".,!?\"'").lower()
    vips = list_vips()
    keep = [v for v in vips if v.lower() != who]
    if len(keep) == len(vips):
        return False
    VIPS.save(keep)
    return True


def vip_match(sender: str, vips: list[str]) -> str | None:
    s = (sender or "").lower()
    for v in vips:
        if re.search(r"(?<![\w.@-])" + re.escape(v.lower()) + r"(?![\w-])", s):
            return v
    return None


# ------------------------------------------------------------------------------------------------------ engine
def _default_events(start: datetime, end: datetime):
    from core.features import calendar as cal
    events, _backend, _note = cal.events_between(start, end)
    return events


def _default_mail(orch) -> list[dict] | None:
    from core.connectors import mail_peek
    engine = getattr(orch, "email", None)
    if not mail_peek.configured(engine):
        return None
    return mail_peek.peek_unread(engine, count=15)


class ProactiveAlerts:
    def __init__(self, orch, clock=datetime.now, events_fn=None, mail_fn=None, quiet_env: str | None = None):
        self.orch = orch
        self.clock = clock
        self.events_fn = events_fn or _default_events
        self.mail_fn = mail_fn or _default_mail
        self.quiet_env = quiet_env
        self.queue: list[dict] = []
        self._lock = threading.RLock()
        self._last_mail = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- memory of what was said
    def _seen(self, key: str) -> bool:
        return key in (STATE.load().get("announced") or {})

    def _mark(self, key: str, now: datetime) -> None:
        st = STATE.load()
        ann = st.get("announced") or {}
        ann[key] = now.timestamp()
        cutoff = now.timestamp() - KEEP_KEYS_SECONDS
        st["announced"] = {k: v for k, v in ann.items() if isinstance(v, (int, float)) and v >= cutoff}
        STATE.save(st)

    def _enqueue(self, key: str, text: str, expires: datetime | None) -> None:
        with self._lock:
            if any(q["key"] == key for q in self.queue):
                return
            self.queue.append({"key": key, "text": text, "expires": expires})
            del self.queue[:-MAX_QUEUE]

    # --- checks
    def check_calendar(self, now: datetime) -> int:
        try:
            events = self.events_fn(now - timedelta(minutes=1), now + timedelta(minutes=LEAD_MINUTES + 1)) or []
        except Exception as e:  # noqa: BLE001
            logger.debug("calendar check failed: %s", type(e).__name__)
            return 0
        n = 0
        for ev in events:
            if getattr(ev, "all_day", False):
                continue
            lead = (ev.start - now).total_seconds() / 60.0
            if not (-0.5 <= lead <= LEAD_MINUTES + 0.01):
                continue
            key = "cal:" + ev.key()
            if self._seen(key):
                continue
            mins = max(0, int(round(lead)))
            text = (f"Your meeting {ev.title} starts in {mins} minute{'s' if mins != 1 else ''}." if mins
                    else f"Your meeting {ev.title} is starting now.")
            self._enqueue(key, text, ev.start + timedelta(minutes=2))
            n += 1
        return n

    def check_mail(self, now: datetime, force: bool = False) -> int:
        vips = list_vips()
        if not vips:
            return 0
        mono = time.monotonic()
        if not force and mono - self._last_mail < MAIL_EVERY_SECONDS:
            return 0
        self._last_mail = mono
        try:
            mails = self.mail_fn(self.orch)
        except Exception as e:  # noqa: BLE001
            logger.debug("mail check failed: %s", type(e).__name__)
            return 0
        if mails is None:
            return 0
        st = STATE.load()
        seen = set(st.get("seen_mail") or [])
        primed = bool(st.get("mail_primed"))
        n = 0
        for m in mails:
            mid = "mail:" + str(m.get("id", ""))
            if mid in seen:
                continue
            seen.add(mid)
            if not primed:
                continue                       # first run ever: remember what is already there, say nothing
            who = vip_match(m.get("from", ""), vips)
            if who and not self._seen(mid):
                from core.connectors.mail_peek import sender_name
                subj = (m.get("subject") or "no subject").strip()[:120]
                self._enqueue(mid, f"New email from {sender_name(m.get('from', '')) or who}: {subj}.", None)
                n += 1
        st = STATE.load()
        st["seen_mail"] = sorted(seen, key=lambda s: int(s.split(":", 1)[1]) if s.split(":", 1)[1].isdigit() else 0)[-500:]
        st["mail_primed"] = True
        STATE.save(st)
        return n

    # --- speaking
    def _busy(self) -> bool:
        if bool(getattr(self.orch, "is_processing", False)):
            return True
        ctl = getattr(self.orch, "controller", None)
        return bool(getattr(ctl, "pending_confirmation", None)) if ctl is not None else False

    def flush(self, now: datetime | None = None) -> list[str]:
        now = now or self.clock()
        with self._lock:
            self.queue = [q for q in self.queue if q["expires"] is None or q["expires"] > now]
            if not self.queue or in_quiet_hours(now, self.quiet_env) or self._busy():
                return []
            out, self.queue = self.queue, []
        said = []
        for q in out:
            if self._seen(q["key"]):
                continue
            try:
                self.orch.speak(q["text"])
            except Exception as e:  # noqa: BLE001
                logger.debug("proactive speak failed: %s", type(e).__name__)
                continue
            self._mark(q["key"], now)
            said.append(q["text"])
        return said

    def tick(self, now: datetime | None = None, force_mail: bool = False) -> list[str]:
        now = now or self.clock()
        if not is_enabled():
            with self._lock:
                self.queue.clear()
            return []
        self.check_calendar(now)
        self.check_mail(now, force=force_mail)
        return self.flush(now)

    # --- thread
    def _loop(self) -> None:
        next_tick = 0.0
        while not self._stop.is_set():
            try:
                mono = time.monotonic()
                if mono >= next_tick:
                    next_tick = mono + TICK_SECONDS
                    self.tick()
                elif self.queue:
                    self.flush()
            except Exception as e:  # noqa: BLE001
                logger.debug("proactive tick failed: %s", e)
            self._stop.wait(FLUSH_SECONDS)

    def start(self) -> "ProactiveAlerts":
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="flexie-proactive")
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()


_instance: ProactiveAlerts | None = None


def start(orch) -> None:
    """Feature startup hook: returns at once, the loop runs on a daemon thread."""
    global _instance
    if _instance is None:
        _instance = ProactiveAlerts(orch)
    _instance.start()


# ------------------------------------------------------------------------------------------------------ voice
_OFF = re.compile(r"\b(?:stop|disable|turn\s+off|switch\s+off|pause|mute|silence|no\s+more)\b")


def handle_toggle(orch, command: str) -> bool:
    on = not _OFF.search(command.lower())
    set_enabled(on)
    if on:
        vips = list_vips()
        orch.speak("Proactive alerts are on. I'll tell you 10 minutes before each meeting"
                   + (f" and when a VIP emails you ({len(vips)} on your list)." if vips
                      else ". Add people to your VIP list to hear about their emails too."))
    else:
        orch.speak("Okay, proactive alerts are off. Say 'turn on proactive alerts' to bring them back.")
    return True


_VIP = r"(?:my\s+|the\s+)?(?:vip|v\.i\.p\.?|very\s+important\s+people)(?:s|\s+list|\s+contacts)?"
_ADD_RX = re.compile(r"\b(?:add|put|make)\s+(?P<who>.+?)\s+(?:to|on|in|into|as|a)\s+(?:a\s+)?" + _VIP + r"\b", re.I)
_DEL_RX = re.compile(r"\b(?:remove|delete|drop|take)\s+(?P<who>.+?)\s+(?:from|off|out\s+of)\s+" + _VIP + r"\b", re.I)


def handle_vip(orch, command: str) -> bool:
    from utils.voice_parse import strip_wake
    text = strip_wake(command)
    m = _DEL_RX.search(text)
    if m:
        who = m.group("who").strip()
        if remove_vip(who):
            orch.speak(f"Removed {who} from your VIP list.")
        else:
            orch.speak(f"{who} isn't on your VIP list.")
        return True
    m = _ADD_RX.search(text)
    if m:
        who = re.sub(r"^(?:the\s+)?(?:email\s+|address\s+)?", "", m.group("who").strip(), flags=re.I)
        if add_vip(who):
            orch.speak(f"Added {who} to your VIP list. I'll tell you when they email you"
                       + ("." if is_enabled() else ", once proactive alerts are on."))
        else:
            orch.speak(f"{who} is already on your VIP list.")
        return True
    vips = list_vips()
    if not vips:
        orch.speak("Your VIP list is empty. Say, for example, 'add Alice to my VIP list'.")
    else:
        orch.speak(f"Your VIP list has {len(vips)} {'people' if len(vips) != 1 else 'person'}: " + ", ".join(vips) + ".")
    return True


register(
    "proactive_toggle", handle_toggle,
    patterns=[(r"^\s*(?:please\s+)?(?:stop|disable|turn\s+off|switch\s+off|pause|mute|silence|start|enable|turn\s+on|"
               r"switch\s+on|resume|unmute)\s+(?:the\s+|my\s+)?proactive\s+(?:alerts?|notifications?|reminders?|mode)\W*$", 0.97),
              (r"^\s*no\s+more\s+proactive\s+(?:alerts?|notifications?)\W*$", 0.97)],
    summary="turn Flexie's own alerts (meeting starting soon, VIP email) on or off", effect="write", online=False,
    example="stop proactive alerts")

register(
    "vip_manage", handle_vip,
    patterns=[(r"\b(?:add|put|make)\s+.+?\s+(?:to|on|in|into|as|a)\s+(?:a\s+)?" + _VIP + r"\b", 0.96),
              (r"\b(?:remove|delete|drop|take)\s+.+?\s+(?:from|off|out\s+of)\s+" + _VIP + r"\b", 0.96),
              (r"^\s*(?:please\s+)?(?:list|show|read|tell\s+me|who\s+are|who\s+is\s+on|what(?:'s|\s+is)\s+(?:in|on))\s+"
               r"(?:me\s+)?" + _VIP + r"\W*$", 0.96)],
    summary="manage the VIP list whose new emails Flexie announces (add, remove, list)", effect="write", online=False,
    example="add Alice to my VIP list")

on_startup("proactive_alerts", start)
