"""Tiny JSON stores under data_file(...). Under pytest they stay in memory unless a test points them at a tmp path,
so tests never touch the real data files (same guard as core/persist_state.py)."""
from __future__ import annotations

import copy
import json
import logging
import os
import threading

logger = logging.getLogger("Flexie.Store")


def under_tests() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


class JsonStore:
    def __init__(self, name: str, default):
        self.name = name
        self.default = default
        self.path_override: str | None = None
        self._mem = None
        self._lock = threading.RLock()

    def path(self) -> str | None:
        if self.path_override:
            return self.path_override
        if under_tests():
            return None
        from utils.paths import data_file
        return data_file(self.name)

    def load(self):
        with self._lock:
            p = self.path()
            if p is None:
                return copy.deepcopy(self._mem if self._mem is not None else self.default)
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, type(self.default)):
                    return data
            except FileNotFoundError:
                pass
            except Exception as e:  # noqa: BLE001
                logger.warning("[store] %s unreadable, starting fresh: %s", self.name, e)
            return copy.deepcopy(self.default)

    def save(self, data) -> None:
        with self._lock:
            p = self.path()
            if p is None:
                self._mem = copy.deepcopy(data)
                return
            d = os.path.dirname(os.path.abspath(p))
            os.makedirs(d, exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, p)

    def reset(self) -> None:
        with self._lock:
            self._mem = None
            self.path_override = None
