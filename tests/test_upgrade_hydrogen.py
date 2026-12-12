"""Verification tests for upgrade-hydrogen branch features."""
from __future__ import annotations

import numpy as np
import pytest

from core.agent.loop import parse_action, parse_action_with_error
from core.agent.schemas import validate_action_dict
from core.memory_manager import MemoryCategory, MemoryManager
from core.semantic_router import _NOT_A_REQUEST, LocalSemanticRouter, enabled


class _MockEmbedder:
    def embed(self, texts):
        vecs = []
        for t in texts:
            v = np.zeros(384, dtype=np.float32)
            for idx, ch in enumerate(t.lower()):
                v[ord(ch) % 384] += 1.0 + (idx % 3) * 0.1
            norm = np.linalg.norm(v) or 1.0
            vecs.append(v / norm)
        return vecs


def test_agent_action_schema_validation():
    assert validate_action_dict({"tool": "mail_search", "args": {"q": "bank"}}) is not None
    assert validate_action_dict({"final": "Done."}) == {"final": "Done.", "args": {}}
    assert validate_action_dict({"chat": True}) == {"chat": True, "args": {}}
    # Reject ambiguous payloads setting multiple kinds
    assert validate_action_dict({"tool": "a", "final": "b"}) is None
    assert validate_action_dict({}) is None
    assert parse_action('```json\n{"ask": "Which email?"}\n```')["ask"] == "Which email?"
    act, err = parse_action_with_error('{"tool": "x", "final": "y"}')
    assert act is None and "exactly one" in err


def test_memory_manager_fts_and_vec_enabled(tmp_path, monkeypatch):
    db = str(tmp_path / "mem.db")
    monkeypatch.setattr(MemoryManager, "DB_PATH", db)
    mm = MemoryManager()
    try:
        assert mm._fts_enabled is True
        try:
            import sqlite_vec  # noqa: F401  (optional package)
            assert mm._vec_enabled is True
            assert mm.enable_vector_search(embedder=_MockEmbedder()) is True
        except ImportError:
            assert mm._vec_enabled is False
        assert mm.remember("fav_editor", "User prefers VS Code", category=MemoryCategory.PREFERENCES)
        if mm._vec_enabled:
            assert "fav_editor" in mm._vec_rank_keys("User prefers VS Code")
        hits = mm.search("editor")
        assert any(h.key == "fav_editor" for h in hits)
        if mm._vec_enabled:
            assert mm.forget("fav_editor") is True
            assert "fav_editor" not in mm._vec_rank_keys("User prefers VS Code")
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
    import sys
    if "torch" in sys.modules:
        pytest.skip("Avoid Windows onnxruntime+torch DLL conflict in shared test process")
    pytest.importorskip("fastembed")
    sr = LocalSemanticRouter(threshold=0.55, cache_dir=tmp_path)
    if not sr.warmup():
        pytest.skip("FastEmbed model download unavailable offline")
    assert sr.is_ready()
    intent, score = sr.route("turn the sound down a bit")
    assert intent == "media" and score >= 0.55
    intent2, score2 = sr.route("catch me up on my day")
    assert intent2 == "daily_briefing" and score2 >= 0.55
