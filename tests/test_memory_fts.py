"""The FTS5 search index over memories stays in step with the table on every write path."""
import sqlite3

import pytest

from core.memory_manager import MemoryManager


@pytest.fixture
def mm(tmp_path, monkeypatch):
    monkeypatch.setattr(MemoryManager, "DB_PATH", str(tmp_path / "mem.db"))
    m = MemoryManager()
    if not getattr(m, "_fts_enabled", False):
        pytest.skip("SQLite built without FTS5")
    return m


def _fts_keys(path):
    with sqlite3.connect(path) as c:
        return {r[0] for r in c.execute("SELECT key FROM memories_fts")}


def test_remember_is_indexed_and_forget_removes_it(mm):
    mm.remember("favourite_colour", "teal")
    assert "favourite_colour" in mm._fts_rank_keys("teal")
    mm.forget("favourite_colour")
    assert mm._fts_rank_keys("teal") == set()
    assert "favourite_colour" not in _fts_keys(MemoryManager.DB_PATH)


def test_overwrite_leaves_one_row_with_the_new_value(mm):
    mm.remember("city", "paris")
    mm.remember("city", "berlin")
    assert mm._fts_rank_keys("paris") == set()
    assert mm._fts_rank_keys("berlin") == {"city"}


def test_rows_written_before_the_index_are_backfilled(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    monkeypatch.setattr(MemoryManager, "DB_PATH", path)
    MemoryManager()
    with sqlite3.connect(path) as c:                     # an older install: rows but no index
        c.execute("DROP TRIGGER memories_fts_ai")
        c.execute("INSERT INTO memories(key, value, category, timestamp) VALUES ('pet', '\"a cat named milo\"', 'facts', 0)")
        c.execute("DELETE FROM memories_fts")
    m2 = MemoryManager()
    assert "pet" in m2._fts_rank_keys("milo")


def test_direct_sql_delete_also_clears_the_index(mm):
    mm.remember("old_note", "expired thing")
    with sqlite3.connect(MemoryManager.DB_PATH) as c:    # the expiry path deletes with plain SQL
        c.execute("DELETE FROM memories WHERE key = 'old_note'")
    assert "old_note" not in _fts_keys(MemoryManager.DB_PATH)


def test_a_damaged_database_file_is_moved_aside_and_a_new_one_started(tmp_path, monkeypatch):
    bad = tmp_path / "mem.db"
    bad.write_bytes(b"this is not a sqlite database" * 200)
    monkeypatch.setattr(MemoryManager, "DB_PATH", str(bad))
    m = MemoryManager()                                   # used to raise DatabaseError: file is not a database
    assert m.remember("after_damage", "still works")
    assert m.recall("after_damage").value == "still works"
    kept = list(tmp_path.glob("mem.db.damaged-*"))
    assert kept and kept[0].read_bytes().startswith(b"this is not a sqlite database")   # nothing thrown away
