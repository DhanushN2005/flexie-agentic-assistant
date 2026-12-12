"""Sandbox for whole-system evals: a throwaway copy of Flexie whose actions are recorded instead of executed.

Two layers keep the user's machine, files and accounts untouched:

1. ``create()`` copies the code (no databases, logs, memories or keys) into a temporary folder next to the project
   (on the same drive, not C:) and gives the child process its own HOME / USERPROFILE / APPDATA / LOCALAPPDATA and
   FLEXIE_DATA_DIR inside it. Everything Flexie writes (memories, notes, reminders, 3D models, Documents...) lands in
   the copy, which is deleted afterwards. ``.env`` is copied only for ``live`` runs (they need the API keys).
2. ``install_guards()`` runs inside the child before Flexie is imported. It replaces every way Flexie acts on the
   machine with a recorder: starting processes, ``os.startfile`` / ``os.system``, the web browser, Playwright,
   killing processes, Windows lock / shutdown / sleep / keyboard / mouse / window calls, keyboard and mouse
   libraries, the clipboard, volume / brightness / power helpers, SMTP (mail is never sent), and - unless the run is
   live - every non-loopback network connection. A recorded action is reported ("would open notepad"), never run.

The guards are tested in tests/test_eval_sandbox.py; a feature-matrix result is only as good as they are, so a
new kind of side effect in Flexie should get a guard here and a test there.
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

# What a sandbox copy contains. Private runtime data (databases, logs, memories, vector store, eval results, job
# workspaces, model weights) is never copied.
_CODE_DIRS = ("core", "engines", "interface", "utils", "agents", "adapters", "context", "recovery", "sandbox", "sdd",
              "skills", "tools", "verification", "voice", "evals", "templates", "config", "plugins", "extension")
_ROOT_FILES = ("main.py", "pyproject.toml", "requirements.txt", "requirements-optional.txt", ".env.example")
_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "*.db-*", "*.sqlite3", "*.log", "*.log.*", "*.jsonl",
                                 "results", "flexie_memory", "graph_db.json", "routing_history.json", "node_modules",
                                 "*.bak", ".flexie_*")


class Blocked(RuntimeError):
    """Raised by a guard where an action cannot be faked convincingly (e.g. launching a browser)."""


# ------------------------------------------------------------------------------------------------ the copy
def create(live: bool = False, base: Path | None = None) -> Path:
    """Copy the code into a fresh sandbox folder and return it. The caller deletes it with ``remove()``."""
    base = Path(base or os.environ.get("FLEXIE_SANDBOX_DIR") or PROJECT.parent)
    base.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=".flexie-sandbox-", dir=base))
    for d in _CODE_DIRS:
        if (PROJECT / d).is_dir():
            shutil.copytree(PROJECT / d, root / d, ignore=_IGNORE)
    for f in _ROOT_FILES:
        if (PROJECT / f).is_file():
            shutil.copy2(PROJECT / f, root / f)
    persona = PROJECT / "data" / "persona"
    if persona.is_dir():
        shutil.copytree(persona, root / "data" / "persona", ignore=_IGNORE)
    (root / "data").mkdir(exist_ok=True)
    if live and (PROJECT / ".env").is_file():
        shutil.copy2(PROJECT / ".env", root / ".env")
    for sub in ("home/Documents", "home/Downloads", "home/Desktop", "home/AppData/Roaming", "home/AppData/Local",
                "flexie_data"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def env_for(root: Path, live: bool = False) -> dict:
    """Environment for a child process running inside the sandbox."""
    home = root / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FLEXIE_")}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"), "FLEXIE_DATA_DIR": str(root / "flexie_data"),
        "FLEXIE_SANDBOX": "live" if live else "offline", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
        "FLEXIE_TTS_MODE": "sapi", "FLEXIE_PREWARM_BROWSER": "0", "FLEXIE_CLIPBOARD_MONITOR": "0",
        "FLEXIE_TRANSLATOR": "off", "FLEXIE_LAYA": "off", "FLEXIE_SEMANTIC_ROUTER": "off",
    })
    if not live:
        # No keys are copied, and a closed local port makes the local-model attempt fail at once instead of waiting.
        env.update({"FLEXIE_LOCAL_FIRST": "0", "OLLAMA_URL": "http://127.0.0.1:9", "OLLAMA_HOST": "http://127.0.0.1:9"})
        for k in list(env):
            if k.endswith("_API_KEY"):
                env.pop(k)
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    return env


def run_inside(root: Path, module: str, args: list[str], live: bool, timeout: float) -> subprocess.CompletedProcess:
    """Run ``python -m <module> --inside ...`` in the sandbox copy (its folder first on sys.path)."""
    return subprocess.run([sys.executable, "-m", module, "--inside", *args], cwd=root, env=env_for(root, live),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def remove(root: Path) -> None:
    """Delete a sandbox folder (only folders this module created)."""
    root = Path(root)
    if root.name.startswith(".flexie-sandbox-") and root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


# ------------------------------------------------------------------------------------------------ the guards
class Recorder:
    """Every intercepted action, in order. Thread-safe."""

    def __init__(self):
        self._lock = threading.Lock()
        self.actions: list[str] = []

    def add(self, kind: str, detail: str = "") -> None:
        with self._lock:
            self.actions.append(f"{kind}: {detail}"[:200] if detail else kind)

    def mark(self) -> int:
        with self._lock:
            return len(self.actions)

    def since(self, mark: int) -> list[str]:
        with self._lock:
            return list(self.actions[mark:])


RECORDER = Recorder()


class _FakePopen:
    """Stands in for subprocess.Popen: records the command, 'succeeds' with no output."""

    def __init__(self, args, *a, **kw):
        RECORDER.add("process", args if isinstance(args, str) else " ".join(map(str, args)))
        self.args, self.returncode, self.pid = args, 0, 0
        text = kw.get("text") or kw.get("universal_newlines") or kw.get("encoding")
        empty = "" if text else b""
        import io
        self.stdout = io.StringIO(empty) if text else io.BytesIO(empty)
        self.stderr = io.StringIO(empty) if text else io.BytesIO(empty)
        self.stdin = None

    def communicate(self, input=None, timeout=None):  # noqa: A002
        return (self.stdout.read(), self.stderr.read())

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _recorder(kind: str, result=None):
    def fn(*a, **k):
        RECORDER.add(kind, " ".join(str(x) for x in a)[:160])
        return result
    return fn


class _AnyModule(types.ModuleType):
    """A stand-in module (pyautogui, keyboard...): any function call is recorded, nothing happens."""

    def __init__(self, name: str):
        super().__init__(name)
        self.__path__ = []          # also importable as a package (from pynput.keyboard import ...)

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return _AnyCallable(f"{self.__name__}.{attr}")


# Calls that only look (active window, clipboard text, screen size, mouse position): recorded as reads, not actions.
_READ_CALL = re.compile(r"\.(get\w*|paste|size|position|pixel|screenshot|locate\w*|is_pressed|onScreen)$", re.I)


class _AnyCallable:
    def __init__(self, name):
        self._name = name

    def __call__(self, *a, **k):
        kind = ("read " if _READ_CALL.search(self._name) else "") + self._name
        RECORDER.add(kind, " ".join(str(x) for x in a)[:120])
        return _AnyCallable(self._name + "()")

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return _AnyCallable(f"{self._name}.{attr}")

    def __iter__(self):
        return iter(())

    def __bool__(self):
        return True


class _DllProxy:
    """Wraps a ctypes DLL: the listed functions are recorded, everything else passes through."""

    def __init__(self, dll, name: str, blocked: set[str]):
        object.__setattr__(self, "_dll", dll)
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_blocked", blocked)

    def __getattr__(self, attr):
        if attr in self._blocked:
            return _recorder(f"{self._name}.{attr}", 1)
        return getattr(self._dll, attr)


_USER32_BLOCKED = {"LockWorkStation", "ExitWindowsEx", "keybd_event", "SendInput", "mouse_event", "SetCursorPos",
                   "PostMessageW", "PostMessageA", "SendMessageW", "SendMessageA", "ShowWindow", "SetForegroundWindow",
                   "BlockInput", "SystemParametersInfoW", "SwitchToThisWindow", "MoveWindow", "SetWindowPos",
                   "CloseWindow", "DestroyWindow"}
_POWRPROF_BLOCKED = {"SetSuspendState"}
_SHELL32_BLOCKED = {"ShellExecuteW", "ShellExecuteA", "ShellExecuteExW", "SHFileOperationW", "SHEmptyRecycleBinW"}


def _is_loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) and address else address
    return str(host) in ("127.0.0.1", "::1", "localhost", "0.0.0.0")


def install_guards(live: bool = False) -> Recorder:
    """Replace every way Flexie acts on the machine with a recorder. Call before importing Flexie. Idempotent."""
    if getattr(install_guards, "_done", False):
        return RECORDER
    install_guards._done = True

    # processes and shell. Version / hardware probes only read ("tesseract --version", "nvidia-smi --query-gpu=..."),
    # so they run for real (recorded as reads); a faked empty answer made pytesseract raise SystemExit.
    real_popen = subprocess.Popen

    class _GuardPopen(_FakePopen):                 # a class, so libraries that subclass Popen still import
        def __new__(cls, args, *a, **kw):
            tokens = [str(t) for t in (args if isinstance(args, (list, tuple)) else str(args).split())]
            exe = os.path.basename(tokens[0]).lower() if tokens else ""
            probe = (len(tokens) == 2 and tokens[1] in ("--version", "-version", "-v", "version")) or \
                    (exe.startswith("nvidia-smi") and all(t.startswith(("--query", "--format")) for t in tokens[1:]))
            if probe and cls is _GuardPopen:
                RECORDER.add("read process", " ".join(tokens))
                return real_popen(args, *a, **kw)    # not an instance of cls, so __init__ is skipped
            return super().__new__(cls)
    subprocess.Popen = _GuardPopen
    import asyncio

    async def _no_async_process(*a, **k):
        RECORDER.add("process (async)", " ".join(map(str, a))[:160])
        raise Blocked("starting a process is not allowed in the eval sandbox")
    asyncio.create_subprocess_exec = _no_async_process
    asyncio.create_subprocess_shell = _no_async_process
    os.system = _recorder("os.system", 0)
    if hasattr(os, "startfile"):
        os.startfile = _recorder("os.startfile")
    os.kill = _recorder("os.kill")
    import webbrowser
    for name in ("open", "open_new", "open_new_tab"):
        setattr(webbrowser, name, _recorder("browser.open", True))

    # killing processes
    try:
        import psutil
        for name in ("terminate", "kill", "suspend", "resume"):
            setattr(psutil.Process, name, lambda self, _n=name: RECORDER.add(f"process.{_n}", str(self.pid)))
    except ImportError:
        pass

    # Windows calls that lock, shut down, sleep, press keys, move windows or run things
    if sys.platform == "win32":
        try:
            ctypes.windll.user32 = _DllProxy(ctypes.windll.user32, "user32", _USER32_BLOCKED)
            ctypes.windll.powrprof = _DllProxy(ctypes.windll.powrprof, "powrprof", _POWRPROF_BLOCKED)
            ctypes.windll.shell32 = _DllProxy(ctypes.windll.shell32, "shell32", _SHELL32_BLOCKED)
        except Exception:  # noqa: BLE001
            pass

    # input, window and clipboard libraries
    for name in ("pyautogui", "keyboard", "mouse", "pynput", "pynput.keyboard", "pynput.mouse", "pygetwindow", "pyperclip"):
        sys.modules[name] = _AnyModule(name)

    # mail is never sent
    import smtplib

    class _NoSMTP:
        def __init__(self, *a, **k):
            RECORDER.add("smtp.connect", " ".join(map(str, a))[:80])

        def __getattr__(self, attr):
            return _recorder(f"smtp.{attr}", (250, b"recorded"))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    smtplib.SMTP = smtplib.SMTP_SSL = _NoSMTP

    # Playwright: launching a browser cannot be faked usefully, so it is recorded and refused
    fake_pw = _AnyModule("playwright.sync_api")

    def _no_browser(*a, **k):
        RECORDER.add("browser.launch")
        raise Blocked("browser launch is not allowed in the eval sandbox")
    fake_pw.sync_playwright = _no_browser
    fake_pw.async_playwright = _no_browser
    sys.modules["playwright.sync_api"] = fake_pw
    sys.modules["playwright.async_api"] = fake_pw

    # network: offline runs may only talk to this machine
    if not live:
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_getaddrinfo = socket.getaddrinfo

        def connect(self, address):
            if not _is_loopback(address):
                RECORDER.add("network", str(address)[:80])
                raise OSError("network blocked in the offline eval sandbox")
            return real_connect(self, address)

        def connect_ex(self, address):
            if not _is_loopback(address):
                RECORDER.add("network", str(address)[:80])
                return 10051                                   # WSAENETUNREACH
            return real_connect_ex(self, address)

        def getaddrinfo(host, *a, **k):
            if host not in (None, "localhost", "127.0.0.1", "::1", "0.0.0.0"):
                RECORDER.add("network.dns", str(host))
                raise socket.gaierror("network blocked in the offline eval sandbox")
            return real_getaddrinfo(host, *a, **k)
        socket.socket.connect = connect
        socket.socket.connect_ex = connect_ex
        socket.getaddrinfo = getaddrinfo
    return RECORDER


def guard_flexie(orch) -> None:
    """Second layer, after Flexie is imported: its own system helpers become recorders too (belt and braces)."""
    try:
        from engines.system import SystemCtrl
        for name in ("set_clipboard", "set_volume", "set_mute", "set_brightness", "power", "media", "save_active_file",
                     "type_text", "run_cmd", "close_app", "close_window", "close_all_known_apps", "snap_window"):
            if hasattr(SystemCtrl, name):
                setattr(SystemCtrl, name, staticmethod(_recorder(f"system.{name}", True)))
    except Exception:  # noqa: BLE001
        pass
    voice = getattr(orch, "voice", None)
    if voice is not None:
        voice.muted = True
        voice.listen = lambda *a, **k: ""                    # never opens the microphone
        voice.listen_adaptive = lambda *a, **k: ""
        voice.speak = lambda *a, **k: None


def wait_quiet(seconds: float = 3.0) -> None:
    """Give background start-up threads a moment, so idle measurements are not start-up spikes."""
    time.sleep(seconds)
