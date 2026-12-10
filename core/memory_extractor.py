"""Background extraction of durable personal facts from completed turns.

After each turn the orchestrator calls :func:`on_turn` (user text + assistant reply). The
call only enqueues; a single daemon worker with a small bounded queue does the work and
drops turns when the queue is full, so the command path is never blocked.

Extraction is rules-first (regexes for "my X is Y", "I like/prefer/hate ...", "call me",
"I live in", "I work at", "remember that ..."). With ``FLEXIE_MEMORY_EXTRACT=llm`` the
existing brain is also asked for facts (extra model call). ``FLEXIE_MEMORY_EXTRACT=off``
disables the feature; the default is rules-only, which costs no model calls.

Every candidate is filtered before storing: prompt-injection scan
(``core.agent.injection.scan``), secrets (``contains_secret``), questions, commands and
one-off requests are skipped; duplicates of existing memory (normalised text) are
skipped; at most ``max_facts`` per turn. Facts are stored ONLY through
``MemoryFacade.remember_fact`` so "forget" reaches them.

"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("Flexie.MemoryExtractor")

__all__ = ["Fact", "MemoryExtractor", "extract_rule_facts", "install", "on_turn", "get_extractor", "mode"]

MAX_FACTS_PER_TURN = 3
_MAX_VALUE_WORDS = 8
_MAX_FACT_CHARS = 160


def mode() -> str:
    """'off', 'rules' (default) or 'llm' from ``FLEXIE_MEMORY_EXTRACT``."""
    m = (os.getenv("FLEXIE_MEMORY_EXTRACT") or "rules").strip().lower()
    if m in ("0", "off", "false", "no", "none", "disabled"):
        return "off"
    if m == "llm":
        return "llm"
    return "rules"


@dataclass
class Fact:
    key: str
    value: str
    text: str            # the sentence stored as the raw fact
    preference: bool = False


# --------------------------------------------------------------------------- rules
_WAKE = re.compile(r"^\s*(?:hey\s+|ok\s+|okay\s+)?flexi(?:e)?\b[\s,:-]*", re.I)
_REMEMBER = re.compile(
    r"^\s*(?:please\s+)?(?:remember|note|keep in mind|don't forget|do not forget|just so you know|fyi)"
    r"(?:\s+that)?\s*[:,-]?\s*", re.I)
_QUESTION_START = re.compile(
    r"^\s*(?:what|who|whom|whose|where|when|why|how|which|is|are|am|was|were|do|does|did|can|could|would|will|"
    r"should|shall|may|might|have|has|had|tell me|show me|do you)\b", re.I)
_COMMAND_START = re.compile(
    r"^\s*(?:please\s+)?(?:open|close|play|pause|stop|start|launch|run|search|find|look up|google|send|email|mail|"
    r"text|message|set|turn|switch|create|make|delete|remove|forget|show|tell|give|read|write|type|go|take|book|"
    r"order|buy|schedule|remind|add|install|download|upload|check|summari[sz]e|translate|explain|draft|reply|"
    r"increase|decrease|mute|unmute|volume|lock|shut ?down|restart|minimi[sz]e|maximi[sz]e|scroll|click|copy|paste)\b",
    re.I)
# Transient states that "my X is Y" would otherwise capture ("my battery is low").
_TRANSIENT_SUBJECTS = frozenset(
    "battery volume screen internet wifi wi-fi connection computer laptop pc phone mic microphone camera "
    "network code build download upload order package delivery flight train bus meeting call question "
    "problem request issue answer head stomach back tea coffee food lunch dinner breakfast mood day "
    "point guess bad turn fault idea plan".split())
_ONE_OFF = re.compile(r"\b(?:today|tonight|right now|at the moment|this morning|this evening|this time|for now|"
                      r"just now|tomorrow|yesterday|in a minute|later today)\b", re.I)
_PRONOUN_OBJ = re.compile(r"^(?:it|that|this|those|these|them|you|one|so|too)\b", re.I)
_CLAUSE_END = re.compile(r"\s*(?:[,;.!?]|\s(?:but|because|so|although|though|and (?:i|my|she|he|it|they|we|you))\b)", re.I)
_SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n+")

_MY_X_IS = re.compile(
    r"\bmy\s+(?P<subj>[a-z][\w'\- ]{0,40}?)\s+(?:is|are|was|=)\s+(?P<val>[^\n]+)", re.I)
_PREF = re.compile(
    r"\bi\s+(?:really\s+|do\s+|absolutely\s+|kind of\s+|kinda\s+)?(?P<verb>like|love|prefer|enjoy|hate|dislike|"
    r"don't like|do not like|can't stand|cannot stand|am allergic to|'m allergic to)\s+(?P<val>[^\n]+)", re.I)
_CALL_ME = re.compile(r"\b(?:call me|my name is|i go by)\s+(?P<val>[A-Za-z][\w'\-]*(?:\s+[A-Z][\w'\-]*)?)", re.I)
_LIVE = re.compile(r"\bi\s+(?:live|stay|reside)\s+in\s+(?P<val>[^\n]+)", re.I)
_FROM = re.compile(r"\bi(?:\s+am|'m)\s+from\s+(?P<val>[^\n]+)", re.I)
_WORK = re.compile(r"\bi\s+(?:work|am working|'m working)\s+(?P<prep>at|for|as)\s+(?P<val>[^\n]+)", re.I)


def _clean_value(val: str) -> str:
    val = _CLAUSE_END.split(val.strip(), maxsplit=1)[0]
    val = val.strip().strip("\"'").strip()
    words = val.split()
    if not words or len(words) > _MAX_VALUE_WORDS:
        return ""
    return val


def _clean_text(text: str) -> str:
    text = _WAKE.sub("", text or "").strip()
    return re.sub(r"\s+", " ", text)


def _is_question(s: str) -> bool:
    return s.rstrip().endswith("?") or bool(_QUESTION_START.match(s))


def _is_command(s: str) -> bool:
    return bool(_COMMAND_START.match(s))


def extract_rule_facts(user_text: str) -> list[Fact]:
    """Pure rules: candidate facts from the user's own words (no filtering against memory)."""
    out: list[Fact] = []
    for raw in _SENTENCES.split(_clean_text(user_text)):
        s = raw.strip()
        if not s:
            continue
        explicit = False
        m = _REMEMBER.match(s)
        if m and m.end() < len(s):
            s, explicit = s[m.end():].strip(), True
        if _is_question(s):
            continue
        if _is_command(s) and not explicit:
            continue
        if _ONE_OFF.search(s) and not explicit:
            continue
        found: list[Fact] = []
        cm = _CALL_ME.search(s)
        if cm:
            name = _clean_value(cm.group("val"))
            if name and not _PRONOUN_OBJ.match(name):
                found.append(Fact("name", name, f"my name is {name}" if "name" in cm.group(0).lower()
                                  else f"call me {name}"))
        mm = _MY_X_IS.search(s)
        if mm and not cm:
            subj = mm.group("subj").strip().lower()
            val = _clean_value(mm.group("val"))
            head = re.sub(r"'s$", "", subj.split()[-1]) if subj.split() else subj
            if val and subj not in _TRANSIENT_SUBJECTS and head not in _TRANSIENT_SUBJECTS:
                fav = "favo" in subj or "preferred" in subj
                found.append(Fact(subj, val, f"my {subj} is {val}", preference=fav))
        pm = _PREF.search(s)
        if pm:
            val = _clean_value(pm.group("val"))
            verb = re.sub(r"\s+", " ", pm.group("verb").lower()).replace("'m ", "am ")
            if val and not _PRONOUN_OBJ.match(val) and not re.match(r"^to\s+(?:know|see|ask|get|have)\b", val, re.I):
                found.append(Fact(f"{verb} {val}"[:60], val, f"I {verb} {val}", preference=True))
        for rx, key, fmt in ((_LIVE, "lives in", "I live in {v}"), (_FROM, "from", "I am from {v}")):
            lm = rx.search(s)
            if lm:
                val = _clean_value(lm.group("val"))
                if val and not _PRONOUN_OBJ.match(val):
                    found.append(Fact(key, val, fmt.format(v=val)))
        wm = _WORK.search(s)
        if wm:
            val = _clean_value(wm.group("val"))
            if val and not _PRONOUN_OBJ.match(val):
                prep = wm.group("prep").lower()
                found.append(Fact(f"works {prep}", val, f"I work {prep} {val}"))
        if not found and explicit and not _is_command(s) and 2 <= len(s.split()) <= 25:
            # "remember that the wifi router is in the hall" — the user asked; keep the sentence.
            found.append(Fact(s[:50], s, s))
        out.extend(found)
    return out


# --------------------------------------------------------------------------- LLM (opt-in)
_LLM_PROMPT = (
    "You extract durable, long-term facts about the user from a single conversation exchange. A good fact is "
    "stable over time: preferences, identity, relationships, where they live or work. Ignore one-off requests, "
    "questions, small talk and anything the assistant said about itself. Never include passwords, codes or keys. "
    "Respond with ONLY a JSON array of short first-person fact strings (e.g. \"my sister's name is Priya\"), "
    "or [] if there is nothing.")


def _parse_llm_list(content: str) -> list[str]:
    """Turn the model's reply into a list of fact strings."""
    if not content or not content.strip():
        return []
    m = re.search(r"\[.*\]", content, re.DOTALL)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, list):
                return [str(x).strip().strip("\"'") for x in parsed if str(x).strip()]
        except (ValueError, TypeError):
            pass
    return [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", ln).strip() for ln in content.splitlines() if ln.strip()]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", (text or "").lower()))


# --------------------------------------------------------------------------- service
class MemoryExtractor:
    """Single background worker; ``on_turn`` never blocks and never raises."""

    def __init__(self, orch: Any = None, *, max_queue: int = 8, max_facts: int = MAX_FACTS_PER_TURN,
                 facade: Any = None):
        self.orch = orch
        self.max_facts = max_facts
        self._facade = facade
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, max_queue))
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._recent: OrderedDict[str, None] = OrderedDict()   # normalised facts stored this process
        self.dropped = 0
        self.stored: list[str] = []

    # -- public --------------------------------------------------------------
    def on_turn(self, user_text: str, reply_text: str = "") -> bool:
        """Queue a finished turn. Returns False when off, empty, or dropped (queue full)."""
        try:
            if mode() == "off" or not (user_text or "").strip():
                return False
            self._ensure_worker()
            self._queue.put_nowait((str(user_text), str(reply_text or "")))
            return True
        except queue.Full:
            self.dropped += 1
            logger.debug("[MEMX] queue full; dropping turn")
            return False
        except Exception as e:  # noqa: BLE001
            logger.debug("[MEMX] on_turn failed: %s", e)
            return False

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Test/shutdown helper: block until queued turns are processed."""
        done = threading.Event()

        def _join():
            self._queue.join()
            done.set()
        threading.Thread(target=_join, daemon=True).start()
        return done.wait(timeout)

    def process(self, user_text: str, reply_text: str = "") -> list[str]:
        """Synchronously extract, filter and store; returns the raw facts stored."""
        m = mode()
        if m == "off":
            return []
        candidates = extract_rule_facts(user_text)
        if m == "llm":
            candidates += self._llm_facts(user_text, reply_text)
        try:
            from core.agent.injection import scan
            if scan(user_text):      # the whole utterance looks like an injection: store nothing
                return []
        except Exception as e:  # noqa: BLE001 - no scanner: fail closed
            logger.warning("[MEMX] injection scanner unavailable, skipping: %s", e)
            return []
        stored: list[str] = []
        seen: set[str] = set()
        for f in candidates:
            if len(stored) >= self.max_facts:
                break
            if not self._acceptable(f, scan):
                continue
            n = _norm(f.text)
            if n in seen or self._known(f):
                continue
            seen.add(n)
            if self._store(f):
                stored.append(f.text)
                self._remember_recent(n)
        if stored:
            self.stored.extend(stored)
            del self.stored[:-50]
            logger.info("[MEMX] learned %d fact(s): %s", len(stored), stored)
        return stored

    # -- internals -----------------------------------------------------------
    def _ensure_worker(self):
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="memory-extractor", daemon=True)
                self._thread.start()

    def _loop(self):
        while True:
            item = self._queue.get()
            try:
                self.process(*item)
            except Exception as e:  # noqa: BLE001 - the worker must survive anything
                logger.debug("[MEMX] extraction failed: %s", e)
            finally:
                self._queue.task_done()

    def _facade_obj(self):
        if self._facade is not None:
            return self._facade
        if self.orch is None:
            return None
        from core.memory_facade import MemoryFacade
        return MemoryFacade(self.orch)

    @staticmethod
    def _acceptable(f: Fact, scan) -> bool:
        from core.memory_facade import contains_secret
        text = f.text or ""
        if not text.strip() or len(text) > _MAX_FACT_CHARS:
            return False
        if contains_secret(text) or contains_secret(f.key) or contains_secret(f.value):
            return False
        if scan(text):
            return False
        return not (_is_question(text) or _is_command(text))

    def _remember_recent(self, n: str):
        self._recent[n] = None
        while len(self._recent) > 500:
            self._recent.popitem(last=False)

    def _known(self, f: Fact) -> bool:
        """True when memory already holds this fact (normalised text)."""
        n = _norm(f.text)
        if n in self._recent:
            return True
        facade = self._facade_obj()
        orch = getattr(facade, "orch", None) or self.orch
        mm = getattr(orch, "memory_manager", None)
        if mm is not None:
            try:
                e = mm.recall(f.key) if hasattr(mm, "recall") else None
                if e is not None and _norm(str(getattr(e, "value", ""))) == _norm(f.value):
                    return True
                for e in (mm.search(f.text, limit=5) if hasattr(mm, "search") else []) or []:
                    val = _norm(str(getattr(e, "value", "")))
                    if val and (val == n or val == _norm(f.value) and _norm(str(getattr(e, "key", ""))) == _norm(f.key)):
                        return True
            except Exception as e:  # noqa: BLE001
                logger.debug("[MEMX] memory_manager dedupe failed: %s", e)
        ki = None
        try:
            ki = facade._keyword_index() if facade is not None and hasattr(facade, "_keyword_index") else None
        except Exception:  # noqa: BLE001
            ki = None
        if ki is not None:
            try:
                if ki.contains_text(f.text):
                    return True
            except Exception as e:  # noqa: BLE001
                logger.debug("[MEMX] keyword dedupe failed: %s", e)
        return False

    def _store(self, f: Fact) -> bool:
        facade = self._facade_obj()
        if facade is None:
            return False
        try:
            from core.memory_manager import MemoryCategory
            cat = MemoryCategory.PREFERENCES if f.preference else MemoryCategory.FACTS
            written = facade.remember_fact(f.key, f.value, raw_fact=f.text, category=cat, importance=0.7,
                                           tags=["auto_extracted"], index_vector=True, source="inferred")
            return bool(written)
        except Exception as e:  # noqa: BLE001
            logger.warning("[MEMX] store failed: %s", e)
            return False

    def _llm_facts(self, user_text: str, reply_text: str) -> list[Fact]:
        brain = getattr(self.orch, "brain", None)
        ask = getattr(brain, "ask", None)
        if not callable(ask):
            return []
        exchange = f"User: {user_text.strip()}"
        if reply_text.strip():
            exchange += f"\nAssistant: {reply_text.strip()[:600]}"
        try:
            raw = ask(exchange, system_override=_LLM_PROMPT, use_chat=False, use_rag=False, max_tokens=200)
        except Exception as e:  # noqa: BLE001
            logger.debug("[MEMX] LLM extraction failed: %s", e)
            return []
        facts = []
        for s in _parse_llm_list(str(raw or ""))[:self.max_facts * 2]:
            s = s.strip()
            if s and s.lower() not in ("[]", "none", "n/a", "null"):
                facts.append(Fact(s[:50], s, s[:_MAX_FACT_CHARS]))
        return facts


# --------------------------------------------------------------------------- module API
_INSTANCE: MemoryExtractor | None = None
_INSTANCE_LOCK = threading.Lock()


def install(orch: Any) -> MemoryExtractor:
    """Create (or re-bind) the process-wide extractor for ``orch``."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = MemoryExtractor(orch)
        else:
            _INSTANCE.orch = orch
        return _INSTANCE


def get_extractor() -> MemoryExtractor | None:
    return _INSTANCE


def on_turn(user_text: str, reply_text: str = "", orch: Any = None) -> bool:
    """Hand a finished turn to the background extractor. Non-blocking; never raises."""
    try:
        if mode() == "off":
            return False
        ex = install(orch) if orch is not None and (_INSTANCE is None or _INSTANCE.orch is not orch) else _INSTANCE
        if ex is None:
            return False
        return ex.on_turn(user_text, reply_text)
    except Exception as e:  # noqa: BLE001
        logger.debug("[MEMX] on_turn failed: %s", e)
        return False
