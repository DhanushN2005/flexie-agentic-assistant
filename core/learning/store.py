"""data/learning.db: corrections, skills, reflections. One shared WAL SQLite file (utils/sqlite_util), bounded and expiring.

Only core/learning modules write here, and only after core/learning/policy.py said yes. Preferences stay in
data/preferences.db (core/preferences.py); the caps, the secret rule and the Settings > Memory list are shared.
"""
from __future__ import annotations

import json
import threading
import time

from core.learning import policy
from utils.paths import data_file
from utils.sqlite_util import fast_connect

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, phrase TEXT NOT NULL, tokens TEXT NOT NULL, embedding BLOB,
        capability TEXT NOT NULL, args TEXT, count INTEGER DEFAULT 1, confirmed INTEGER DEFAULT 0,
        created REAL, last_used REAL, source TEXT)""",
    """CREATE TABLE IF NOT EXISTS skills (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, triggers TEXT NOT NULL, steps TEXT NOT NULL,
        created REAL, last_used REAL, uses INTEGER DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS reflections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, step_key TEXT NOT NULL, lesson TEXT NOT NULL, tokens TEXT,
        used INTEGER DEFAULT 0, helped INTEGER DEFAULT 0, created REAL, last_used REAL)""",
)
TABLES = ("corrections", "skills", "reflections")
_COLUMNS = {
    "corrections": "id, phrase, capability, args, count, confirmed, last_used, source",
    "skills": "id, name, triggers, steps, last_used, uses",
    "reflections": "id, step_key, lesson, used, helped, last_used",
}


class LearningStore:
    def __init__(self, path: str | None = None):
        self.path = path or data_file("learning.db")
        self._lock = threading.RLock()
        with self._lock:
            conn = fast_connect(self.path)
            for stmt in _SCHEMA:
                conn.execute(stmt)
            conn.commit()
        self.on_change = None

    # ------------------------------------------------------------ helpers
    def _q(self, sql: str, args: tuple = ()):
        with self._lock:
            return fast_connect(self.path).execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            conn = fast_connect(self.path)
            n = conn.execute(sql, args).rowcount
            conn.commit()
        return n or 0

    def _changed(self):
        cb = self.on_change
        if cb:
            try:
                cb()
            except Exception:  # noqa: BLE001 - a listener must never break learning
                pass

    def _trim(self, table: str, cap: int):
        """Keep the newest/most-used ``cap`` rows."""
        order = {"corrections": "confirmed ASC, count ASC, last_used ASC", "skills": "uses ASC, last_used ASC",
                 "reflections": "helped ASC, last_used ASC"}[table]
        extra = self._q(f"SELECT COUNT(*) FROM {table}")[0][0] - cap
        if extra > 0:
            self._x(f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} ORDER BY {order} LIMIT ?)", (extra,))

    def counts(self) -> dict[str, int]:
        return {t: self._q(f"SELECT COUNT(*) FROM {t}")[0][0] for t in TABLES}

    # ------------------------------------------------------------ corrections
    def add_correction(self, phrase: str, capability: str, args: dict | None, source: str, confirmed: bool = False) -> dict:
        """Insert, or count another sighting of the same phrase -> capability. Returns the row."""
        norm = policy.normalise(phrase)
        toks = policy.tokens(phrase)
        now = time.time()
        with self._lock:
            rows = self._q("SELECT id, count, confirmed, capability FROM corrections WHERE phrase = ?", (norm,))
            for rid, count, was_confirmed, cap in rows:
                if cap == capability:
                    count += 1
                    ok = int(bool(was_confirmed) or confirmed or count >= policy.CONFIRMATIONS_NEEDED)
                    self._x("UPDATE corrections SET count = ?, confirmed = ?, last_used = ? WHERE id = ?", (count, ok, now, rid))
                    self._changed()
                    return {"id": rid, "count": count, "confirmed": bool(ok), "new": False}
            # a different capability for the same phrase replaces the old, unconfirmed or not: the user just said it was wrong
            self._x("DELETE FROM corrections WHERE phrase = ?", (norm,))
            self._x("INSERT INTO corrections (phrase, tokens, capability, args, count, confirmed, created, last_used, source) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (norm, " ".join(sorted(toks)), capability, json.dumps(args) if args else None, 1, int(confirmed), now, now, source))
            rid = self._q("SELECT id FROM corrections WHERE phrase = ?", (norm,))[0][0]
            self._trim("corrections", policy.MAX_CORRECTIONS)
        self._changed()
        return {"id": rid, "count": 1, "confirmed": bool(confirmed), "new": True}

    def confirm_correction(self, rid: int) -> bool:
        n = self._x("UPDATE corrections SET confirmed = 1, last_used = ? WHERE id = ?", (time.time(), int(rid)))
        if n:
            self._changed()
        return bool(n)

    def confirmed_corrections(self) -> list[dict]:
        rows = self._q("SELECT id, phrase, tokens, capability, args, count FROM corrections WHERE confirmed = 1")
        return [{"id": r[0], "phrase": r[1], "tokens": frozenset(r[2].split()), "capability": r[3],
                 "args": json.loads(r[4]) if r[4] else None, "count": r[5]} for r in rows]

    def touch_correction(self, rid: int):
        self._x("UPDATE corrections SET last_used = ? WHERE id = ?", (time.time(), int(rid)))

    # ------------------------------------------------------------ skills
    def add_skill(self, name: str, triggers: list[str], steps: list[str]) -> int:
        now = time.time()
        with self._lock:
            self._x("DELETE FROM skills WHERE lower(name) = lower(?)", (name,))
            self._x("INSERT INTO skills (name, triggers, steps, created, last_used, uses) VALUES (?,?,?,?,?,0)",
                    (name, json.dumps(triggers), json.dumps(steps), now, now))
            rid = self._q("SELECT id FROM skills WHERE lower(name) = lower(?)", (name,))[0][0]
            self._trim("skills", policy.MAX_SKILLS)
        self._changed()
        return rid

    def skills(self) -> list[dict]:
        return [{"id": r[0], "name": r[1], "triggers": json.loads(r[2]), "steps": json.loads(r[3]), "last_used": r[4], "uses": r[5]}
                for r in self._q("SELECT id, name, triggers, steps, last_used, uses FROM skills ORDER BY last_used DESC")]

    def touch_skill(self, rid: int):
        self._x("UPDATE skills SET uses = uses + 1, last_used = ? WHERE id = ?", (time.time(), int(rid)))

    # ------------------------------------------------------------ reflections
    def add_reflection(self, step_key: str, lesson: str) -> bool:
        now = time.time()
        with self._lock:
            if self._q("SELECT 1 FROM reflections WHERE step_key = ? AND lower(lesson) = lower(?)", (step_key, lesson)):
                return False
            self._x("INSERT INTO reflections (step_key, lesson, tokens, used, helped, created, last_used) VALUES (?,?,?,0,0,?,?)",
                    (step_key, lesson, " ".join(sorted(policy.tokens(lesson))), now, now))
            self._trim("reflections", policy.MAX_REFLECTIONS)
        self._changed()
        return True

    def reflections_for(self, step_key: str, limit: int = 2) -> list[dict]:
        rows = self._q("SELECT id, lesson, used, helped FROM reflections WHERE step_key = ? ORDER BY helped DESC, last_used DESC LIMIT ?",
                       (step_key, limit))
        return [{"id": r[0], "lesson": r[1], "used": r[2], "helped": r[3]} for r in rows]

    def mark_reflection_used(self, rid: int):
        self._x("UPDATE reflections SET used = used + 1, last_used = ? WHERE id = ?", (time.time(), int(rid)))

    def reflection_outcome(self, rid: int, ok: bool):
        """The step the lesson was shown for finished. A lesson used 3 times without the step ever succeeding is dropped."""
        if ok:
            self._x("UPDATE reflections SET helped = helped + 1, last_used = ? WHERE id = ?", (time.time(), int(rid)))
        else:
            n = self._x("DELETE FROM reflections WHERE id = ? AND used >= 3 AND helped = 0", (int(rid),))
            if n:
                self._changed()

    # ------------------------------------------------------------ expiry / visibility / forgetting
    def expire(self, now: float | None = None) -> int:
        cutoff = policy.expiry_cutoff(now)
        n = self._x("DELETE FROM reflections WHERE last_used < ?", (cutoff,))
        n += self._x("DELETE FROM corrections WHERE confirmed = 0 AND last_used < ?", (cutoff,))
        if n:
            self._changed()
        return n

    def snapshot(self) -> dict:
        """Everything learned, as plain data for Settings > Memory."""
        return {
            "corrections": [dict(zip(("id", "phrase", "capability", "args", "count", "confirmed", "last_used", "source"), r, strict=True))
                            for r in self._q(f"SELECT {_COLUMNS['corrections']} FROM corrections ORDER BY last_used DESC LIMIT 200")],
            "skills": [{"id": s["id"], "name": s["name"], "steps": s["steps"], "uses": s["uses"]} for s in self.skills()],
            "reflections": [dict(zip(("id", "step_key", "lesson", "used", "helped", "last_used"), r, strict=True))
                            for r in self._q(f"SELECT {_COLUMNS['reflections']} FROM reflections ORDER BY last_used DESC LIMIT 100")],
        }

    def delete(self, table: str, rid: int) -> bool:
        if table not in TABLES:
            return False
        n = self._x(f"DELETE FROM {table} WHERE id = ?", (int(rid),))
        if n:
            self._changed()
        return bool(n)

    def forget_matching(self, text: str) -> dict[str, int]:
        """Per-table counts removed. A match is a case-insensitive substring in the text, phrase, name, steps or lesson,
        or the same capability / step key being named."""
        needle = (text or "").strip().lower()
        if not needle:
            return {}
        like = f"%{needle.replace('%', '').replace('_', '')}%"
        out = {
            "corrections": self._x("DELETE FROM corrections WHERE lower(phrase) LIKE ? OR lower(capability) = ?", (like, needle)),
            "skills": self._x("DELETE FROM skills WHERE lower(name) LIKE ? OR lower(triggers) LIKE ? OR lower(steps) LIKE ?", (like, like, like)),
            "reflections": self._x("DELETE FROM reflections WHERE lower(lesson) LIKE ? OR lower(step_key) = ?", (like, needle)),
        }
        if any(out.values()):
            self._changed()
        return {k: v for k, v in out.items() if v}

    def clear(self) -> dict[str, int]:
        out = {t: self._x(f"DELETE FROM {t}") for t in TABLES}
        if any(out.values()):
            self._changed()
        return out
