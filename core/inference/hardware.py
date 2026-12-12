"""Hardware detection (GPU / VRAM, RAM, CPU cores, free disk) and a legacy model hint.

``get_hardware()`` is the one to use: it is detected once per session and cached (``refresh=True`` re-reads).
GPU: ``nvidia-smi --query-gpu`` with a 3 s timeout, else ``pynvml`` when it is installed, else no GPU.
Never raises: every probe that fails just leaves its field empty / zero.

Probe order: nvidia-smi query (first CSV line, MiB -> GB), then pynvml; free-VRAM/disk fields are cached per session.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading
from collections.abc import Callable

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a base dependency
    psutil = None

NVIDIA_SMI_TIMEOUT = 3.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # no console flash when Flexie runs windowless


def _nvidia_gpu(run: Callable = subprocess.run) -> dict:
    """{"name", "vram_gb", "vram_free_gb", "source": "nvidia-smi"} for the first NVIDIA GPU, or {}."""
    try:
        result = run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=NVIDIA_SMI_TIMEOUT,
            shell=False,
            check=False,
            creationflags=_NO_WINDOW,
        )
        line = (result.stdout or "").strip().splitlines()[0]
        parts = [part.strip() for part in line.split(",")]
        name, total = parts[0], float(parts[1])
        out = {"name": name, "vram_gb": round(total / 1024, 1), "source": "nvidia-smi"}
        if len(parts) > 2:
            try:
                out["vram_free_gb"] = round(float(parts[2]) / 1024, 1)
            except ValueError:
                pass
        return out
    except Exception:
        return {}


def _pynvml_gpu(nvml=None) -> dict:
    """Same shape as ``_nvidia_gpu`` through pynvml (nvidia-ml-py), or {} when it is missing or fails."""
    try:
        if nvml is None:
            import pynvml as nvml  # noqa: PLC0415  (optional)
        nvml.nvmlInit()
        try:
            handle = nvml.nvmlDeviceGetHandleByIndex(0)
            name = nvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            mem = nvml.nvmlDeviceGetMemoryInfo(handle)
            return {"name": str(name), "vram_gb": round(mem.total / (1024 ** 3), 1),
                    "vram_free_gb": round(mem.free / (1024 ** 3), 1), "source": "pynvml"}
        finally:
            try:
                nvml.nvmlShutdown()
            except Exception:
                pass
    except Exception:
        return {}


def detect_hardware() -> dict:
    ram_gb = 0.0
    if psutil is not None:
        try:
            ram_gb = psutil.virtual_memory().total / (1024 ** 3)
        except Exception:
            ram_gb = 0.0
    gpu = _nvidia_gpu()
    return {
        "platform": platform.system(),
        "cpu_count": os.cpu_count() or 1,
        "ram_gb": round(ram_gb, 1),
        "gpu": gpu,
    }


def recommend_model(ram_gb: float, vram_gb: float = 0.0) -> str:
    """Legacy coarse hint kept for existing callers; core/model_catalog.py ``recommend()`` is the real one."""
    if vram_gb >= 8:
        return "qwen2.5-coder:7b"
    if ram_gb >= 16:
        return "llama3.2:3b"
    if ram_gb >= 8:
        return "llama3.2:3b"
    return "llama3.2:1b"


# ------------------------------------------------------------------------------------------------ full + cached
_cache: dict = {}
_lock = threading.Lock()


def _disk_free_gb(path: str | None = None) -> float:
    try:
        if path is None:
            from utils.paths import data_dir  # noqa: PLC0415
            path = data_dir()
        return round(shutil.disk_usage(path).free / (1024 ** 3), 1)
    except Exception:
        return 0.0


def probe(run: Callable = subprocess.run, ps=None, nvml=None, disk_path: str | None = None) -> dict:
    """Detect everything now (no cache). ``run`` / ``ps`` / ``nvml`` are injectable for tests.

    Keys: platform, cpu_count (logical), cpu_physical, ram_gb, ram_available_gb, disk_free_gb,
    gpu = {} or {"name", "vram_gb", "vram_free_gb"?, "source"}.
    """
    ps = psutil if ps is None else ps
    ram_gb = ram_avail = 0.0
    physical = 0
    if ps is not None:
        try:
            vm = ps.virtual_memory()
            ram_gb, ram_avail = vm.total / (1024 ** 3), vm.available / (1024 ** 3)
        except Exception:
            pass
        try:
            physical = int(ps.cpu_count(logical=False) or 0)
        except Exception:
            physical = 0
    gpu = _nvidia_gpu(run) or _pynvml_gpu(nvml)
    return {
        "platform": platform.system(),
        "cpu_count": os.cpu_count() or 1,
        "cpu_physical": physical,
        "ram_gb": round(ram_gb, 1),
        "ram_available_gb": round(ram_avail, 1),
        "disk_free_gb": _disk_free_gb(disk_path),
        "gpu": gpu,
    }


def get_hardware(refresh: bool = False) -> dict:
    """Cached for the session: GPU detection spawns nvidia-smi, so it runs once."""
    with _lock:
        if refresh or "hw" not in _cache:
            _cache["hw"] = probe()
        return dict(_cache["hw"])


def set_hardware_for_tests(hw: dict | None) -> None:
    with _lock:
        _cache.clear()
        if hw is not None:
            _cache["hw"] = dict(hw)


def vram_gb(hw: dict) -> float:
    return float((hw.get("gpu") or {}).get("vram_gb") or 0.0)


def describe(hw: dict | None = None) -> str:
    """One spoken sentence, e.g. "RTX 3050 Laptop GPU with 4 GB, 15.3 GB RAM, 12 CPU threads, 80 GB free"."""
    hw = get_hardware() if hw is None else hw
    gpu = hw.get("gpu") or {}
    parts = []
    if gpu.get("name"):
        name = str(gpu["name"]).replace("NVIDIA ", "").replace("GeForce ", "")
        parts.append(f"{name} with {gpu.get('vram_gb', 0):g} GB VRAM")
    else:
        parts.append("no NVIDIA GPU")
    parts.append(f"{hw.get('ram_gb', 0):g} GB RAM")
    parts.append(f"{hw.get('cpu_count', 0)} CPU threads")
    if hw.get("disk_free_gb"):
        parts.append(f"{hw['disk_free_gb']:.0f} GB free disk")
    return ", ".join(parts)
