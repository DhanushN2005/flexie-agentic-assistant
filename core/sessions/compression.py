"""Keep the gist of older turns when the conversation history no longer fits the prompt budget.

Before, history over Config.CONVERSATION_HISTORY_CHARS was cut from the front, so the user's name or a decision made
early in the conversation simply vanished. Now the oldest turns that don't fit are folded into ONE short line:

    "Earlier in this conversation: user's name is Priya; user asked: plan a trip to Goa; decided: the Friday flight."

* Default: a cheap rule-based summary (user requests, decisions and names kept; greetings and filler dropped).
* FLEXIE_HISTORY_SUMMARY=llm: an LLM summary through the ``llm(prompt) -> str`` callable given by the caller (or one
  registered with ``set_default_llm``); the rule-based summary is used if it is missing, fails or answers badly.
* Summaries are cached by the content of the turns they cover, so they are not recomputed every turn.
* ``compress_history`` never raises: on any error it falls back to the old front truncation.

Summarises the older part of a session into a single message instead of dropping it, and keeps the recent turns
verbatim.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Callable

logger = logging.getLogger("Flexie.Compression")

SUMMARY_PREFIX = "Earlier in this conversation: "
MIN_SUMMARY_CHARS = 120
MAX_SUMMARY_CHARS = 600
_CACHE_MAX = 64

_cache: OrderedDict[str, str] = OrderedDict()
_lock = threading.Lock()
_default_llm: Callable[[str], str] | None = None


def set_default_llm(fn: Callable[[str], str] | None) -> None:
    """Register the LLM used when FLEXIE_HISTORY_SUMMARY=llm and the caller passes none."""
    global _default_llm
    _default_llm = fn


def mode() -> str:
    return "llm" if (os.getenv("FLEXIE_HISTORY_SUMMARY") or "").strip().lower() == "llm" else "rules"


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------------------------- rule-based summary
_FILLER_LEAD = re.compile(
    r"^(?:(?:um+|uh+|hmm+|so|well|okay|ok|hey|hi|hello|flexie|flexi|please|kindly|just|actually|basically|and|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|i\s+want\s+you\s+to|i\s+need\s+you\s+to|i\s+would\s+like\s+you\s+to)"
    r"[\s,!.]+)+", re.I)
_PURE_FILLER = re.compile(
    r"^(?:thanks?(?:\s+you)?|thank\s+you(?:\s+so\s+much)?|ok(?:ay)?|cool|great|nice|got\s+it|sure|yes|yeah|yep|no|nope|"
    r"hi|hello|hey|good\s+(?:morning|evening|night|afternoon)|bye|lol|hmm+|alright|perfect|awesome)"
    r"(?:\s+(?:flexie|flexi|then|man|bro|there))?[\s.!?]*$", re.I)
_NAME = re.compile(
    r"\b(?:my\s+name\s+is|my\s+name's|call\s+me|i\s+am\s+called|this\s+is|i'm|i\s+am)\s+([A-Z][a-zA-Z'-]+)"
    r"|\b(?:name(?:d|s)?|called|is\s+named)\s+([A-Z][a-zA-Z'-]+)", re.I)
_DECISION = re.compile(
    r"\b(?:decided|decide|decision|let'?s\s+go\s+with|go\s+with|we(?:'ll|\s+will)|i(?:'ll|\s+will)|agreed|chose|choose|"
    r"picked|settled\s+on|prefer|booked|scheduled|confirmed|remember\s+that|don'?t\s+forget|always|never|deadline|"
    r"budget|by\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight))\b", re.I)
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0]
    return (cut or text[:n]).rstrip(",;:") + "..."


def _clean_request(text: str) -> str:
    t = " ".join(str(text or "").split())
    prev = None
    while prev != t:
        prev = t
        t = _FILLER_LEAD.sub("", t).strip()
    return t.rstrip(" ?.!")


def _items(messages: list[dict]) -> list[tuple[int, int, str]]:
    """(priority, order, text) facts. 2 = name or decision, 1 = user request, 0 = other assistant content."""
    out: list[tuple[int, int, str]] = []
    seen: set[str] = set()

    def add(prio: int, text: str) -> None:
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            out.append((prio, len(out), text))

    for m in messages:
        role = str(m.get("role", "user"))
        content = " ".join(str(m.get("content", "")).split())
        content = re.sub(r"^(?:user|assistant)\s*:\s*", "", content, flags=re.I)
        if not content or _PURE_FILLER.match(content):
            continue
        for nm in _NAME.finditer(content):
            name = nm.group(1) or nm.group(2)
            lead = nm.group(0).lower()
            if name and name[0].isupper() and name.lower() not in {"a", "an", "the", "not", "going", "sure", "fine"}:
                if role == "user" and nm.group(1) and re.match(r"(?:my\s+name|call\s+me|i\s+am\s+called)", lead):
                    add(2, f"user's name is {name}")
        if role == "user":
            sents = [s for s in _SENT_SPLIT.split(content) if s.strip()]
            sents = [s for s in sents if not _PURE_FILLER.match(s.strip()) and not _PURE_FILLER.match(_clean_request(s) or s)
                     and not re.match(r"\s*(?:my\s+name\s+is|my\s+name's|call\s+me|i\s+am\s+called)\b\s*\S+[\s.!?]*$",
                                      _clean_request(s) or s, re.I)]
            req = _clean_request(" ".join(sents))
            if req and not _PURE_FILLER.match(req):
                add(2 if _DECISION.search(req) else 1, ("user said: " if _DECISION.search(req) else "user asked: ")
                    + _clip(req, 110))
        else:
            for sent in _SENT_SPLIT.split(content):
                sent = sent.strip()
                if sent and _DECISION.search(sent):
                    add(2, "decided: " + _clip(sent.rstrip(".!"), 110))
                    break
    return out


def rule_summary(messages: list[dict], max_chars: int = MAX_SUMMARY_CHARS) -> str:
    """Short summary of ``messages``; names and decisions are kept first, then user requests, all in order."""
    items = _items(messages)
    if not items:
        return ""
    budget = max(40, max_chars - len(SUMMARY_PREFIX) - 1)
    chosen: list[tuple[int, int, str]] = []
    used = 0
    for prio, order, text in sorted(items, key=lambda x: (-x[0], x[1])):
        cost = len(text) + 2
        if used + cost > budget:
            if prio == 2 and used + 40 <= budget:            # an important fact still gets in, shortened
                text = _clip(text, budget - used - 2)
                cost = len(text) + 2
            else:
                continue
        chosen.append((prio, order, text))
        used += cost
    chosen.sort(key=lambda x: x[1])
    body = "; ".join(t for _p, _o, t in chosen)
    return (SUMMARY_PREFIX + body + ".") if body else ""


# ---------------------------------------------------------------------------------------------- LLM summary
_BAD_REPLY = re.compile(r"^\s*(?:error|sorry|i\s+(?:can't|cannot|couldn't)|\[|\{)", re.I)


def llm_summary(messages: list[dict], llm: Callable[[str], str], max_chars: int = MAX_SUMMARY_CHARS) -> str:
    convo = "\n".join(f"{str(m.get('role', 'user')).capitalize()}: {_clip(m.get('content', ''), 400)}" for m in messages)
    prompt = ("Summarise this earlier part of a conversation in ONE short line (at most 50 words). Keep the user's "
              "requests, any decisions and any names; drop greetings and filler. Plain text, no lists.\n\n" + convo)
    reply = " ".join(str(llm(prompt) or "").split())
    reply = re.sub(r"[*#`_]+", "", reply).strip()
    if not reply or _BAD_REPLY.match(reply):
        return ""
    if reply.lower().startswith(SUMMARY_PREFIX.lower().strip()):
        reply = reply[len(SUMMARY_PREFIX.strip()):].strip()
    return _clip(SUMMARY_PREFIX + reply, max_chars)


# ---------------------------------------------------------------------------------------------- public API
def _key(messages: list[dict], max_chars: int, how: str) -> str:
    h = hashlib.sha1(f"{how}|{max_chars}".encode(), usedforsecurity=False)  # cache key, not security
    for m in messages:
        h.update(b"\x1e" + str(m.get("role", "")).encode("utf-8", "replace") + b"\x1f"
                 + str(m.get("content", "")).encode("utf-8", "replace"))
    return h.hexdigest()


def summarize(messages: list[dict], max_chars: int = MAX_SUMMARY_CHARS,
              llm: Callable[[str], str] | None = None) -> str:
    """Cached summary line for ``messages`` (rule-based unless FLEXIE_HISTORY_SUMMARY=llm and an LLM is available)."""
    if not messages:
        return ""
    how = mode()
    fn = llm or _default_llm
    if how == "llm" and fn is None:
        how = "rules"
    key = _key(messages, max_chars, how)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    text = ""
    if how == "llm":
        try:
            text = llm_summary(messages, fn, max_chars)
        except Exception as e:  # noqa: BLE001
            logger.debug("LLM history summary failed (%s); using rules", type(e).__name__)
            text = ""
    if not text:
        text = rule_summary(messages, max_chars)
    with _lock:
        _cache[key] = text
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return text


def _size(messages: list[dict]) -> int:
    return sum(len(str(m.get("content", ""))) for m in messages)


def truncate(messages: list[dict], max_chars: int) -> list[dict]:
    """The old behaviour: drop the oldest turns until the rest fits."""
    out = list(messages)
    while out and _size(out) > max_chars:
        out.pop(0)
    return out


def compress_history(messages, max_chars: int, llm: Callable[[str], str] | None = None) -> tuple[str, list[dict]]:
    """Fit ``messages`` into ``max_chars``. Returns (summary_line, kept_recent_messages).

    Under budget: ("", messages unchanged). Over budget: the newest turns that fit (after reserving room for the
    summary) are kept verbatim and the older ones become one "Earlier in this conversation: ..." line. The summary
    plus the kept turns never exceed ``max_chars``. Never raises; on error returns ("", truncated messages)."""
    try:
        msgs = [m for m in (messages or []) if isinstance(m, dict)]
        max_chars = int(max_chars)
        if max_chars <= 0 or _size(msgs) <= max_chars:
            return "", msgs
        reserve = min(MAX_SUMMARY_CHARS, max(MIN_SUMMARY_CHARS, max_chars // 4))
        if reserve >= max_chars:
            return "", truncate(msgs, max_chars)
        room = max_chars - reserve
        kept: list[dict] = []
        used = 0
        for m in reversed(msgs):
            n = len(str(m.get("content", "")))
            if used + n > room:
                break
            kept.insert(0, m)
            used += n
        older = msgs[:len(msgs) - len(kept)]
        summary = summarize(older, max_chars=min(reserve, max_chars - used), llm=llm) if older else ""
        if len(summary) + used > max_chars:
            room_left = max_chars - used - 3
            summary = _clip(summary, room_left) if room_left > len(SUMMARY_PREFIX) + 10 else ""
        return summary, kept
    except Exception as e:  # noqa: BLE001
        logger.debug("history compression failed (%s); truncating", type(e).__name__)
        try:
            return "", truncate([m for m in (messages or []) if isinstance(m, dict)], int(max_chars))
        except Exception:  # noqa: BLE001
            return "", []
