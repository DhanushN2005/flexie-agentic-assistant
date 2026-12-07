"""The user's coding style and preferences, as one block every coding path puts in front of its model.

What the user told Flexie once ("I prefer TypeScript", "always use type hints", "for all my projects use tabs",
"never use jQuery") is stored in ``PreferenceStore`` (data/preferences.db). Before this module only the chat path read it,
so a new project built by the job pipeline, by the agent loop or by a delegated Claude Code / Antigravity run ignored it.
Now they all call ``block()``:

    agent loop            -> core/agent/loop.py        (system prompt of every step of a coding request)
    own build jobs        -> core/jobs/planner.py + generator.py (stack choice and every generated file)
    delegated coding CLIs -> core/coding_agents.py      (FRAME of the first prompt; follow-ups resume the same session)

Rules the block gives the model: follow these unless the new request says otherwise; the request always wins; do not
mention the list; never put personal details (name, city, role) into the project, only style / tooling / stack choices.
Nothing leaves the PC except inside the prompt of the model the user already uses; secrets never reach the store.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger("Flexie.CodingProfile")

MAX_ITEMS = 8
MAX_CHARS = 140

# A stored fact is a coding preference when it names a language, tool, style or practice (or is an explicit coding fact).
_CODING = re.compile(
    r"\b(?:code|coding|program\w*|develop\w*|software|project|projects|app|apps|repo|repository|stack|framework|library|libraries|"
    r"python|javascript|typescript|node|react|vue|angular|svelte|next\.?js|flask|django|fastapi|express|java|kotlin|swift|rust|golang|go\s+lang|c\+\+|c#|"
    r"php|ruby|sql|sqlite|postgres\w*|mongo\w*|html|css|tailwind|bootstrap|jquery|vite|webpack|npm|pip|poetry|venv|docker|git|github|"
    r"tabs?|spaces?|indent\w*|semicolons?|quotes|camel\s*case|snake\s*case|naming|names?|variables?|functions?|classes|class|"
    r"type\s*hints?|typed|types|docstrings?|comments?|readme|tests?|testing|pytest|unittest|jest|lint\w*|format\w*|black|prettier|ruff|eslint|"
    r"dark\s+(?:mode|theme)|light\s+(?:mode|theme)|responsive|accessib\w*|folder|structure|architecture|oop|async|dependenc\w*|"
    r"vs\s?code|vscode|pycharm|vim|neovim|editor|ide|terminal|commit\w*|branch\w*|pull\s+request|"
    r"clean|simple|minimal|verbose|short\s+functions?|error\s+handling|logging)\b", re.I)
# Facts that are plainly not about code even when a stray word matches ("Prefers short answers", "Name is X", music, units...).
_NOT_CODING = re.compile(r"^(?:name\s+is|lives\s+in|favou?rite\s+(?:song|music|artist|movie|food|colou?r)|likes\s+(?:music|songs?))\b", re.I)
_CODING_REQUEST = re.compile(
    r"\b(?:code|coding|script|program|app|application|website|web\s?site|web\s?page|page|dashboard|api|endpoint|bot|game|tool|cli|"
    r"function|class|module|component|bug|fix|refactor|debug|implement|build|create|make|develop|compile|deploy|test|tests|"
    r"python|javascript|typescript|react|flask|django|html|css|sql|repo|project|vs\s?code|vscode|claude\s+code|antigravity)\b", re.I)

_store = None


def set_store(store) -> None:
    """Point the module at the orchestrator's live PreferenceStore (also used by tests)."""
    global _store
    _store = store


def _get_store():
    global _store
    if _store is None:
        try:
            from core.preferences import PreferenceStore
            _store = PreferenceStore()
        except Exception as e:  # noqa: BLE001 - no store, no preferences; coding must still work
            logger.debug("preference store unavailable: %s", e)
            return None
    return _store


def is_coding_request(text: str) -> bool:
    return bool(_CODING_REQUEST.search(text or ""))


def preferences(task: str = "", store=None, limit: int = MAX_ITEMS) -> list[str]:
    """The stored facts that apply to code, most used first. Never raises."""
    store = store or _get_store()
    if store is None:
        return []
    try:
        rows = store.all()
    except Exception as e:  # noqa: BLE001
        logger.debug("preferences unreadable: %s", e)
        return []
    picked = []
    for p in rows:
        text = " ".join(str(p.get("text", "")).split())
        if not text or _NOT_CODING.match(text):
            continue
        if p.get("topic") == "editor" or text.lower().startswith("coding preference") or _CODING.search(text):
            picked.append((p.get("hits") or 1, p.get("updated") or 0, text))
    picked.sort(key=lambda r: (-r[0], -r[1]))
    seen, out = set(), []
    for _hits, _upd, text in picked:
        key = text.lower()
        if key not in seen:
            seen.add(key)
            out.append(text[:MAX_CHARS])
    return out[:limit]


def block(task: str = "", store=None, heading: str = "USER'S CODING PREFERENCES") -> str:
    """Text to append to a coding prompt, or "" when the user has stated none."""
    items = preferences(task, store=store)
    if not items:
        return ""
    lines = "\n".join("- " + i.replace("\n", " ") for i in items)
    return (f"\n\n{heading} (learned from earlier projects and conversations; apply them to this project unless the request "
            "says otherwise; the request always wins; do not recite this list; use them only for style, tools and stack, never put "
            "personal details into the project):\n" + lines)


def plain_block(task: str = "", store=None) -> str:
    """Single-line variant for prompts that cannot hold newlines (the delegated CLIs go through one argv string)."""
    items = preferences(task, store=store)
    if not items:
        return ""
    return (" The user's coding preferences from earlier projects (follow them unless the task says otherwise): "
            + "; ".join(i.rstrip(". ") for i in items) + ".")
