"""Conversation awareness: what was asked, what was done, what the talk is about, and what a short follow-up refers to.

Every finished user command is recorded here (intent, subject, result). That gives three things:
  * ``ctx.current_topic`` is kept up to date after EVERY kind of command, not only after a research search;
  * ``prompt_text()`` is shown to the agent, so "that", "too" and "the next one" have something to point at;
  * ``resolve()`` rewrites a short elliptical follow-up ("in amazon too", "what about mumbai", "another one", "again") into a
    complete command BEFORE routing. The rewrite is deliberately narrow: it only fires when the previous turn is recent and of a
    kind where the meaning is clear, and it never repeats anything that sends, deletes, pays or changes files. Everything else is
    left exactly as the user said it.
"""
from __future__ import annotations

import re
import time
from collections import deque

RECENT_SECONDS = 600                       # a follow-up only refers to a turn from the last 10 minutes
SEARCHY = frozenset({"search", "research", "browser_search", "wiki", "dictionary", "news"})
# Intents that describe what the talk is about. Controls (stop, volume, ...) never replace the topic.
NO_TOPIC = frozenset({"media", "youtube", "conversational", "awareness", "status", "social", "power", "mode", "voice", "undo",
                      "exit", "mobile_mode", "mail_send_pending", "app_op", "memory", "memory_search", "notification"})
# Safe to run again when the user says "again" / "another one".
REPEATABLE = frozenset({"weather", "search", "research", "browser_search", "wiki", "dictionary", "news", "jokes", "quotes",
                        "play_youtube", "media", "youtube", "calc", "convert", "tip_calc", "ip_lookup", "age_calc"})
VARIETY = frozenset({"jokes", "quotes"})   # "another one" means a new one of the same kind

_TOO = re.compile(r"^\s*(?:and\s+|also\s+|then\s+)?(?:(?:in|on|at|from|for)\s+)?(?P<x>[\w][\w .'&-]{1,40}?)\s*,?\s+(?:too|also|as\s+well)\W*$", re.I)
_ALSO = re.compile(r"^\s*(?:also|and)\s+(?:(?:in|on|at|from|for)\s+)?(?P<x>[\w][\w .'&-]{1,40}?)\W*$", re.I)
_ABOUT = re.compile(r"^\s*(?:and\s+)?(?:what|how)\s+about\s+(?:in\s+|for\s+)?(?P<x>[\w][\w .'&-]{1,40}?)\W*$", re.I)
_AGAIN = re.compile(r"^\s*(?:please\s+)?(?:do\s+(?:that|it)\s+again|again|repeat\s+(?:that|it)|one\s+more\s+time|once\s+more)\W*$", re.I)
_ANOTHER = re.compile(r"^\s*(?:another(?:\s+one)?|one\s+more|more|next\s+one|give\s+me\s+another)\W*$", re.I)


# Leftover words that are a command of their own ("also open notepad", "close chrome too", "how about a joke")
_OWN_VERB = re.compile(r"^\s*(?:please\s+)?(?:open|close|launch|start|stop|play|pause|turn|set|mute|unmute|send|email|mail|call|"
                       r"tell|read|show|take|create|make|delete|remove|install|lock|restart|shut|schedule|remind|run|go\s+to)\b"
                       r"|\b(?:jokes?|quotes?|riddle|fact)\b", re.I)


def _is_own_command(x: str) -> bool:
    """True when the leftover text is a request of its own, not more of the earlier topic."""
    if _OWN_VERB.search(x or ""):
        return True
    if len((x or "").split()) < 2:                  # one word ("amazon", "django") is a topic, not a command
        return False
    try:
        from core.router import IntentRouter
        intent, conf = IntentRouter().route(x)
        return conf >= 0.9 and intent not in SEARCHY and intent not in ("conversational", "weather")
    except Exception:  # noqa: BLE001
        return False


def _subject(cmd: str, intent: str) -> str:
    """What the command was about, in a few words (a search topic, a city, a song), or '' for plain controls."""
    if intent in NO_TOPIC:
        return ""
    try:
        from core.search_query import clean
        text = clean(cmd)
    except Exception:  # noqa: BLE001
        text = cmd
    text = re.sub(r"^(?:play|open|show|read|summari[sz]e|check|what(?:'s| is)(?: the)?|tell me(?: about)?)\s+", "", text, flags=re.I).strip()
    words = text.split()
    return " ".join(words[:10]) if words else ""


class ConversationState:
    def __init__(self, ctx=None):
        self.ctx = ctx
        self.turns: deque = deque(maxlen=8)
        self.last_rewrite: tuple[str, str] | None = None

    # ── recording ───────────────────────────────────────────────────────────
    def record(self, cmd: str, intent: str | None, ok: bool, reply: str | None) -> None:
        intent = intent or "conversational"
        subject = _subject(cmd, intent)
        self.turns.append({"cmd": cmd, "intent": intent, "subject": subject, "ok": bool(ok),
                           "reply": " ".join((reply or "").split())[:240], "t": time.time()})
        if subject and self.ctx is not None:
            try:
                self.ctx.update(current_topic=subject)
            except Exception:  # noqa: BLE001
                pass

    def last(self, n: int = 1):
        return list(self.turns)[-n:]

    def _recent(self):
        if self.turns and time.time() - self.turns[-1]["t"] <= RECENT_SECONDS:
            return self.turns[-1]
        return None

    def _topic_turn(self):
        """The latest recent turn that had a subject (a stop-song in between does not erase the search topic)."""
        for t in reversed(self.turns):
            if time.time() - t["t"] > RECENT_SECONDS:
                break
            if t["subject"]:
                return t
        return None

    # ── follow-ups ──────────────────────────────────────────────────────────
    def resolve(self, cmd: str) -> str:
        """Return a complete command for a short follow-up, or ``cmd`` unchanged."""
        self.last_rewrite = None
        text = (cmd or "").strip()
        if not text or len(text.split()) > 7:
            return cmd
        prev = self._recent()
        if prev is None:
            return cmd
        topic = self._topic_turn()
        new = None
        m = _TOO.match(text) or _ALSO.match(text)
        if m and _is_own_command(m.group("x")):
            return cmd
        if (ma := _ABOUT.match(text)) and _is_own_command(ma.group("x")):
            return cmd
        if m and topic and topic["intent"] in SEARCHY and topic["ok"]:
            new = f"search for {topic['subject']} {m.group('x').strip()}"
        elif (m := _ABOUT.match(text)) and topic:
            x = m.group("x").strip()
            if topic["intent"] == "weather":
                new = f"weather in {x}"
            elif topic["intent"] in SEARCHY:
                new = f"search for {x}"
        elif _AGAIN.match(text) and prev["intent"] in REPEATABLE and prev["ok"] and prev["cmd"].strip().lower() != text.lower():
            new = prev["cmd"]
        elif _ANOTHER.match(text):
            if prev["intent"] in VARIETY:
                new = prev["cmd"]
            elif prev["intent"] == "play_youtube":
                new = "next song"
        if new and new.strip().lower() != text.lower():
            self.last_rewrite = (cmd, new)
            return new
        return cmd

    # ── for the agent prompt ────────────────────────────────────────────────
    def prompt_text(self) -> str:
        if not self.turns:
            return ""
        now = time.time()
        lines = []
        for i, t in enumerate(list(self.turns)[-5:], 1):
            age = int(now - t["t"])
            ago = f"{age}s ago" if age < 120 else f"{age // 60} min ago"
            what = f"'{t['cmd'][:70]}' -> {t['intent']}{' about ' + repr(t['subject']) if t['subject'] else ''}, {'done' if t['ok'] else 'FAILED'}"
            lines.append(f"{i}. {ago}: {what}")
        topic = self._topic_turn()
        head = f"Current topic: {topic['subject']}\n" if topic else ""
        return head + "Recent actions (oldest first):\n" + "\n".join(lines)
