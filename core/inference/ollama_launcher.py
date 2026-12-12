"""Start the local Ollama server when Flexie needs it and it is not running ("ollama serve", hidden).

Only for an Ollama on THIS computer (localhost / 127.0.0.1): a remote URL is never touched. Only when Ollama is
installed: nothing is downloaded. It listens on 127.0.0.1 (the address in Flexie's settings), never on the
network. At most one attempt per minute. FLEXIE_OLLAMA_AUTOSTART=0 turns it off.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse

logger = logging.getLogger("Flexie.OllamaLauncher")

_last_attempt = 0.0
_RETRY_GAP = 60.0


def enabled() -> bool:
    return os.environ.get("FLEXIE_OLLAMA_AUTOSTART", "1").strip().lower() not in ("0", "off", "false", "no")


def _is_local(base: str) -> bool:
    host = (urlparse(base).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def find_ollama() -> str | None:
    """The installed ollama executable, or None."""
    found = shutil.which("ollama")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    for cand in (os.path.join(local, "Programs", "Ollama", "ollama.exe"),
                 os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Ollama", "ollama.exe")):
        if cand and os.path.isfile(cand):
            return cand
    return None


def _up(base: str, timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{base}/api/tags"), timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def ensure_running(base: str | None = None, wait: float = 10.0) -> tuple[bool, str]:
    """(running, message). Starts ``ollama serve`` when it is installed, local and not answering."""
    global _last_attempt
    if base is None:
        from core.inference.ollama import ollama_base_url
        base = ollama_base_url()
    base = base.rstrip("/")
    if _up(base):
        return True, "Ollama is running."
    if not enabled():
        return False, "Ollama is not running (auto-start is off)."
    if not _is_local(base):
        return False, "Ollama is set to another computer, so I can't start it from here."
    exe = find_ollama()
    if exe is None:
        return False, "Ollama isn't installed on this computer."
    if time.time() - _last_attempt < _RETRY_GAP:
        return False, "Ollama is still not answering; I tried to start it a moment ago."
    _last_attempt = time.time()
    port = urlparse(base).port or 11434
    env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{port}")          # this computer only, never the network
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen([exe, "serve"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except OSError as e:
        return False, f"I couldn't start Ollama: {e}"
    logger.info("Started 'ollama serve' on 127.0.0.1:%d", port)
    deadline = time.time() + wait
    while time.time() < deadline:
        if _up(base):
            try:
                from core.inference import ollama as _o
                _o._HEALTH.pop(base, None)                          # the 30 s "unreachable" cache is stale now
            except Exception:  # noqa: BLE001
                pass
            return True, "I started Ollama."
        time.sleep(0.5)
    return False, "I started Ollama, but it isn't answering yet. Give it a few seconds."
