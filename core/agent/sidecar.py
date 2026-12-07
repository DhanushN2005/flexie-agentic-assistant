"""Starts and watches the Laya decision sidecar (training/laya_server.py) so ``FLEXIE_LAYA=shadow|on`` just works.

Laya lives in its own virtual environment (its packages must never touch the app's), so it runs as a separate process on
127.0.0.1. This module only does process housekeeping:

    * ``ensure_running()`` returns at once. If the sidecar is not up it starts it in the background (at most one attempt
      per ``RETRY_SECONDS``) and ``decision.decide`` simply returns None until it answers, so a command never waits for it;
    * it never starts anything unless the checkpoint folder exists and the URL points at this machine;
    * a random token is generated for the session unless ``FLEXIE_LAYA_TOKEN`` is set; it is passed to the child through
      the environment, never on the command line;
    * the child is stopped when Flexie exits (and exits on its own if Flexie dies: --parent-pid);
    * the child is light: below-normal priority, 2 CPU threads, model loaded on first use and unloaded after 5 idle minutes.

Settings (all optional):
    FLEXIE_LAYA_MODEL    checkpoint folder              default  training/out/laya-flexie
    FLEXIE_LAYA_PYTHON   interpreter of the Laya venv   default  .venv-train/Scripts/python(.exe)
    FLEXIE_LAYA_URL      default http://127.0.0.1:8765
    FLEXIE_LAYA_DEVICE   cpu keeps the GPU free (slower); default auto
    FLEXIE_LAYA_THREADS  CPU threads, default 2;  FLEXIE_LAYA_IDLE_MINUTES  unload after idle, default 5
"""
from __future__ import annotations

import atexit
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

logger = logging.getLogger("Flexie.Laya")

RETRY_SECONDS = 60.0
ROOT = Path(__file__).resolve().parents[2]

_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_last_attempt = 0.0


def model_dir() -> Path:
    return Path(os.environ.get("FLEXIE_LAYA_MODEL") or ROOT / "training" / "out" / "laya-flexie")


def python_exe() -> Path | None:
    env = os.environ.get("FLEXIE_LAYA_PYTHON")
    if env:
        return Path(env) if Path(env).exists() else None
    for rel in (".venv-train/Scripts/python.exe", ".venv-train/bin/python"):
        if (ROOT / rel).exists():
            return ROOT / rel
    return None


def available() -> bool:
    """True when a checkpoint is present (a missing one is the normal state before the model is installed)."""
    d = model_dir()
    return d.is_dir() and ((d / "config.json").exists() or any(d.glob("*.safetensors")))


def _url() -> str:
    return os.environ.get("FLEXIE_LAYA_URL", "http://127.0.0.1:8765").rstrip("/")


def _local(url: str) -> bool:
    return (urllib.parse.urlparse(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


def healthy(timeout: float = 0.3) -> bool:
    try:
        with urllib.request.urlopen(_url() + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def ensure_running(now: float | None = None) -> str:
    """'up' | 'starting' | 'unavailable' | 'waiting'. Never blocks, never raises."""
    global _proc, _last_attempt
    try:
        if healthy():
            return "up"
        if not _local(_url()) or not available():
            return "unavailable"
        py = python_exe()
        if py is None:
            return "unavailable"
        t = time.monotonic() if now is None else now
        with _lock:
            if _proc is not None and _proc.poll() is None:
                return "starting"                   # launched, still loading the model
            if t - _last_attempt < RETRY_SECONDS and _last_attempt:
                return "waiting"
            _last_attempt = t
            token = os.environ.get("FLEXIE_LAYA_TOKEN") or secrets.token_hex(16)
            os.environ["FLEXIE_LAYA_TOKEN"] = token
            port = str(urllib.parse.urlparse(_url()).port or 8765)
            env = dict(os.environ)
            kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
            _proc = subprocess.Popen([str(py), "-m", "training.laya_server", "--model", str(model_dir()), "--port", port, "--parent-pid", str(os.getpid())],
                                     cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, **kwargs)
            logger.info("[LAYA] sidecar starting (pid %s)", _proc.pid)
            return "starting"
    except Exception as e:  # noqa: BLE001
        logger.debug("laya sidecar start failed: %s", e)
        return "unavailable"


def stop() -> None:
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            try:
                _proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        _proc = None


atexit.register(stop)
