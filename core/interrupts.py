"""Stop / barge-in support.

Two problems this solves:

1. "stop telling" typed while Flexie was busy sat in the command queue BEHIND the very command it was meant to stop,
   and nothing ever flushed the speech that was already queued. So Flexie kept talking about the old task.
2. A typo ("stop telli9ng") was not recognised as a stop at all and was sent to the app launcher.

``classify_interrupt`` recognises stop-style commands (typo tolerant, no false hits on "stop the music" or
"stop timer"), and ``InterruptibleQueue`` lets the orchestrator act on them the instant they are submitted, from
whatever channel they came (dashboard, REST API, phone, voice, scheduler), instead of waiting their turn.
"""
from __future__ import annotations

import difflib
import logging
import queue
import re
import threading
from typing import NamedTuple

logger = logging.getLogger("Flexie.Interrupts")

# Words that mean "stop what you are doing / saying".
STOP_WORDS = frozenset({"stop", "halt", "quiet", "silence", "silent", "enough", "shush", "hush", "shutup"})
# Words that say WHAT to stop: talking, reading out an answer...
SPEECH_WORDS = frozenset({
    "telling", "talking", "speaking", "reading", "saying", "going", "yapping", "rambling", "narrating", "answering",
    "replying", "explaining", "listing", "chatting", "blabbering", "speaking", "repeating"})
# Harmless words that may surround a stop request without changing its meaning.
FILLER_WORDS = frozenset({
    "please", "pls", "plz", "now", "it", "that", "this", "right", "up", "already", "just", "ok", "okay", "hey", "flexie",
    "flexiee", "flexy", "you", "your", "me", "us", "the", "all", "everything", "more", "anymore", "any", "no", "be", "shut",
    "thats", "that's", "is", "i", "said", "and", "then", "old", "previous", "last", "current", "task", "tasks",
    "command", "commands", "thing", "immediately", "listening", "to", "on", "about", "talk", "tell", "speak", "read",
    "say", "yap", "answer", "reply"})
_VOCAB = tuple(sorted(STOP_WORDS | SPEECH_WORDS | FILLER_WORDS))

# Words that must never be hijacked: they carry their own meaning ("stop timer", "stop the music").
# (Any word outside the allowed vocabulary already disables the interrupt, this list documents intent in tests.)
CONTROL_WORDS = frozenset({"confirm", "cancel", "approve", "deny", "reject"})


class Interrupt(NamedTuple):
    explicit: bool      # True: unmistakably about speech/work ("stop talking", "shut up"); False: a bare "stop"


def _tokens(text: str) -> list[str]:
    cleaned = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower())
    return [t for t in cleaned.split() if t]


def _snap(token: str) -> str | None:
    """Map a (possibly misspelled) token onto the vocabulary, or None when it is some other word."""
    if token in _VOCAB:
        return token
    if len(token) < 4:
        return None
    near = difflib.get_close_matches(token, _VOCAB, n=1, cutoff=0.8)
    return near[0] if near else None


def classify_interrupt(text: str) -> Interrupt | None:
    """Return an ``Interrupt`` when ``text`` is a request to stop talking/working, else None.

    Matches: "stop", "stop it", "stop talking", "stop telling me", "stop telli9ng", "please stop reading that",
    "shut up", "be quiet", "that's enough", "enough", "ok stop everything".
    Does not match anything that names something else to stop: "stop the music", "stop timer", "stop mobile mode".
    """
    toks = _tokens(text)
    if not toks or len(toks) > 8:
        return None
    snapped = []
    for t in toks:
        s = _snap(t)
        if s is None:
            return None               # a word with its own meaning ("music", "timer", "download") -> not an interrupt
        snapped.append(s)
    if not any(s in STOP_WORDS for s in snapped):
        # "shut up" / "be quiet" are covered by STOP_WORDS (quiet) and the shutup spelling; "shut up" alone:
        if " ".join(snapped) in ("shut up", "shut it", "shut up now", "shut up please"):
            return Interrupt(explicit=True)
        return None
    explicit = any(s in SPEECH_WORDS for s in snapped) or "shutup" in snapped or "everything" in snapped or any(
        s in snapped for s in ("quiet", "silence", "silent", "enough", "shush", "hush"))
    if "shut" in snapped and "up" in snapped:
        explicit = True
    return Interrupt(explicit=explicit)


class InterruptibleQueue(queue.Queue):
    """A ``queue.Queue`` that asks its owner about every incoming command before queueing it.

    ``owner._on_incoming(item)`` returns True when it fully handled the item (a stop request), in which case the item
    is NOT queued. Anything else is queued normally. Never raises: a failure in the hook must not lose a command.
    """

    def __init__(self, owner=None, maxsize: int = 0):
        super().__init__(maxsize)
        self._owner = owner

    def put(self, item, block: bool = True, timeout=None):
        owner = self._owner
        if owner is not None:
            try:
                if owner._on_incoming(item):
                    return
            except Exception as e:  # noqa: BLE001
                logger.warning("incoming-command hook failed (%s: %s); queueing normally", type(e).__name__, e)
        super().put(item, block, timeout)

    def drain(self) -> list:
        """Remove and return everything still waiting (marks each as done so ``join()`` cannot hang)."""
        items = []
        while True:
            try:
                items.append(self.get_nowait())
            except queue.Empty:
                break
            try:
                self.task_done()
            except ValueError:
                pass
        return items


def is_action_thread(owner) -> bool:
    """True when called from the orchestrator's action worker: a command re-queued by a running command."""
    return threading.get_ident() == getattr(owner, "_action_thread_id", None)
