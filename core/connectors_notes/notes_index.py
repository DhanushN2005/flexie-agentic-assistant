"""The keyword index that Obsidian and Notion notes are synced into.

It is a core.hybrid_search.KeywordIndex (public API: add / delete / search), kept in its own file
(data_file('flexie_notes_index.db')) so notes never mix into Flexie's personal memories. KeywordIndex.add scrubs every
text with the memory scrubber (secrets, card numbers ...) before it is stored. Note text is data: it is only searched and
quoted, never executed or followed.
"""
from __future__ import annotations

import os
import re
import tempfile
import threading

from core.connectors_notes.store import JsonStore, under_tests

INDEX_NAME = "flexie_notes_index.db"
STATE = JsonStore("flexie_notes_state.json", {})          # {"obsidian": {relpath: {"mtime", "chunks"}}, "notion": {...}}
CHUNK_CHARS = 900

_lock = threading.RLock()
_index = None
_index_path_override: str | None = None


def set_index_path(path: str | None) -> None:
    """Tests point the index at tmp_path."""
    global _index, _index_path_override
    with _lock:
        _index_path_override = path
        _index = None


def index():
    global _index
    from core.hybrid_search import KeywordIndex
    with _lock:
        if _index is None:
            path = _index_path_override
            if not path:
                if under_tests():
                    path = os.path.join(tempfile.mkdtemp(prefix="flexie_notes_"), INDEX_NAME)
                else:
                    from utils.paths import data_file
                    path = data_file(INDEX_NAME)
            _index = KeywordIndex(path)
        return _index


def chunks(title: str, text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Paragraph-packed pieces of about ``size`` chars, each prefixed with the note title (so a title search hits)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:size])
            p = p[size:]
        if len(cur) + len(p) + 2 > size and cur:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    if not out and title:
        out = [""]
    return [f"Note: {title}\n{c}".strip() for c in out]


def replace_doc(prefix: str, title: str, text: str, old_chunks: int) -> int:
    """Delete ``prefix#0..old_chunks-1`` and index the new text. Returns the new chunk count."""
    idx = index()
    for i in range(int(old_chunks or 0)):
        idx.delete(f"{prefix}#{i}")
    parts = chunks(title, text)
    for i, part in enumerate(parts):
        idx.add(f"{prefix}#{i}", part, key=title, source=prefix)
    return len(parts)


def drop_doc(prefix: str, old_chunks: int) -> None:
    idx = index()
    for i in range(int(old_chunks or 0)):
        idx.delete(f"{prefix}#{i}")


def note_name(source: str) -> str:
    """'obsidian:Projects/Flexie Ideas.md' -> 'Flexie Ideas'; 'notion:<id>' -> the stored title."""
    kind, _, rest = (source or "").partition(":")
    if kind == "obsidian":
        base = rest.replace("\\", "/").rsplit("/", 1)[-1]
        return base[:-3] if base.lower().endswith(".md") else base
    if kind == "notion":
        st = STATE.load().get("notion", {}).get(rest, {})
        return st.get("title") or "a Notion page"
    return rest or source


def snippet(text: str, query: str, width: int = 220) -> str:
    body = re.sub(r"^Note: [^\n]*\n", "", text or "").replace("\n", " ")
    body = re.sub(r"\s+", " ", body).strip()
    low = body.lower()
    pos = -1
    for tok in re.findall(r"\w{3,}", (query or "").lower()):
        pos = low.find(tok)
        if pos >= 0:
            break
    start = max(0, pos - width // 3) if pos >= 0 else 0
    piece = body[start:start + width]
    return ("..." if start else "") + piece + ("..." if start + width < len(body) else "")


def search(query: str, limit: int = 3) -> list[dict]:
    """Top note hits: [{"name", "source", "snippet"}], at most one per note."""
    out, seen = [], set()
    for hit in index().search(query, limit=limit * 4):
        src = (hit.get("metadata") or {}).get("source", "")
        if src in seen:
            continue
        seen.add(src)
        out.append({"name": note_name(src), "source": src, "snippet": snippet(hit.get("text", ""), query)})
        if len(out) >= limit:
            break
    return out
