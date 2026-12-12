"""Local semantic intent router (Tier 1.5) powered by FastEmbed (Apache-2.0) + NumPy.

Cosine-similarity routing (~5-15 ms on CPU) between the exact regexes and the LLM agent, used only when the keyword
router is unsure (confidence < 0.8). Its answers are capped at 0.89, below the agent gate's exact threshold.

Off by default (FLEXIE_SEMANTIC_ROUTER=on to enable, needs ``pip install fastembed``): the embedding model is a ~130 MB
download and ~150-250 MB of RAM, and the router has not yet been measured against evals/paraphrase_run and
evals/hard_eval_run. Negations and questions about a command ("don't mute", "what does mute do") are never routed.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("Flexie.SemanticRouter")

_DEFAULT_MODEL = os.getenv("FLEXIE_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
_DEFAULT_THRESHOLD = float(os.getenv("FLEXIE_SEMANTIC_THRESHOLD", "0.72"))

# Curated seed paraphrases per intent (supplemented automatically from core/agent/catalogue.py)
_SEED_UTTERANCES: dict[str, list[str]] = {
    "media": [
        "turn the sound down a bit",
        "make it louder",
        "lower audio level",
        "mute the speakers",
        "dim the display",
        "it's too bright in here",
    ],
    "power": [
        "i'm stepping away, secure my computer",
        "put the pc to sleep please",
        "lock my computer",
    ],
    "status": [
        "how is my pc doing",
        "what's my battery level",
        "check system health",
    ],
    "weather": [
        "do i need an umbrella",
        "is it going to rain",
        "tell me about tomorrow's weather",
    ],
    "news": [
        "what's happening in the world",
        "any headlines today",
    ],
    "pomodoro": [
        "start the focus timer",
        "begin a study timer",
    ],
    "mail_check": [
        "did i get any new emails today",
        "what arrived in my inbox",
        "show me unread messages",
        "anything new in my inbox",
    ],
    "mail_read": [
        "open the latest email",
        "what did the bank email say",
        "read the message from hr",
    ],
    "mail_summarize": [
        "give me the gist of that email",
        "summarize what that mail asks me to do",
        "give me the gist of my latest email",
    ],
    "take_note": [
        "jot this down for later",
        "save this thought in my notes",
        "write down a quick reminder note",
        "write a note that the meeting moved to friday",
    ],
    "memory_search": [
        "what did i ask you to remember earlier",
        "find the note i saved",
        "what were we discussing yesterday",
        "what did i tell you about my passport",
    ],
    "daily_briefing": [
        "catch me up on my day",
        "morning summary please",
        "what is on my plate today",
    ],
    "summarize": [
        "give me the tldr of this article",
        "summarize that web link",
        "condense what you just told me",
    ],
    "app_op": [
        "launch my code editor",
        "start the web browser",
        "shut down notepad",
        "could you pull up notepad for me",
        "i need a text editor",
        "get rid of chrome",
    ],
}


def _collect_utterances() -> list[tuple[str, str]]:
    """Collect (intent, phrase) pairs from catalogue examples + seed paraphrases."""
    pairs: list[tuple[str, str]] = []
    try:
        from core.agent.catalogue import all_capabilities
        for cap in all_capabilities():
            if cap.example:
                pairs.append((cap.intent, cap.example))
            if cap.summary:
                pairs.append((cap.intent, cap.summary))
    except Exception:
        pass
    for intent, phrases in _SEED_UTTERANCES.items():
        for p in phrases:
            pairs.append((intent, p))
    return pairs


def enabled() -> bool:
    return os.getenv("FLEXIE_SEMANTIC_ROUTER", "off").strip().lower() in ("1", "true", "on", "yes")


# A similarity match cannot tell "mute the speakers" from "don't mute the speakers" or "what does mute do":
# such phrasings are left to the keyword router's guards and the agent.
_NOT_A_REQUEST = re.compile(r"\b(?:don'?t|do\s+not|never|no\s+need|stop\s+(?:trying|asking)|what\s+(?:does|is|would)|"
                            r"how\s+(?:does|do|would)|why|should\s+i|can\s+you\s+explain)\b", re.I)


class LocalSemanticRouter:
    """Thread-safe lazy local embedding router using FastEmbed ONNX embeddings."""

    def __init__(self, threshold: float = _DEFAULT_THRESHOLD, cache_dir: str | Path | None = None):
        self.threshold = threshold
        self.cache_dir = Path(cache_dir) if cache_dir else Path("data")
        self._lock = threading.Lock()
        self._ready = False
        self._failed = False
        self._embedder: Any = None
        self._intents: list[str] = []
        self._matrix: np.ndarray | None = None  # shape (N, D), L2-normalized

    def is_ready(self) -> bool:
        return self._ready and self._matrix is not None

    def start_async(self) -> None:
        """Warm the embedding model + route matrix in a background daemon thread."""
        if self._ready or self._failed:
            return
        if not enabled():
            return
        threading.Thread(target=self.warmup, daemon=True, name="semantic-router-init").start()

    def warmup(self) -> bool:
        with self._lock:
            if self._ready:
                return True
            if self._failed:
                return False
            try:
                from fastembed import TextEmbedding
                self._embedder = TextEmbedding(model_name=_DEFAULT_MODEL)
                pairs = _collect_utterances()
                if not pairs:
                    self._failed = True
                    return False
                intents = [p[0] for p in pairs]
                texts = [p[1] for p in pairs]
                cache_file = self.cache_dir / "semantic_routes_cache.npz"
                loaded = False
                if cache_file.exists():
                    try:
                        data = np.load(cache_file, allow_pickle=False)
                        if list(data["texts"]) == texts:
                            self._intents = intents
                            self._matrix = data["matrix"]
                            loaded = True
                    except Exception:
                        loaded = False
                if not loaded:
                    vecs = np.asarray(list(self._embedder.embed(texts)), dtype=np.float32)
                    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    self._matrix = vecs / norms
                    self._intents = intents
                    try:
                        self.cache_dir.mkdir(parents=True, exist_ok=True)
                        np.savez(cache_file, texts=np.asarray(texts), matrix=self._matrix)
                    except Exception:
                        pass
                self._ready = True
                logger.info("[SemanticRouter] Ready (%d route vectors)", len(self._intents))
                return True
            except Exception as e:
                self._failed = True
                logger.debug("[SemanticRouter] Unavailable (%s): %s", type(e).__name__, e)
                return False

    def route(self, query: str) -> tuple[str | None, float]:
        """Return (intent, similarity) if ready and >= threshold, else (None, score)."""
        if not query or not self.is_ready() or _NOT_A_REQUEST.search(query):
            return None, 0.0
        try:
            qvec = np.asarray(list(self._embedder.embed([query.strip()])), dtype=np.float32)[0]
            norm = float(np.linalg.norm(qvec))
            if norm > 0:
                qvec = qvec / norm
            scores = self._matrix @ qvec
            idx = int(np.argmax(scores))
            best = float(scores[idx])
            if best >= self.threshold:
                return self._intents[idx], round(best, 4)
            return None, round(best, 4)
        except Exception as e:
            logger.debug("[SemanticRouter] Route failed: %s", e)
            return None, 0.0
