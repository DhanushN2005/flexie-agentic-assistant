"""One place where add-on features plug into Flexie, so they never have to edit the router, dispatcher or catalogue.

A feature module in ``core/features/`` calls ``register(...)`` at import time with:

* ``intent``     - a new intent name (must not clash with an existing one);
* ``handler``    - ``handler(orch, command_text) -> bool`` (True when it answered);
* ``patterns``   - regexes (matched on the lower-cased command) with a confidence, checked by the router BEFORE the
                   generic rules, so a feature's own phrasings win;
* ``summary`` / ``effect`` / ``online`` / ``example`` - its line in the agent's capability catalogue
  (effect: "read", "write", "irreversible" or "send"; irreversible and send always ask the user first).

``load_all()`` imports every module in ``core/features`` once. A feature that fails to import is logged and skipped:
one broken add-on never stops Flexie.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger("Flexie.Features")

_EFFECTS = ("read", "write", "irreversible", "send")


@dataclass
class Feature:
    intent: str
    handler: Callable
    patterns: list = field(default_factory=list)          # [(compiled regex, confidence)]
    summary: str = ""
    effect: str = "write"
    online: bool = False
    example: str = ""


_FEATURES: dict[str, Feature] = {}
_STARTUP: list = []                                          # [(name, fn(orch))] run once when Flexie starts
_lock = threading.RLock()
_loaded = False
_started = False


def register(intent: str, handler: Callable, patterns=(), summary: str = "", effect: str = "write",
             online: bool = False, example: str = "") -> Feature:
    if effect not in _EFFECTS:
        raise ValueError(f"effect must be one of {_EFFECTS}")
    compiled = [(re.compile(p, re.I) if isinstance(p, str) else p, float(c)) for p, c in patterns]
    feat = Feature(intent, handler, compiled, summary, effect, online, example)
    with _lock:
        _FEATURES[intent] = feat
    return feat


def on_startup(name: str, fn: Callable) -> None:
    """Run ``fn(orch)`` once when Flexie starts (background loops: proactive alerts, chat bots, monitors).

    ``fn`` must return quickly (start its own daemon thread) and must not raise; failures are logged and skipped.
    """
    with _lock:
        _STARTUP.append((name, fn))


def start_all(orch) -> list[str]:
    """Called once by the orchestrator at start. Returns the names that started."""
    global _started
    load_all()
    with _lock:
        if _started:
            return []
        _started = True
        hooks = list(_STARTUP)
    ok = []
    for name, fn in hooks:
        try:
            fn(orch)
            ok.append(name)
        except Exception as e:  # noqa: BLE001
            logger.warning("feature startup %s failed and is skipped: %s", name, e)
    return ok


def load_all() -> list[str]:
    """Import every module in core/features once. Returns the registered intents."""
    global _loaded
    with _lock:
        if _loaded:
            return list(_FEATURES)
        _loaded = True
    try:
        import core.features as pkg
    except Exception as e:  # noqa: BLE001
        logger.debug("no core.features package: %s", e)
        return []
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name.startswith("_"):
            continue
        try:
            name = f"core.features.{mod.name}"
            if name in sys.modules:
                importlib.reload(sys.modules[name])     # after a reset its register() calls must run again
            else:
                importlib.import_module(name)
        except Exception as e:  # noqa: BLE001
            logger.warning("feature %s failed to load and is skipped: %s", mod.name, e)
    return list(_FEATURES)


def features() -> list[Feature]:
    load_all()
    with _lock:
        return list(_FEATURES.values())


def get(intent: str) -> Feature | None:
    load_all()
    return _FEATURES.get(intent)


def match(cmd: str):
    """(intent, confidence) of the best feature pattern for ``cmd``, or None."""
    best = None
    for f in features():
        for rx, conf in f.patterns:
            if rx.search(cmd or "") and (best is None or conf > best[1]):
                best = (f.intent, conf)
    return best


def dispatch(orch, intent: str, command: str):
    """Run a feature's handler. Returns None when ``intent`` is not a feature (normal dispatch continues)."""
    f = get(intent)
    if f is None:
        return None
    try:
        return bool(f.handler(orch, command))
    except Exception as e:  # noqa: BLE001
        logger.exception("feature %s failed", intent)
        try:
            orch.speak(f"Sorry, that didn't work: {str(e)[:120]}")
        except Exception:  # noqa: BLE001
            pass
        return True


def _reset_for_tests() -> None:
    global _loaded, _started
    with _lock:
        _FEATURES.clear()
        _STARTUP.clear()
        _loaded = False
        _started = False
