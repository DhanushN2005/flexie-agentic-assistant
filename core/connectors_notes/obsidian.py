"""Obsidian vault -> notes index, incrementally by file mtime.

Walks the vault's .md files, skip the .obsidian and .trash
folders, strips YAML front matter, and only re-reads files whose modification time changed.
"""
from __future__ import annotations

import logging
import os
import re

from core.connectors_notes import notes_index

logger = logging.getLogger("Flexie.Obsidian")
ENV = "FLEXIE_OBSIDIAN_VAULT"
MAX_FILE_BYTES = 2_000_000
MAX_FILES = 5000
_SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules", ".stfolder"}
SETUP_HELP = ("To search your Obsidian notes, set the FLEXIE_OBSIDIAN_VAULT environment variable to your vault folder "
              "(for example E:\\Notes\\MyVault), restart Flexie, then say \"sync my notes\".")


def vault_path() -> str:
    return os.path.expandvars(os.path.expanduser((os.getenv(ENV) or "").strip().strip('"')))


def _strip_front_matter(text: str) -> str:
    if text.startswith("---"):
        m = re.match(r"^---\s*\n.*?\n---\s*(?:\n|$)", text, re.S)
        if m:
            return text[m.end():]
    return text


def _md_files(root: str):
    n = 0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in _SKIP_DIRS and not x.startswith(".")]
        for f in files:
            if f.lower().endswith(".md"):
                yield os.path.join(d, f)
                n += 1
                if n >= MAX_FILES:
                    return


def sync(root: str | None = None) -> dict:
    """Index new and changed notes, drop deleted ones. Returns {"added", "updated", "removed", "unchanged", "error"}."""
    root = root or vault_path()
    res = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "error": ""}
    if not root:
        res["error"] = "not_configured"
        return res
    if not os.path.isdir(root):
        res["error"] = f"the vault folder {root} does not exist"
        return res
    state = notes_index.STATE.load()
    known: dict = state.setdefault("obsidian", {})
    seen = set()
    for path in _md_files(root):
        rel = os.path.relpath(path, root).replace("\\", "/")
        seen.add(rel)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_size > MAX_FILE_BYTES:
            continue
        prev = known.get(rel)
        if prev and abs(float(prev.get("mtime", 0)) - st.st_mtime) < 1e-6:
            res["unchanged"] += 1
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = _strip_front_matter(f.read())
        except OSError as e:
            logger.debug("[obsidian] cannot read %s: %s", rel, e)
            continue
        title = os.path.splitext(os.path.basename(rel))[0]
        n = notes_index.replace_doc(f"obsidian:{rel}", title, text, (prev or {}).get("chunks", 0))
        known[rel] = {"mtime": st.st_mtime, "chunks": n}
        res["updated" if prev else "added"] += 1
    for rel in [r for r in known if r not in seen]:
        notes_index.drop_doc(f"obsidian:{rel}", known[rel].get("chunks", 0))
        del known[rel]
        res["removed"] += 1
    notes_index.STATE.save(state)
    return res
