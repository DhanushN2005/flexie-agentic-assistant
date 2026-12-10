"""Keyword index + hybrid (keyword + vector) recall for Flexie's memory.

Chroma's embedding search is good at "what does the user like to eat" but bad at exact
tokens: a person's name, a date, an email subject, an order number. This module keeps a
small keyword index of the same memories and fuses its hits with the vector hits using
Reciprocal Rank Fusion (RRF, k=60).

Storage: one SQLite file (``utils.paths.data_file('flexie_keyword_index.db')``, or the path
in ``FLEXIE_KEYWORD_INDEX_DB``). When the interpreter's sqlite3 was built with FTS5 the
search runs in SQLite (``bm25()`` ranking); otherwise the same rows are ranked by a
pure-Python Okapi BM25. Either way the documents live in the ``kw_docs`` table, so
``forget`` deletes the text itself, not just an index entry. ``secure_delete`` is on so
deleted text is overwritten on disk.

Only scrubbed text is ever indexed (``core.memory_manager.scrub``).

"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

logger = logging.getLogger("Flexie.HybridSearch")

__all__ = [
    "KeywordIndex", "fts5_available", "get_default_index", "hybrid_search",
    "reciprocal_rank_fusion", "backfill", "RRF_K",
]

RRF_K = 60

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
try:  # same stop words the structured memory uses, so both recall paths agree
    from core.memory_manager import _STOP_WORDS as _MM_STOP
except Exception:  # noqa: BLE001
    _MM_STOP = frozenset()
_STOP_WORDS = (frozenset(_MM_STOP) | frozenset(
    "a an the is are was were be am do does did i you me my your it of to in on at for and or what who when where how".split()
)) - {"may"}   # a month name: "what's on 12 May" must match


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((text or "").lower()) if t not in _STOP_WORDS]


def _all_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _norm(text: str) -> str:
    return " ".join(_all_tokens(text))


def _norm_hash(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()


_FTS5: bool | None = None


def fts5_available() -> bool:
    """True when this interpreter's sqlite3 supports FTS5 (checked once at runtime)."""
    global _FTS5
    if _FTS5 is None:
        try:
            con = sqlite3.connect(":memory:")
            try:
                con.execute("CREATE VIRTUAL TABLE _probe USING fts5(x)")
                _FTS5 = True
            finally:
                con.close()
        except sqlite3.Error:
            _FTS5 = False
    return _FTS5


def _scrub(text: str) -> str:
    try:
        from core.memory_manager import scrub
        return scrub(text)
    except Exception:  # noqa: BLE001
        return text


class KeywordIndex:
    """Persistent keyword index over memory texts (FTS5, or pure-Python BM25 fallback)."""

    BM25_K1 = 1.5
    BM25_B = 0.75

    def __init__(self, path: str | None = None, use_fts: bool | None = None):
        if path is None:
            path = os.getenv("FLEXIE_KEYWORD_INDEX_DB") or _default_path()
        self.path = path
        self.use_fts = fts5_available() if use_fts is None else (bool(use_fts) and fts5_available())
        self._lock = threading.RLock()
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        with self._connect() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS kw_docs (doc_id TEXT PRIMARY KEY, text TEXT NOT NULL, "
                "key TEXT DEFAULT '', norm_hash TEXT, source TEXT DEFAULT '', ts REAL)")
            con.execute("CREATE INDEX IF NOT EXISTS kw_docs_hash ON kw_docs(norm_hash)")
            if self.use_fts:
                con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS kw_fts USING fts5(doc_id UNINDEXED, text, key)")

    # -- plumbing -----------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=5.0)
        con.execute("PRAGMA secure_delete=ON")   # forgotten text is overwritten, not left in free pages
        return con

    # -- writes ---------------------------------------------------------------
    def add(self, doc_id: str, text: str, key: str = "", source: str = "") -> bool:
        """Index scrubbed ``text``. Returns False for empty text or an exact (normalised) duplicate."""
        text = _scrub((text or "").strip())
        key = _scrub((key or "").strip())
        if not text or not _norm(text):
            return False
        h = _norm_hash(text)
        with self._lock, self._connect() as con:
            if con.execute("SELECT 1 FROM kw_docs WHERE norm_hash=? LIMIT 1", (h,)).fetchone():
                return False
            con.execute("INSERT OR REPLACE INTO kw_docs(doc_id, text, key, norm_hash, source, ts) VALUES (?,?,?,?,?,?)",
                        (doc_id, text, key, h, source, time.time()))
            if self.use_fts:
                con.execute("DELETE FROM kw_fts WHERE doc_id=?", (doc_id,))
                con.execute("INSERT INTO kw_fts(doc_id, text, key) VALUES (?,?,?)", (doc_id, text, key))
        return True

    def contains_text(self, text: str) -> bool:
        """True when a normalised-equal text is already indexed (used for de-duplication)."""
        with self._lock, self._connect() as con:
            return con.execute("SELECT 1 FROM kw_docs WHERE norm_hash=? LIMIT 1",
                               (_norm_hash(_scrub(text or "")),)).fetchone() is not None

    def delete(self, doc_id: str) -> bool:
        with self._lock, self._connect() as con:
            n = con.execute("DELETE FROM kw_docs WHERE doc_id=?", (doc_id,)).rowcount
            if self.use_fts:
                con.execute("DELETE FROM kw_fts WHERE doc_id=?", (doc_id,))
        return bool(n)

    def forget_matching(self, target: str) -> int:
        """Delete every doc whose text or key contains ``target`` (case-insensitive substring).

        Same matching rule as ``VectorStore.forget_matching``, so "forget" removes the
        same memories from both indexes.
        """
        needle = (target or "").strip().lower()
        if not needle:
            return 0
        with self._lock, self._connect() as con:
            ids = [r[0] for r in con.execute("SELECT doc_id, text, key FROM kw_docs")
                   if needle in (r[1] or "").lower() or needle in (r[2] or "").lower()]
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                con.execute(f"DELETE FROM kw_docs WHERE doc_id IN ({marks})", chunk)
                if self.use_fts:
                    con.execute(f"DELETE FROM kw_fts WHERE doc_id IN ({marks})", chunk)
        return len(ids)

    def clear(self) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM kw_docs")
            if self.use_fts:
                con.execute("DELETE FROM kw_fts")

    def count(self) -> int:
        with self._lock, self._connect() as con:
            return int(con.execute("SELECT COUNT(*) FROM kw_docs").fetchone()[0])

    # -- reads ----------------------------------------------------------------
    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Best-first keyword hits: ``[{"id", "text", "metadata", "score"}]``."""
        toks = list(dict.fromkeys(_tokens(query)))[:32]
        if not toks or limit <= 0:
            return []
        if self.use_fts:
            try:
                return self._search_fts(toks, limit)
            except sqlite3.Error as e:
                logger.debug("[KW] FTS query failed, using BM25: %s", e)
        return self._search_bm25(toks, limit)

    def _search_fts(self, toks: list[str], limit: int) -> list[dict[str, Any]]:
        match = " OR ".join('"' + t.replace('"', '""') + '"' for t in toks)
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT d.doc_id, d.text, d.source, bm25(kw_fts) AS s FROM kw_fts "
                "JOIN kw_docs d ON d.doc_id = kw_fts.doc_id WHERE kw_fts MATCH ? ORDER BY s LIMIT ?",
                (match, int(limit))).fetchall()
        return [{"id": i, "text": t, "metadata": {"source": src, "retriever": "keyword"}, "score": -float(s)}
                for i, t, src, s in rows]

    def _search_bm25(self, toks: list[str], limit: int) -> list[dict[str, Any]]:
        """Pure-Python Okapi BM25 over every row (fine for a personal memory of a few thousand rows)."""
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT doc_id, text, key, source FROM kw_docs").fetchall()
        if not rows:
            return []
        docs = [(i, t, src, Counter(_all_tokens(f"{t} {k or ''}"))) for i, t, k, src in rows]
        n = len(docs)
        avgdl = sum(sum(c.values()) for *_x, c in docs) / n or 1.0
        df = Counter(t for *_x, c in docs for t in set(c) if t in toks)
        scored = []
        for i, t, src, c in docs:
            dl = sum(c.values()) or 1
            s = 0.0
            for q in toks:
                f = c.get(q, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - df[q] + 0.5) / (df[q] + 0.5))
                s += idf * f * (self.BM25_K1 + 1) / (f + self.BM25_K1 * (1 - self.BM25_B + self.BM25_B * dl / avgdl))
            if s > 0:
                scored.append((s, i, t, src))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"id": i, "text": t, "metadata": {"source": src, "retriever": "keyword"}, "score": s}
                for s, i, t, src in scored[:limit]]


def _default_path() -> str:
    from utils.paths import data_file
    return data_file("flexie_keyword_index.db")


_DEFAULT: KeywordIndex | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_index() -> KeywordIndex | None:
    """Process-wide index (None when ``FLEXIE_HYBRID_SEARCH=off`` or the file cannot be opened).

    Re-created when the configured path changes (tests point ``FLEXIE_KEYWORD_INDEX_DB`` at tmp).
    """
    global _DEFAULT
    if os.getenv("FLEXIE_HYBRID_SEARCH", "on").strip().lower() in ("0", "off", "false", "no"):
        return None
    path = os.getenv("FLEXIE_KEYWORD_INDEX_DB") or _default_path()
    with _DEFAULT_LOCK:
        if _DEFAULT is None or os.path.abspath(_DEFAULT.path) != os.path.abspath(path):
            try:
                _DEFAULT = KeywordIndex(path)
            except Exception as e:  # noqa: BLE001
                logger.warning("[KW] keyword index unavailable: %s", e)
                return None
        return _DEFAULT


def reciprocal_rank_fusion(ranked_lists: list[list[dict[str, Any]]], k: int = RRF_K,
                           weights: list[float] | None = None) -> list[dict[str, Any]]:
    """Fuse best-first result lists: ``score(d) = sum(w_i / (k + rank_i(d)))``.

    Results are dicts with a ``text`` key; the same memory found by both retrievers
    (normalised text equal) is merged.
    """
    weights = weights or [1.0] * len(ranked_lists)
    scores: dict[str, float] = {}
    first: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for w, results in zip(weights, ranked_lists, strict=False):
        for rank, r in enumerate(results or []):
            text = r.get("text") if isinstance(r, dict) else str(r)
            key = _norm(str(text or "")) or str(r.get("id") if isinstance(r, dict) else r)
            scores[key] = scores.get(key, 0.0) + w / (k + rank + 1)
            if key not in first:
                first[key] = dict(r) if isinstance(r, dict) else {"id": key, "text": str(r), "metadata": {}}
                order.append(key)
    fused = sorted(order, key=lambda key: scores[key], reverse=True)   # stable: ties keep first-seen order
    out = []
    for key in fused:
        item = first[key]
        item["rrf_score"] = scores[key]
        out.append(item)
    return out


def hybrid_search(query: str, limit: int, vector_fn: Callable[[str, int], list] | None,
                  keyword_index: KeywordIndex | None, k: int = RRF_K) -> list[dict[str, Any]]:
    """Keyword + vector hits fused with RRF. Either side failing degrades to the other one."""
    fetch = max(limit * 3, limit)
    vec: list = []
    kw: list = []
    if vector_fn is not None:
        try:
            vec = list(vector_fn(query, fetch) or [])
        except Exception as e:  # noqa: BLE001
            logger.debug("[HYBRID] vector side failed: %s", e)
    if keyword_index is not None:
        try:
            kw = keyword_index.search(query, fetch)
        except Exception as e:  # noqa: BLE001
            logger.debug("[HYBRID] keyword side failed: %s", e)
    if not kw:
        return vec[:limit]
    if not vec:
        return kw[:limit]
    return reciprocal_rank_fusion([kw, vec], k=k)[:limit]


def backfill(index: KeywordIndex | None = None, *, orch: Any = None, memory_manager: Any = None,
             vector_store: Any = None, awareness: Any = None) -> int:
    """One-time: index memories already stored before the keyword index existed.

    Not run at import. Pass an orchestrator (its ``memory_manager``, ``awareness`` and
    ``brain.vector_store`` are used) or the stores directly. Returns docs newly indexed.
    Conversation-category entries are skipped (they are chat logs, not facts).
    """
    index = index or get_default_index()
    if index is None:
        return 0
    if orch is not None:
        memory_manager = memory_manager or getattr(orch, "memory_manager", None)
        awareness = awareness or getattr(orch, "awareness", None)
        vector_store = vector_store or getattr(getattr(orch, "brain", None), "vector_store", None)
    added = 0

    def _add_all(items: Iterable[tuple[str, str, str, str]]):
        nonlocal added
        for doc_id, text, key, src in items:
            try:
                if index.add(doc_id, text, key=key, source=src):
                    added += 1
            except Exception as e:  # noqa: BLE001
                logger.debug("[KW] backfill add failed: %s", e)

    if memory_manager is not None:
        try:
            entries = list(getattr(memory_manager, "_entries", {}).values())
            items = []
            for e in entries:
                cat = getattr(getattr(e, "category", None), "name", "")
                if cat == "CONVERSATION" or getattr(e, "is_expired", False):
                    continue
                key, val = str(getattr(e, "key", "")), str(getattr(e, "value", ""))
                text = val if key.lower() in val.lower() else f"{key}: {val}"
                items.append((f"mm_{_norm_hash(key)[:12]}", text, key, "memory_manager"))
            _add_all(items)
        except Exception as e:  # noqa: BLE001
            logger.warning("[KW] backfill from memory_manager failed: %s", e)

    if awareness is not None and hasattr(awareness, "recall_facts"):
        try:
            facts = awareness.recall_facts() or []
            items = []
            for f in facts:
                text = f.get("fact") if isinstance(f, dict) else (f[0] if isinstance(f, (tuple, list)) else f)
                if text:
                    items.append((f"aw_{_norm_hash(str(text))[:12]}", str(text), "", "awareness"))
            _add_all(items)
        except Exception as e:  # noqa: BLE001
            logger.warning("[KW] backfill from awareness failed: %s", e)

    col = getattr(vector_store, "collection", None) if vector_store is not None else None
    if col is not None:
        try:
            offset, page = 0, 500
            while True:
                res = col.get(include=["documents"], limit=page, offset=offset)
                ids = res.get("ids", []) or []
                docs = res.get("documents", []) or []
                _add_all((i, d, "", "vector_store") for i, d in zip(ids, docs, strict=False) if d)
                if len(ids) < page:
                    break
                offset += page
        except Exception as e:  # noqa: BLE001
            logger.warning("[KW] backfill from vector store failed: %s", e)
    logger.info("[KW] backfill indexed %d memories", added)
    return added
