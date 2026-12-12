"""Verification tests for upgrade-hydrogen branch features."""
from __future__ import annotations

import pytest

from core.agent.loop import parse_action
from core.agent.schemas import validate_action_dict
from core.memory_manager import MemoryCategory, MemoryManager
from core.semantic_router import _NOT_A_REQUEST, LocalSemanticRouter, enabled


def test_agent_action_schema_validation():
    assert validate_action_dict({"tool": "mail_search", "args": {"q": "bank"}}) is not None
    assert validate_action_dict({"final": "Done."}) == {"final": "Done.", "args": {}}
    assert validate_action_dict({"chat": True}) == {"chat": True, "args": {}}
    # Reject ambiguous payloads setting multiple kinds
    assert validate_action_dict({"tool": "a", "final": "b"}) is None
    assert validate_action_dict({}) is None
    assert parse_action('```json\n{"ask": "Which email?"}\n```')["ask"] == "Which email?"


def test_memory_manager_fts_and_vec_enabled(tmp_path, monkeypatch):
    db = str(tmp_path / "mem.db")
    monkeypatch.setattr(MemoryManager, "DB_PATH", db)
    mm = MemoryManager()
    try:
        assert mm._fts_enabled is True
        try:
            import sqlite_vec  # noqa: F401  (optional package)
            assert mm._vec_enabled is True
        except ImportError:
            assert mm._vec_enabled is False
        assert mm.remember("fav_editor", "User prefers VS Code", category=MemoryCategory.PREFERENCES)
        hits = mm.search("editor")
        assert any(h.key == "fav_editor" for h in hits)
    finally:
        if getattr(mm, "_db_cache", None):
            mm._db_cache[1].close()


def test_semantic_router_is_off_by_default_and_skips_negations(monkeypatch):
    monkeypatch.delenv("FLEXIE_SEMANTIC_ROUTER", raising=False)
    assert enabled() is False
    for text in ("don't mute the speakers", "what does mute do", "do not open chrome"):
        assert _NOT_A_REQUEST.search(text), text
    assert not _NOT_A_REQUEST.search("turn the sound down a bit")


def test_semantic_router_warmup_and_paraphrase(tmp_path):
    pytest.importorskip("fastembed")
    sr = LocalSemanticRouter(threshold=0.55, cache_dir=tmp_path)
    if not sr.warmup():
        pytest.skip("FastEmbed model download unavailable offline")
    assert sr.is_ready()
    intent, score = sr.route("turn the sound down a bit")
    assert intent == "media" and score >= 0.55
    intent2, score2 = sr.route("catch me up on my day")
    assert intent2 == "daily_briefing" and score2 >= 0.55
