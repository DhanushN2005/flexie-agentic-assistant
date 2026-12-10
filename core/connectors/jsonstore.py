"""A tiny JSON file with an atomic save, used for feature state (VIP list, proactive alert settings).

Under pytest (PYTEST_CURRENT_TEST set) and with no explicit path, the data lives in memory only, so tests never touch
the real files in the data folder (same guard as core/persist_state.py).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time

logger = logging.getLogger("Flexie.Connectors")


def under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


class JsonFile:
    def __init__(self, name: str, default):
        self.name = name
        self.default = default
        self.path_override: str | None = None        # tests point this at a tmp path
        self._mem = None
        self._lock = threading.RLock()

    def path(self) -> str | None:
        if self.path_override:
            return self.path_override
        if under_pytest():
            return None
        from utils.paths import data_file
        return data_file(self.name)

    def reset_memory(self) -> None:
        with self._lock:
            self._mem = None

    def load(self):
        with self._lock:
            p = self.path()
            if p is None:
                return copy.deepcopy(self._mem if self._mem is not None else self.default)
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return copy.deepcopy(self.default)
            if not isinstance(data, type(self.default)):
                return copy.deepcopy(self.default)
            return data

    def save(self, data) -> bool:
        with self._lock:
            p = self.path()
            if p is None:
                self._mem = copy.deepcopy(data)
                return True
            tmp = p + ".tmp"
            for attempt in range(3):
                try:
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=1, default=str)
                    os.replace(tmp, p)
                    return True
                except OSError as e:
                    logger.debug("save %s failed (%s), retrying", self.name, e)
                    time.sleep(0.2 * (attempt + 1))
            return False
