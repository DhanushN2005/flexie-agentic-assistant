"""Turn what the user SAID into what should be SEARCHED.

Before this, the whole spoken sentence went into the search box ("do web search and tell me the results use any browser",
"i asked about the samsung phone tosearch in chrome but what u have done"). Now:

  1. ``clean`` removes the command words (search / google / look up / in chrome / tell me the results ...) and fixes common typos.
  2. If what is left is a plain topic it is used as is (no model call, no delay).
  3. If it is empty, too long, or leans on the conversation ("that", "too", "etc", "the cheaper one"), the model rewrites it into ONE
     short search query using the recent conversation and the current topic. If the model fails or answers with nonsense, the cleaned
     text is used, so a search never fails because of this step.
"""
from __future__ import annotations

import logging
import re

_TYPOS = {
    r"\bprise\b": "price", r"\bprize\b": "price", r"\bcomparision\b": "comparison", r"\bcomparisionnin\b": "comparison in",
    r"\bflipcart\b": "flipkart", r"\bflip kart\b": "flipkart", r"\bsmart phone\b": "smartphone", r"\bsmartphones\b": "smartphones",
    r"\btosearch\b": "to search", r"\bsamsang\b": "samsung", r"\bteh\b": "the", r"\bu tube\b": "youtube",
}
_LEAD = re.compile(
    r"^(?:(?:hey |ok |okay |please |can you |could you |will you |just |now )*"
    r"(?:do\s+(?:a\s+)?(?:web\s+|google\s+|internet\s+)?search(?:\s+for|\s+on|\s+about)?|search\s+(?:the\s+)?(?:web|internet|net|online)(?:\s+for)?|"
    r"search\s+on\s+(?:chrome|google|the\s+web)\s+for|search\s+for|search|google|look\s+up|look\s+for|find\s+out|find|check\s+out|"
    r"show\s+me|tell\s+me|give\s+me|get\s+me|i\s+want|i\s+need)\s+)+", re.I)
_TRAIL = re.compile(
    r"\s*(?:,|\band\b)?\s*(?:and\s+)?(?:then\s+)?(?:tell|show|give|read)\s+(?:me\s+)?(?:the\s+)?(?:results?|answers?|details|it|them|that)\b.*$|"
    r"\s*\b(?:use|using|with|in|on)\s+(?:any|the|my|your|an?)?\s*(?:other\s+)?(?:browser|chrome|edge|firefox|brave|opera|google)\b.*$|"
    r"\s*\b(?:please|pls|thanks|thank you)\b\s*$", re.I)
_NOISE = re.compile(r"\b(?:etc|etc\.|and so on|or something)\b|[.,;:!]+\s*$", re.I)
_LEANS_ON_CONTEXT = re.compile(
    r"\b(?:it|its|that|this|those|these|they|them|there|too|also|as well|same|again|other|another|cheaper|cheapest|better|"
    r"first one|second one|last one|above|previous|earlier|so far|i asked|i said|i told|u have|you have)\b", re.I)
_BAD_ANSWER = re.compile(r"\b(?:i\s+(?:can|cannot|can't|am|don't)|sorry|as an ai|query:|search query)\b|[{}]", re.I)
MAX_WORDS_PLAIN = 9


def clean(raw: str) -> str:
    """Deterministic clean-up: no model, no network."""
    t = " ".join((raw or "").replace("..", ".").split())
    for pat, rep in _TYPOS.items():
        t = re.sub(pat, rep, t, flags=re.I)
    prev = None
    while prev != t:                                   # peel several stacked prefixes ("ok please search for ...")
        prev = t
        t = _LEAD.sub("", t).strip()
    t = _TRAIL.sub("", t).strip()
    t = _NOISE.sub("", t).strip(" ,.;:-")
    t = re.sub(r"\s*[.,;]+\s*(?=[.,;]|$)", "", t)                 # stray punctuation left behind ("amazon ., flipkart")
    t = re.sub(r"\s*[.,;]+\s+", ", ", t)
    t = re.sub(r"^(?:the|a|an|some)\s+", "", t, flags=re.I)
    t = re.sub(r"\b(\d+)\s*k\b", r"\1k", t, flags=re.I)             # "25 k" -> "25k"
    t = re.sub(r"\s{2,}", " ", t).strip(" ,.;:-")
    return t


def _context(orch) -> str:
    bits = []
    try:
        from core.agent.loop import _history_text
        hist = _history_text(orch, "")
        if hist:
            bits.append("Recent conversation:\n" + hist[-1400:])
    except Exception:  # noqa: BLE001
        pass
    convo = getattr(orch, "convo", None)
    if convo is not None:
        try:
            bits.append(convo.prompt_text())
        except Exception:  # noqa: BLE001
            pass
    ctx = getattr(orch, "ctx", None)
    for label, attr in (("Current topic", "current_topic"), ("Last search", "last_search"), ("Last request", "last_query")):
        v = getattr(ctx, attr, None)
        if v:
            bits.append(f"{label}: {str(v)[:140]}")
    return "\n".join(bits)


def _valid(answer: str) -> str:
    a = " ".join((answer or "").strip().strip("\"'`").splitlines()[:1])
    a = re.sub(r"^(?:search query|query)\s*[:\-]\s*", "", a, flags=re.I).strip("\"'` .")
    if not a or _BAD_ANSWER.search(a) or not (1 <= len(a.split()) <= 14) or len(a) > 120:
        return ""
    return a


def build(orch, raw: str) -> str:
    """The text to put in the search box (may be empty: then ask the user what to search)."""
    base = clean(raw)
    plain = bool(base) and len(base.split()) <= MAX_WORDS_PLAIN and not _LEANS_ON_CONTEXT.search(base)
    if plain:
        return base
    brain = getattr(orch, "brain", None)
    if brain is None or not hasattr(brain, "ask"):
        return base
    prompt = (f"{_context(orch)}\n\nThe user said: \"{raw}\"\n\n"
              "Write ONE web search query (3 to 10 words) that finds what the user actually wants. Use the conversation to fill in what "
              "they refer to (the product, the person, the place). Keep brand names and numbers (for example a price limit). Fix typos. "
              "Leave out command words like search, google, tell me, in chrome. Output only the query, nothing else.")
    try:
        answer = brain.ask(prompt, max_tokens=40,
                           system_override="You turn a spoken request into a short, precise web search query. Reply with the query only.")
    except Exception as e:  # noqa: BLE001
        logging.debug("[search_query] rewrite failed: %s", e)
        return base
    return _valid(str(answer or "")) or base
