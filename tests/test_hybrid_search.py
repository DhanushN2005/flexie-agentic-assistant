"""Hybrid (keyword + vector) memory recall: FTS5/BM25 ranking, RRF, forget, fallbacks."""
import os
import sqlite3
from types import SimpleNamespace

import pytest

from core import hybrid_search as hs
from core.hybrid_search import KeywordIndex, backfill, hybrid_search, reciprocal_rank_fusion
from core.memory_facade import MemoryFacade

DOCS = [
    ("d1", "My sister's name is Priya"),
    ("d2", "Dentist appointment on 2026-03-14 at Indiranagar"),
    ("d3", "Email subject: Quarterly invoice ZX-4471 overdue"),
    ("d4", "I prefer dark mode in every app"),
    ("d5", "The user likes Carnatic music and filter coffee"),
]


@pytest.fixture(params=["fts", "bm25"])
def index(request, tmp_path):
    use_fts = request.param == "fts"
    if use_fts and not hs.fts5_available():
        pytest.skip("sqlite3 has no FTS5")
    ki = KeywordIndex(str(tmp_path / "kw.db"), use_fts=use_fts)
    for doc_id, text in DOCS:
        assert ki.add(doc_id, text)
    return ki


def test_exact_tokens_are_found_and_ranked(index):
    assert index.search("Priya", 3)[0]["id"] == "d1"
    assert index.search("what's on 2026-03-14", 3)[0]["id"] == "d2"
    assert index.search("invoice ZX-4471", 3)[0]["id"] == "d3"
    hits = index.search("dark mode coffee", 5)
    assert {h["id"] for h in hits} == {"d4", "d5"}
    assert index.search("the and of", 5) == []   # stop words only: nothing


def test_more_matching_terms_rank_higher(index):
    index.add("d6", "Priya Priya birthday party with Priya")
    ids = [h["id"] for h in index.search("Priya birthday", 5)]
    assert ids[0] == "d6" and "d1" in ids


def test_duplicate_text_not_indexed_twice(index):
    assert index.add("other", "my sister's NAME is   priya!") is False
    assert index.count() == len(DOCS)


def test_secrets_are_scrubbed_before_indexing(tmp_path):
    ki = KeywordIndex(str(tmp_path / "kw.db"))
    ki.add("s", "my api key is sk-abcdefghijklmnopqrstuvwxyz123456")
    with sqlite3.connect(ki.path) as con:
        stored = " ".join(r[0] for r in con.execute("SELECT text FROM kw_docs"))
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in stored
    assert ki.search("abcdefghijklmnopqrstuvwxyz123456", 3) == []


def test_forget_matching_removes_text_from_disk(index):
    assert index.forget_matching("priya") == 1
    assert index.search("Priya", 5) == []
    with sqlite3.connect(index.path) as con:
        assert con.execute("SELECT COUNT(*) FROM kw_docs WHERE text LIKE '%Priya%'").fetchone()[0] == 0
        if index.use_fts:
            assert con.execute("SELECT COUNT(*) FROM kw_fts WHERE kw_fts MATCH 'priya'").fetchone()[0] == 0


def test_rrf_merges_and_rewards_agreement():
    kw = [{"id": "a", "text": "alpha"}, {"id": "b", "text": "beta"}]
    vec = [{"id": "x", "text": "Beta"}, {"id": "c", "text": "gamma"}]
    fused = reciprocal_rank_fusion([kw, vec], k=60)
    assert fused[0]["text"].lower() == "beta"           # found by both
    assert fused[0]["rrf_score"] == pytest.approx(1 / 62 + 1 / 61)
    assert [f["text"] for f in fused[1:]] == ["alpha", "gamma"]
    assert len(fused) == 3


def test_hybrid_falls_back_when_vector_raises(index):
    def boom(q, n):
        raise RuntimeError("chroma down")
    hits = hybrid_search("Priya", 3, boom, index)
    assert hits and hits[0]["id"] == "d1"


def test_hybrid_falls_back_when_keyword_raises():
    bad = SimpleNamespace(search=lambda q, n: (_ for _ in ()).throw(RuntimeError("db locked")))
    vec = [{"id": "v", "text": "vector hit"}]
    assert hybrid_search("x", 3, lambda q, n: vec, bad) == vec


def _facade(tmp_path, vs=None):
    ki = KeywordIndex(str(tmp_path / "facade_kw.db"))
    orch = SimpleNamespace(memory_manager=None, memory_system=None, awareness=None, memory=None,
                           brain=SimpleNamespace(vector_store=vs) if vs is not None else None, keyword_index=ki)
    return MemoryFacade(orch), ki


def test_facade_write_indexes_and_forget_removes(tmp_path):
    f, ki = _facade(tmp_path)
    assert "keyword_index" in f.remember_fact("sister", "Priya", raw_fact="my sister's name is Priya")
    assert f.search("Priya")[0]["text"] == "my sister's name is Priya"
    report = f.forget("priya")
    assert report.removed.get("keyword_index") == 1
    assert f.search("Priya") == [] and ki.count() == 0


def test_facade_forget_matches_key_too(tmp_path):
    f, ki = _facade(tmp_path)
    f.remember_fact("sister name", "Priya", raw_fact="Priya")
    f.forget("sister")
    assert ki.count() == 0


def test_facade_search_falls_back_when_vector_raises(tmp_path):
    def boom(q, limit=3):
        raise RuntimeError("chroma down")
    vs = SimpleNamespace(search_episodes_vector=boom, add_episode=lambda *a, **k: None)
    f, _ki = _facade(tmp_path, vs)
    f.remember_fact("invoice", "ZX-4471", raw_fact="Invoice ZX-4471 is overdue")
    assert f.search("ZX-4471")[0]["text"] == "Invoice ZX-4471 is overdue"


def test_facade_search_vector_only_when_hybrid_module_breaks(tmp_path, monkeypatch):
    vec = [{"id": "v", "text": "from chroma"}]
    vs = SimpleNamespace(search_episodes_vector=lambda q, limit=3: vec)
    f, _ki = _facade(tmp_path, vs)
    monkeypatch.setattr(hs, "hybrid_search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")))
    assert f.search("anything") == vec


def test_vector_store_search_episodes_is_hybrid(tmp_path):
    from unittest.mock import MagicMock

    from core.vector_store import VectorStore
    vs = VectorStore.__new__(VectorStore)
    vs.logger = MagicMock()
    vs.collection = MagicMock()
    vs.rag_available = True
    vs._consec_errors, vs._cooldown_until, vs._pending = 0, 0.0, []
    vs.keyword_index = KeywordIndex(str(tmp_path / "vs_kw.db"))
    vs.collection.query.return_value = {"ids": [["c1"]], "documents": [["semantic neighbour"]], "metadatas": [[{}]]}
    vs.add_episode("e1", "Flight PNR QX7Z2B to Delhi")
    out = vs.search_episodes("PNR QX7Z2B", limit=3)
    assert [o["text"] for o in out][:1] == ["Flight PNR QX7Z2B to Delhi"]
    assert "semantic neighbour" in [o["text"] for o in out]
    vs.collection.get.return_value = {"ids": [], "documents": []}
    vs.forget_matching("qx7z2b")
    assert vs.keyword_index.count() == 0
    vs.collection.query.side_effect = RuntimeError("boom")    # vector broken: keyword still answers
    vs.add_episode("e2", "Wedding on 12 May")
    assert vs.search_episodes("May", 3)[0]["text"] == "Wedding on 12 May"


def test_backfill_indexes_existing_memories(tmp_path):
    from core.memory_manager import MemoryCategory
    ki = KeywordIndex(str(tmp_path / "bf.db"))
    entries = {
        "car": SimpleNamespace(key="car", value="red Swift", category=MemoryCategory.FACTS, is_expired=False),
        "chat": SimpleNamespace(key="c", value="hello there", category=MemoryCategory.CONVERSATION, is_expired=False),
    }
    col = SimpleNamespace(get=lambda include, limit, offset: {"ids": ["v1"], "documents": ["Met Arjun at PyCon"]})
    orch = SimpleNamespace(memory_manager=SimpleNamespace(_entries=entries), awareness=None,
                           brain=SimpleNamespace(vector_store=SimpleNamespace(collection=col)))
    assert backfill(ki, orch=orch) == 2
    assert backfill(ki, orch=orch) == 0          # idempotent
    assert ki.search("Swift", 3)[0]["text"] == "car: red Swift"
    assert ki.search("Arjun", 3) and ki.search("hello", 3) == []


def test_default_index_uses_env_path_not_real_data(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_KEYWORD_INDEX_DB", str(tmp_path / "env.db"))
    ki = hs.get_default_index()
    assert os.path.abspath(ki.path) == os.path.abspath(str(tmp_path / "env.db"))
    monkeypatch.setenv("FLEXIE_HYBRID_SEARCH", "off")
    assert hs.get_default_index() is None
