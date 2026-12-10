"""Per-command performance records: latency, intent, models used, tokens / cost, optional GPU energy.

Per-request latency and energy (from NVML counters).

* One JSON line per user command in ``data_file('flexie_perf.jsonl')``. The file is capped (5 MB by default) and
  rotated to ``flexie_perf.jsonl.1`` (one generation is kept), so it never grows without bound.
* Model / token / cost numbers come from the usage tracker (``core.telemetry.usage``), the same numbers the
  orchestrator logs as ``[USAGE]``. They are looked up by the command's trace id.
* GPU energy uses ``pynvml`` when it is importable (optional): the total-energy counter is read when the command
  starts and when it ends. No NVIDIA GPU / no pynvml: energy is simply left out.
* ``install(orch)`` hooks the orchestrator WITHOUT editing it: it wraps ``orch.trace_collector.start`` (command start)
  and ``orch.command_log.add`` (command end, top-level user commands only). Every hook is best effort and can never
  break a command.
* ``summary_today()`` builds the numbers the "performance report" voice intent speaks.
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from collections import OrderedDict
from datetime import datetime

logger = logging.getLogger("Flexie.Perf")

MAX_BYTES = 5 * 1024 * 1024
LOCAL_PROVIDERS = {"ollama", "local", "laya"}


def default_path() -> str:
    from utils.paths import data_file
    return data_file("flexie_perf.jsonl")


# ------------------------------------------------------------------ store
class PerfStore:
    def __init__(self, path: str | None = None, max_bytes: int = MAX_BYTES):
        self.path = path or default_path()
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()

    def _rotate_if_needed(self, incoming: int) -> None:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size + incoming <= self.max_bytes:
            return
        try:
            os.replace(self.path, self.path + ".1")
        except OSError as e:
            logger.debug("perf rotate failed: %s", e)

    def append(self, row: dict) -> None:
        line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            try:
                d = os.path.dirname(self.path)
                if d:
                    os.makedirs(d, exist_ok=True)
                self._rotate_if_needed(len(line.encode("utf-8")))
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError as e:
                logger.debug("perf write failed: %s", e)

    def rows(self, since: float | None = None, include_rotated: bool = True) -> list[dict]:
        out: list[dict] = []
        paths = ([self.path + ".1"] if include_rotated else []) + [self.path]
        for p in paths:
            try:
                with open(p, encoding="utf-8") as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict) and (since is None or float(r.get("ts", 0)) >= since):
                            out.append(r)
            except OSError:
                continue
        return out


_store: PerfStore | None = None


def get_store() -> PerfStore:
    global _store
    if _store is None:
        _store = PerfStore()
    return _store


def set_store(store: PerfStore | None) -> PerfStore | None:
    """Swap the process-wide store (tests). Returns the previous one."""
    global _store
    prev, _store = _store, store
    return prev


# ------------------------------------------------------------------ GPU energy (optional)
class GpuEnergy:
    """Total-energy counter of every NVIDIA GPU, in joules. ``read()`` is None when unavailable."""

    def __init__(self):
        self._handles = None
        self._failed = False
        self._nvml = None

    def _init(self) -> bool:
        if self._handles is not None:
            return True
        if self._failed:
            return False
        try:
            import pynvml  # optional dependency
            pynvml.nvmlInit()
            n = pynvml.nvmlDeviceGetCount()
            self._handles = [pynvml.nvmlDeviceGetHandleByIndex(i) for i in range(n)]
            self._nvml = pynvml
            return True
        except Exception as e:  # noqa: BLE001  (no pynvml, no driver, no GPU)
            logger.debug("GPU energy unavailable: %s", e)
            self._failed = True
            return False

    def read(self) -> float | None:
        if not self._init() or not self._handles:
            return None
        try:
            return sum(self._nvml.nvmlDeviceGetTotalEnergyConsumption(h) for h in self._handles) / 1000.0  # mJ -> J
        except Exception as e:  # noqa: BLE001  (older GPUs have no energy counter)
            logger.debug("GPU energy read failed: %s", e)
            self._failed, self._handles = True, None
            return None


_energy = GpuEnergy()


# ------------------------------------------------------------------ recording
def _command_calls(command_id: str) -> list[dict]:
    try:
        from core.telemetry.usage import get_tracker
        t = get_tracker()
        with t._lock:
            return [dict(c) for c in t._calls if c.get("command_id") == command_id]
    except Exception:  # noqa: BLE001
        return []


def build_row(cmd: str, intent: str | None, ok: bool, ms: float, command_id: str = "",
              energy_j: float | None = None, calls: list[dict] | None = None) -> dict:
    calls = _command_calls(command_id) if calls is None and command_id else (calls or [])
    good = [c for c in calls if not c.get("failed")]
    models = []
    for c in good:
        m = f"{c.get('provider', '')}:{c.get('model', '')}"
        if m not in models:
            models.append(m)
    local = sum(1 for c in good if str(c.get("provider", "")).lower() in LOCAL_PROVIDERS)
    try:
        from core.security.credential_stripper import strip
        text = strip((cmd or "")[:200])
    except Exception:  # noqa: BLE001
        text = (cmd or "")[:200]
    row = {
        "ts": time.time(), "cmd": text, "intent": intent or "unknown", "ok": bool(ok), "ms": round(float(ms or 0), 1),
        "command_id": command_id or "", "model_calls": len(good), "failed_calls": len(calls) - len(good),
        "local_calls": local, "cloud_calls": len(good) - local, "models": models,
        "tokens": sum(int(c.get("total_tokens") or 0) for c in good),
        "cost_usd": round(sum(float(c.get("cost_usd") or 0) for c in good), 6),
    }
    if energy_j is not None:
        row["gpu_energy_j"] = round(energy_j, 2)
    return row


def record_command(cmd: str, intent: str | None, ok: bool, ms: float, command_id: str = "",
                   energy_j: float | None = None, store: PerfStore | None = None) -> dict:
    row = build_row(cmd, intent, ok, ms, command_id, energy_j)
    (store or get_store()).append(row)
    return row


# ------------------------------------------------------------------ orchestrator hooks (no orchestrator edits)
class _Starts:
    """cmd -> (trace_id, start energy), most recent first; bounded."""

    def __init__(self, cap: int = 64):
        self._d: OrderedDict = OrderedDict()
        self._cap = cap
        self._lock = threading.Lock()

    def put(self, cmd: str, trace_id: str, energy: float | None) -> None:
        with self._lock:
            self._d[cmd] = (trace_id, energy)
            self._d.move_to_end(cmd)
            while len(self._d) > self._cap:
                self._d.popitem(last=False)

    def pop(self, cmd: str):
        with self._lock:
            return self._d.pop(cmd, (None, None))


def install(orch) -> bool:
    """Wrap the orchestrator's trace start and command log so every user command is recorded. Idempotent."""
    if getattr(orch, "_perf_installed", False):
        return True
    log = getattr(orch, "command_log", None)
    if log is None or not hasattr(log, "add"):
        return False
    starts = _Starts()
    tc = getattr(orch, "trace_collector", None)
    if tc is not None and hasattr(tc, "start"):
        orig_start = tc.start

        def start(cmd, *a, **k):
            trace = orig_start(cmd, *a, **k)
            try:
                starts.put(str(cmd)[:200], getattr(trace, "trace_id", "") or "", _energy.read())
            except Exception:  # noqa: BLE001
                pass
            return trace

        try:
            tc.start = start
        except Exception:  # noqa: BLE001
            pass

    orig_add = log.add

    def add(cmd, intent, ok, error, reply, ms, *a, **k):
        res = orig_add(cmd, intent, ok, error, reply, ms, *a, **k)
        try:
            trace_id, e0 = starts.pop(str(cmd)[:200])
            e1 = _energy.read() if e0 is not None else None
            last = log.last(1) if hasattr(log, "last") else []
            final_ok = bool(last[0]["ok"]) if last else bool(ok)      # CommandLog flags "sorry, I couldn't" replies
            record_command(cmd, intent, final_ok, ms, trace_id or "",
                           (e1 - e0) if (e0 is not None and e1 is not None and e1 >= e0) else None)
        except Exception as e:  # noqa: BLE001
            logger.debug("perf record failed: %s", e)
        return res

    try:
        log.add = add
    except Exception:  # noqa: BLE001
        return False
    orch._perf_installed = True
    return True


# ------------------------------------------------------------------ reading
def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))]


def start_of_today(now: float | None = None) -> float:
    d = datetime.fromtimestamp(now if now is not None else time.time())
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def summary(rows: list[dict]) -> dict:
    lat = [float(r.get("ms") or 0) for r in rows]
    by_intent: dict[str, list[float]] = {}
    for r in rows:
        by_intent.setdefault(r.get("intent") or "unknown", []).append(float(r.get("ms") or 0))
    slow = sorted(((i, statistics.median(v), len(v)) for i, v in by_intent.items()), key=lambda x: -x[1])
    local = sum(int(r.get("local_calls") or 0) for r in rows)
    cloud = sum(int(r.get("cloud_calls") or 0) for r in rows)
    models: dict[str, int] = {}
    for r in rows:
        for m in r.get("models") or []:
            models[m] = models.get(m, 0) + 1
    energy = [float(r["gpu_energy_j"]) for r in rows if r.get("gpu_energy_j") is not None]
    return {
        "commands": len(rows),
        "failed": sum(1 for r in rows if not r.get("ok", True)),
        "p50_ms": round(_pct(lat, 0.5)), "p95_ms": round(_pct(lat, 0.95)),
        "slowest_intents": [{"intent": i, "median_ms": round(m), "count": n} for i, m, n in slow[:3]],
        "model_calls": local + cloud, "local_calls": local, "cloud_calls": cloud,
        "local_share": round(local / (local + cloud), 3) if (local + cloud) else 0.0,
        "tokens": sum(int(r.get("tokens") or 0) for r in rows),
        "cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in rows), 5),
        "top_models": sorted(models.items(), key=lambda kv: -kv[1])[:3],
        "gpu_energy_j": round(sum(energy), 1) if energy else None,
    }


def summary_today(store: PerfStore | None = None, now: float | None = None) -> dict:
    return summary((store or get_store()).rows(since=start_of_today(now)))


__all__ = ["GpuEnergy", "PerfStore", "build_row", "get_store", "install", "record_command", "set_store",
           "summary", "summary_today"]
