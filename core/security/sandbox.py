"""Subprocess sandbox (no Docker) for code and commands that an AI chose or wrote.

A minimal, secret-free environment, a working
folder inside the project, a hard timeout that kills the whole tree, and capped output. On Windows the child is
also put in a Job Object.

``run_sandboxed(argv, cwd, timeout, allow_network=False, max_output=...)`` runs ``argv`` (never through a shell) and
returns a ``SandboxResult`` (``returncode`` / ``stdout`` / ``stderr`` like ``subprocess.CompletedProcess``).

What it ENFORCES
  * Windows Job Object (pywin32 ``win32job`` when importable, otherwise ctypes): memory cap for the whole tree
    (default 1 GB), active-process cap (default 32), kill-on-close. The child is created suspended, put in the job,
    then resumed, so not even its first grandchild escapes the job. When the run ends (or times out) the job is
    terminated, which kills every process still in it.
  * Environment: built from ``core.jobs.process.scrubbed_env`` (allowlist) and then stripped again of any name
    that looks like ``*_KEY``, ``*_TOKEN``, ``*SECRET*``, ``*PASSWORD*``. Flexie's API keys are never inherited.
  * Working folder: must exist, must be inside ``root`` (the Flexie project folder by default) and must not be a
    system location.
  * Timeout: the job is terminated and ``core.jobs.process.kill_process_tree`` runs as a backup.
  * Output: written to temp files (a grandchild cannot block a pipe), the child is killed when it writes more than
    ``OUTPUT_KILL_BYTES``, and at most ``max_output`` characters (the tail) are returned.

What it CANNOT enforce (be honest about it)
  * Network: blocking network access per process needs admin rights (Windows Firewall rules / WFP) or an
    AppContainer, so it is NOT blocked. With ``allow_network=False`` the child gets ``HTTP(S)_PROXY`` /
    ``ALL_PROXY`` pointed at a dead local port plus ``PIP_NO_INDEX`` / ``NPM_CONFIG_OFFLINE``: well-behaved tools
    (pip, npm, requests, urllib, curl) fail fast, but a program that opens raw sockets or ignores proxies is not
    stopped.
  * Files: the child runs as the same Windows user, so it can read and write whatever that user can. The working
    folder is checked; the paths the child opens are not (``core.security.file_policy`` covers Flexie's own
    file tools, not arbitrary child processes).
  * Disk use of temp output is bounded only by ``OUTPUT_KILL_BYTES`` and the timeout.
  * On other platforms there is no Job Object; ``RLIMIT_AS`` and a new session are used instead.

``FLEXIE_SANDBOX=0`` turns the sandbox off at the call sites (they fall back to their old plain subprocess run).
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

logger = logging.getLogger("Flexie.Sandbox")

_IS_WIN = sys.platform == "win32"

DEFAULT_MEMORY_MB = 1024
DEFAULT_MAX_PROCESSES = 32
DEFAULT_MAX_OUTPUT = 64_000           # characters returned per stream (the tail)
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 900.0
OUTPUT_KILL_BYTES = 32 * 1024 * 1024  # a child writing more than this is killed
BLOCKED_PROXY = "http://127.0.0.1:9"  # discard port: connections are refused at once

_SECRET_ENV = re.compile(r"(_KEY$|_KEY_|^KEY$|APIKEY|_TOKEN$|_TOKEN_|^TOKEN$|SECRET|PASSWORD|PASSWD|^FLEXIE_PASS$|"
                         r"CREDENTIAL)", re.IGNORECASE)
_KEEP_ENV = frozenset({"PATH", "PATHEXT", "COMSPEC"})

# Windows constants
_CREATE_SUSPENDED = 0x00000004
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9


class SandboxError(ValueError):
    """The run was refused before anything started (bad argv, bad working folder)."""


def enabled() -> bool:
    """Call sites use the sandbox unless ``FLEXIE_SANDBOX`` is 0/off/false/no."""
    return os.getenv("FLEXIE_SANDBOX", "1").strip().lower() not in ("0", "off", "false", "no")


# ------------------------------------------------------------------------------------------------ environment
def is_secret_env_name(name: str) -> bool:
    up = (name or "").upper()
    return up not in _KEEP_ENV and bool(_SECRET_ENV.search(up))


def sandbox_env(allow_network: bool = False, extra: dict | None = None, base: dict | None = None) -> dict[str, str]:
    """A minimal child environment with no API keys; with ``allow_network=False`` also the proxy soft block."""
    from core.jobs.process import scrubbed_env
    env = {k: v for k, v in scrubbed_env(base=base).items() if not is_secret_env_name(k)}
    for k, v in (extra or {}).items():
        if not is_secret_env_name(str(k)):
            env[str(k)] = str(v)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if not allow_network:
        names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
        if not _IS_WIN:                                     # Windows env names are case-insensitive: one copy only
            names += ("http_proxy", "https_proxy", "all_proxy")
        for k in [k for k in env if k.upper() in ("NO_PROXY",)]:
            env.pop(k)
        for k in names:
            env[k] = BLOCKED_PROXY
        env["NO_PROXY"] = "localhost,127.0.0.1,::1"         # local dev servers still work
        env["PIP_NO_INDEX"] = "1"
        env["NPM_CONFIG_OFFLINE"] = "true"
        env["FLEXIE_SANDBOX_NETWORK"] = "blocked"
    return env


def resolve_cwd(cwd: str | None = None, root: str | None = None) -> str:
    """The working folder: an existing folder inside ``root`` (the Flexie project by default), never a system one."""
    from utils.path_jail import is_system_location, project_root
    base = os.path.realpath(os.path.abspath(root or project_root()))
    real = os.path.realpath(os.path.abspath(cwd or base))
    if not os.path.isdir(real):
        raise SandboxError(f"working folder does not exist: {cwd!r}")
    if is_system_location(real):
        raise SandboxError(f"working folder is a system location: {real!r}")
    try:
        inside = os.path.commonpath([os.path.normcase(real), os.path.normcase(base)]) == os.path.normcase(base)
    except ValueError:
        inside = False
    if not inside:
        raise SandboxError(f"working folder {real!r} is outside {base!r}")
    return real


# ------------------------------------------------------------------------------------------------ job objects
class _Job:
    """A Windows Job Object with a tree memory cap, an active-process cap and kill-on-close."""

    def __init__(self, memory_mb: int = DEFAULT_MEMORY_MB, max_processes: int = DEFAULT_MAX_PROCESSES):
        self.handle = None
        self.backend = ""
        flags = (_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                 | _JOB_OBJECT_LIMIT_JOB_MEMORY | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
        mem = int(memory_mb) * 1024 * 1024
        procs = max(1, int(max_processes))
        try:
            import win32job  # type: ignore[import-not-found]
            h = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(h, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] = flags
            info["BasicLimitInformation"]["ActiveProcessLimit"] = procs
            info["JobMemoryLimit"] = mem
            win32job.SetInformationJobObject(h, win32job.JobObjectExtendedLimitInformation, info)
            self.handle, self.backend = h, "pywin32"
            return
        except ImportError:
            pass
        except Exception as e:  # noqa: BLE001
            logger.debug("win32job job object failed, trying ctypes: %s", e)
        self.handle = _ctypes_job(flags, mem, procs)
        self.backend = "ctypes" if self.handle else ""

    def assign(self, process_handle) -> bool:
        if not self.handle:
            return False
        try:
            if self.backend == "pywin32":
                import win32job  # type: ignore[import-not-found]
                win32job.AssignProcessToJobObject(self.handle, int(process_handle))
                return True
            k32 = _kernel32()
            return bool(k32.AssignProcessToJobObject(self.handle, int(process_handle)))
        except Exception as e:  # noqa: BLE001
            logger.warning("could not put the sandboxed process in its job object: %s", e)
            return False

    def terminate(self, code: int = 1) -> None:
        if not self.handle:
            return
        with contextlib.suppress(Exception):
            if self.backend == "pywin32":
                import win32job  # type: ignore[import-not-found]
                win32job.TerminateJobObject(self.handle, code)
            else:
                _kernel32().TerminateJobObject(self.handle, code)

    def close(self) -> None:
        h, self.handle = self.handle, None
        if not h:
            return
        with contextlib.suppress(Exception):
            if self.backend == "pywin32":
                h.Close()
            else:
                _kernel32().CloseHandle(h)


_K32 = None


def _kernel32():
    global _K32
    if _K32 is None:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.restype = wintypes.BOOL
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.restype = wintypes.BOOL
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.restype = wintypes.BOOL
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.CloseHandle.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        _K32 = k
    return _K32


def _ctypes_job(flags: int, mem: int, procs: int):
    try:
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes",
                                                       "WriteBytes", "OtherBytes")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k = _kernel32()
        h = k.CreateJobObjectW(None, None)
        if not h:
            return None
        info = EXTENDED()
        info.Basic.LimitFlags = flags
        info.Basic.ActiveProcessLimit = procs
        info.JobMemoryLimit = mem
        if not k.SetInformationJobObject(h, _JobObjectExtendedLimitInformation, ctypes.byref(info),
                                         ctypes.sizeof(info)):
            k.CloseHandle(h)
            return None
        return h
    except Exception as e:  # noqa: BLE001
        logger.warning("could not create a job object: %s", e)
        return None


def _resume(process_handle) -> bool:
    """Resume a process created with CREATE_SUSPENDED (Popen closes the thread handle, so resume the process)."""
    try:
        import ctypes
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        return ntdll.NtResumeProcess(ctypes.c_void_p(int(process_handle))) == 0
    except Exception as e:  # noqa: BLE001
        logger.warning("could not resume the sandboxed process: %s", e)
        return False


# Jobs of long-lived processes started elsewhere (contain()); kept so the job outlives this call.
_LIVE_JOBS: dict[int, tuple] = {}


def contain(proc, memory_mb: int = DEFAULT_MEMORY_MB, max_processes: int = DEFAULT_MAX_PROCESSES) -> bool:
    """Put an already started ``subprocess.Popen`` (for example a game an agent wrote) into a capped Job Object.

    Unlike ``run_sandboxed`` the process was not started suspended, so anything it spawned before this call is not
    covered. The job is closed (killing what is left in it) when Flexie exits or when a later call finds that the
    process has ended. Returns True when the process is now in a job.
    """
    if not _IS_WIN or not enabled():
        return False
    handle = getattr(proc, "_handle", None)
    if handle is None:
        return False
    for pid, (p, job) in list(_LIVE_JOBS.items()):           # tidy up jobs of processes that have ended
        with contextlib.suppress(Exception):
            if p.poll() is not None:
                job.close()
                _LIVE_JOBS.pop(pid, None)
    job = _Job(memory_mb, max_processes)
    if not job.assign(handle):
        job.close()
        return False
    _LIVE_JOBS[proc.pid] = (proc, job)
    return True


# ------------------------------------------------------------------------------------------------ running
@dataclass
class SandboxResult:
    args: list
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    cancelled: bool = False
    truncated: bool = False
    output_overflow: bool = False
    contained: bool = False          # True when the child ran inside a Job Object
    network_blocked: bool = False    # the proxy soft block was applied (see module docstring)
    duration: float = 0.0
    notes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.cancelled


def _read_capped(f, limit: int) -> tuple[str, bool]:
    try:
        f.flush()
        size = f.seek(0, os.SEEK_END)
        cut = size > limit * 4
        f.seek(max(0, size - limit * 4))
        text = f.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return "", False
    if len(text) > limit:
        return text[-limit:], True
    return text, cut


def _posix_limits(memory_mb: int):
    def apply():  # pragma: no cover - POSIX only
        with contextlib.suppress(Exception):
            import resource
            lim = int(memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
    return apply


def _audit(argv, cwd, result: SandboxResult, source: str) -> None:
    try:
        from core.security import audit_log
        outcome = ("timeout" if result.timed_out else "cancelled" if result.cancelled
                   else "ok" if result.returncode == 0 else f"exit {result.returncode}")
        audit_log.record("sandbox.run", source=source, result=outcome,
                         detail=" ".join(str(a) for a in argv)[:300], cwd=cwd,
                         contained=result.contained, network_blocked=result.network_blocked,
                         seconds=round(result.duration, 2))
    except Exception as e:  # noqa: BLE001
        logger.debug("audit of sandboxed run failed: %s", e)


def run_sandboxed(argv, cwd: str | None = None, timeout: float = DEFAULT_TIMEOUT, allow_network: bool = False,
                  max_output: int = DEFAULT_MAX_OUTPUT, *, root: str | None = None,
                  memory_mb: int = DEFAULT_MEMORY_MB, max_processes: int = DEFAULT_MAX_PROCESSES,
                  env_extra: dict | None = None, source: str = "agent", audit: bool = True,
                  poll: float = 0.05) -> SandboxResult:
    """Run ``argv`` (a list, never a shell string) in the sandbox and wait for it (see the module docstring).

    Raises ``SandboxError`` when refused before start and ``FileNotFoundError`` / ``OSError`` when the program
    cannot be started (same as ``subprocess.run``). A timeout does NOT raise: ``result.timed_out`` is True.
    """
    if isinstance(argv, (str, bytes)) or not argv or not all(isinstance(a, str) for a in argv):
        raise SandboxError("argv must be a non-empty list of strings (no shell command lines)")
    argv = list(argv)
    real_cwd = resolve_cwd(cwd, root)
    timeout = min(max(0.1, float(timeout)), MAX_TIMEOUT)
    max_output = max(256, int(max_output))
    env = sandbox_env(allow_network=allow_network, extra=env_extra)
    result = SandboxResult(args=argv, returncode=-1, network_blocked=not allow_network)

    try:
        from core.jobs.process import current_job_context, kill_process_tree
    except Exception:  # noqa: BLE001
        current_job_context, kill_process_tree = (lambda: (None, None, None)), (lambda pid: False)
    job_id, tracker, cancel = current_job_context()

    job = _Job(memory_mb, max_processes) if _IS_WIN else None
    started = time.monotonic()
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        kwargs: dict = dict(cwd=real_cwd, env=env, stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f, shell=False)
        if _IS_WIN:
            kwargs["creationflags"] = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP | (
                _CREATE_SUSPENDED if job and job.handle else 0)
        else:
            kwargs["start_new_session"] = True
            kwargs["preexec_fn"] = _posix_limits(memory_mb)
        try:
            proc = subprocess.Popen(argv, **kwargs)
        except Exception:
            if job:
                job.close()
            raise
        if job and job.handle:
            result.contained = job.assign(proc._handle)
            if not result.contained:
                result.notes.append("not in a job object: memory/process caps not applied")
            if not _resume(proc._handle):
                with contextlib.suppress(Exception):
                    proc.kill()
                job.close()
                proc.wait(5)
                raise OSError("could not start the sandboxed process (resume failed)")
        if tracker is not None and job_id:
            with contextlib.suppress(Exception):
                tracker.register(job_id, proc)
        try:
            deadline = started + timeout
            while True:
                try:
                    proc.wait(timeout=poll)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if cancel is not None and cancel.is_set():
                    result.cancelled = True
                    break
                if time.monotonic() >= deadline:
                    result.timed_out = True
                    break
                with contextlib.suppress(Exception):
                    if os.fstat(out_f.fileno()).st_size + os.fstat(err_f.fileno()).st_size > OUTPUT_KILL_BYTES:
                        result.output_overflow = True
                        break
            if result.timed_out or result.cancelled or result.output_overflow:
                if job:
                    job.terminate()
                kill_process_tree(proc.pid)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(Exception):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        proc.wait(timeout=5)
        finally:
            if job:
                job.terminate()        # leftover grandchildren die with the run
                job.close()
            if tracker is not None and job_id:
                with contextlib.suppress(Exception):
                    tracker.unregister(job_id, proc)
        result.duration = time.monotonic() - started
        result.returncode = proc.returncode if proc.returncode is not None else -1
        if result.output_overflow and result.returncode == 0:
            result.returncode = -1
        result.stdout, t1 = _read_capped(out_f, max_output)
        result.stderr, t2 = _read_capped(err_f, max_output)
        result.truncated = t1 or t2 or result.output_overflow
    if audit:
        _audit(argv, real_cwd, result, source)
    return result


__all__ = ["DEFAULT_MEMORY_MB", "SandboxError", "SandboxResult", "contain", "enabled", "is_secret_env_name",
           "resolve_cwd", "run_sandboxed", "sandbox_env"]
