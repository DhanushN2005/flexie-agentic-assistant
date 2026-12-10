"""A small catalog of local (Ollama) models and a hardware-aware recommendation.

    from core.model_catalog import recommend, recommended_ollama_model, fit_report
    rec = recommend(task="chat")            # Recommendation(model=..., installed=..., where="gpu", ...)
    recommended_ollama_model()              # the value Config.OLLAMA_MODEL should hold on this machine

How Flexie picks its local model today: ``Config.OLLAMA_MODEL`` (env / .env ``OLLAMA_MODEL``, default
"tinyllama:latest"), read by core/brain.py and core/inference/ollama.py. Nothing here changes Config:
core/profiles.py applies a recommendation at runtime.

All sizes are APPROXIMATE (Q4_K_M downloads, plus a ~4k-token context): they are for choosing, not for promising.

The catalog shape (id, parameter count, context, per-model metadata) and the "usable memory = VRAM x 0.9, or
(RAM - 4) x 0.8 on CPU" headroom rule, the per-task scores,
installed-model preference and the Ollama /api/tags reading.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from dataclasses import dataclass, field

logger = logging.getLogger("Flexie.ModelCatalog")

TASKS = ("chat", "tools", "coding", "vision")
TAGS_TIMEOUT = 2.0
GPU_HEADROOM = 0.9           # use at most 90 % of VRAM (driver, display, other apps)
CPU_RESERVE_GB = 4.0         # RAM kept for Windows + Flexie itself
CPU_HEADROOM = 0.8
INSTALLED_BONUS = 100        # an installed model that fits beats any model that would need a download
LIGHT_FACTOR = 0.6           # battery profile: only 60 % of the usual budget, so a smaller model is chosen


@dataclass(frozen=True)
class ModelSpec:
    name: str                       # Ollama tag
    params_b: float                 # parameters, billions (approximate)
    quant: str                      # quantisation of the default tag
    size_gb: float                  # download size, approx
    vram_gb: float                  # approx memory to run fully on GPU (weights + ~4k context)
    ram_gb: float                   # approx RAM to run on CPU
    context: int                    # max context the model supports (Ollama defaults to far less)
    scores: dict = field(default_factory=dict)   # task -> 0..10 (missing = cannot do it)
    note: str = ""

    def can(self, task: str) -> bool:
        return self.scores.get(task, 0) > 0

    def strengths(self) -> list[str]:
        return [t for t in TASKS if self.scores.get(t, 0) >= 5]


def _m(name, params, quant, size, vram, ram, ctx, note="", **scores) -> ModelSpec:
    return ModelSpec(name, params, quant, size, vram, ram, ctx, dict(scores), note)


# Approximate figures. chat / tools (JSON tool calls) / coding / vision scores are rough 0-10 judgements for
# voice-assistant use at this size, not benchmark numbers.
CATALOG: list[ModelSpec] = [
    _m("qwen3:4b-instruct-2507-q4_K_M", 4.0, "Q4_K_M", 2.5, 3.2, 4.5, 262144,
       "Qwen3 4B Instruct 2507: strong tool calls for its size, no thinking delay",
       chat=7, tools=8, coding=6),
    _m("gemma4:e4b", 7.5, "Q4_K_M", 6.6, 7.0, 9.0, 131072,
       "Gemma 4 E4B: ~4B effective, larger download (vision/audio encoders); needs ~7 GB to run on GPU",
       chat=8, tools=7, coding=6, vision=7),
    _m("qwen3:8b", 8.2, "Q4_K_M", 5.2, 6.2, 8.0, 40960, "Qwen3 8B: thinking model, slower replies",
       chat=8, tools=8, coding=7),
    _m("qwen3:4b", 4.0, "Q4_K_M", 2.5, 3.3, 4.5, 262144, "Qwen3 4B (hybrid thinking)", chat=6, tools=7, coding=6),
    _m("qwen3:1.7b", 1.7, "Q4_K_M", 1.4, 2.0, 2.8, 40960, "Qwen3 1.7B: light, OK tool calls", chat=4, tools=5, coding=3),
    _m("qwen2.5:3b", 3.1, "Q4_K_M", 1.9, 2.6, 3.5, 32768, "Qwen2.5 3B", chat=5, tools=6, coding=4),
    _m("qwen2.5:7b", 7.6, "Q4_K_M", 4.7, 5.6, 7.5, 32768, "Qwen2.5 7B", chat=7, tools=7, coding=6),
    _m("qwen2.5-coder:1.5b", 1.5, "Q4_K_M", 1.0, 1.6, 2.4, 32768, "Qwen2.5 Coder 1.5B", chat=2, tools=3, coding=5),
    _m("qwen2.5-coder:7b", 7.6, "Q4_K_M", 4.7, 5.6, 7.5, 32768, "Qwen2.5 Coder 7B", chat=5, tools=6, coding=8),
    _m("llama3.2:1b", 1.2, "Q8_0", 1.3, 1.8, 2.4, 131072, "Llama 3.2 1B: very light", chat=3, tools=3, coding=2),
    _m("llama3.2:3b", 3.2, "Q4_K_M", 2.0, 2.8, 3.6, 131072, "Llama 3.2 3B", chat=5, tools=5, coding=3),
    _m("llama3.1:8b", 8.0, "Q4_K_M", 4.9, 5.8, 7.8, 131072, "Llama 3.1 8B", chat=7, tools=6, coding=5),
    _m("phi4-mini:3.8b", 3.8, "Q4_K_M", 2.5, 3.3, 4.5, 131072, "Phi-4 mini", chat=5, tools=6, coding=5),
    _m("gemma3:4b", 4.3, "Q4_K_M", 3.3, 4.3, 5.5, 131072, "Gemma 3 4B: vision, no native tool calls",
       chat=6, tools=3, coding=4, vision=6),
    _m("gemma3:1b", 1.0, "Q4_K_M", 0.8, 1.3, 1.8, 32768, "Gemma 3 1B", chat=3, tools=1, coding=2),
    _m("moondream:1.8b", 1.8, "Q4_0", 1.7, 2.3, 3.0, 2048, "Moondream: tiny vision model", chat=1, vision=4),
    _m("deepseek-r1:1.5b", 1.8, "Q4_K_M", 1.1, 1.7, 2.4, 131072, "DeepSeek-R1 distill 1.5B: reasoning, slow",
       chat=3, tools=1, coding=3),
    _m("tinyllama:latest", 1.1, "Q4_0", 0.6, 1.0, 1.5, 2048, "TinyLlama 1.1B: very weak, no tool calls", chat=1),
]
BY_NAME = {m.name: m for m in CATALOG}


# ----------------------------------------------------------------------------------------------- installed models
def ollama_base_url() -> str:
    raw = os.environ.get("OLLAMA_URL", "")
    if not raw:
        try:
            from utils.config import Config  # noqa: PLC0415
            raw = getattr(Config, "OLLAMA_URL", "") or ""
        except Exception:  # noqa: BLE001
            raw = ""
    raw = (raw or "http://localhost:11434").strip().rstrip("/")
    return re.sub(r"/api(?:/.*)?$", "", raw)


def installed_models(fetch=None, timeout: float = TAGS_TIMEOUT) -> list[dict] | None:
    """Ollama /api/tags as [{"name", "size_gb", "params_b", "quant"}], or None when Ollama is not reachable.

    ``fetch(url, timeout) -> dict`` is injectable for tests.
    """
    url = ollama_base_url() + "/api/tags"
    try:
        if fetch is None:
            req = urllib.request.Request(url, headers={"User-Agent": "Flexie/2"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310  (local Ollama)
                payload = json.loads(resp.read().decode("utf-8"))
        else:
            payload = fetch(url, timeout)
    except Exception as e:  # noqa: BLE001
        logger.debug("ollama tags unavailable: %s", type(e).__name__)
        return None
    out = []
    for m in (payload or {}).get("models", []) or []:
        name = m.get("name") or m.get("model")
        if not name:
            continue
        det = m.get("details") or {}
        out.append({"name": name, "size_gb": round(float(m.get("size") or 0) / 1e9, 2),
                    "params_b": _params(det.get("parameter_size")), "quant": det.get("quantization_level", "")})
    return out


def _params(text) -> float:
    mt = re.match(r"\s*([\d.]+)\s*([bm])", str(text or ""), re.I)
    if not mt:
        return 0.0
    v = float(mt.group(1))
    return v / 1000 if mt.group(2).lower() == "m" else v


def _same(a: str, b: str) -> bool:
    """Ollama treats "x" and "x:latest" as the same tag."""
    norm = lambda s: s if ":" in s else s + ":latest"   # noqa: E731
    return norm((a or "").strip().lower()) == norm((b or "").strip().lower())


def spec_for(name: str, installed: list[dict] | None = None) -> ModelSpec | None:
    """Catalog entry for ``name``; an installed model that is not in the catalog gets an estimate from its size."""
    for m in CATALOG:
        if _same(m.name, name):
            return m
    for row in installed or []:
        if _same(row["name"], name):
            size = row.get("size_gb") or 0.0
            params = row.get("params_b") or size * 2
            if size <= 0:
                return None
            base = 2 if params < 2 else 4 if params < 5 else 6
            low = name.lower()
            scores = {"chat": base, "tools": base - 1}
            if "coder" in low or "code" in low:
                scores["coding"] = base + 1
            if any(k in low for k in ("llava", "vision", "-vl", "moondream")):
                scores["vision"] = base
            return ModelSpec(row["name"], params, row.get("quant") or "?", size, round(size * 1.15 + 0.4, 1),
                             round(size * 1.3 + 0.8, 1), 0, scores, "not in Flexie's catalog: sizes estimated")
    return None


# ------------------------------------------------------------------------------------------------ recommendation
@dataclass
class Recommendation:
    model: str
    installed: bool
    where: str                       # "gpu" | "cpu"
    need_gb: float
    budget_gb: float
    reason: str
    alternatives: list = field(default_factory=list)

    @property
    def pull_command(self) -> str:
        return "" if self.installed else f"ollama pull {self.model}"


def budgets(hw: dict, light: bool = False) -> tuple[float, float]:
    """(gpu_budget_gb, cpu_budget_gb). ``light`` scales them by LIGHT_FACTOR (battery profile: a smaller model)."""
    vram = float((hw.get("gpu") or {}).get("vram_gb") or 0.0)
    ram = float(hw.get("ram_gb") or 0.0)
    gpu = vram * GPU_HEADROOM if vram > 0 else 0.0
    cpu = max(0.0, (ram - CPU_RESERVE_GB) * CPU_HEADROOM)
    if light:
        gpu, cpu = gpu * LIGHT_FACTOR, cpu * LIGHT_FACTOR
    return round(gpu, 2), round(cpu, 2)


def _candidates(task: str, installed: list[dict] | None) -> list[ModelSpec]:
    seen, out = set(), []
    for m in CATALOG:
        out.append(m)
        seen.add(m.name.lower())
    for row in installed or []:
        if not any(_same(row["name"], s) for s in seen):
            spec = spec_for(row["name"], installed)
            if spec is not None:
                out.append(spec)
    return [m for m in out if m.can(task)]


def recommend(hw: dict | None = None, task: str = "chat", installed: list[dict] | None | bool = True,
              light: bool = False) -> Recommendation | None:
    """Best model for ``task`` that fits this machine, preferring models already pulled in Ollama.

    ``installed``: True = ask Ollama now (2 s timeout), a list = use it, None/False = ignore what is installed.
    Fits on the GPU (VRAM x 0.9) first; when nothing that can do the task fits there, on the CPU ((RAM - 4) x 0.8).
    Returns None when nothing fits at all.
    """
    if task not in TASKS:
        task = "chat"
    if hw is None:
        from core.inference.hardware import get_hardware  # noqa: PLC0415
        hw = get_hardware()
    if installed is True:
        installed = installed_models()
    installed = installed or []
    names = [r["name"] for r in installed]
    is_inst = lambda n: any(_same(n, x) for x in names)   # noqa: E731
    gpu_b, cpu_b = budgets(hw, light)
    cands = _candidates(task, installed)

    def ranked(budget: float, key: str):
        fits = [m for m in cands if getattr(m, key) <= budget]
        # installed first, then task score, then the larger model (more capable) among equals
        return sorted(fits, key=lambda m: (-(m.scores.get(task, 0) + (INSTALLED_BONUS if is_inst(m.name) else 0)),
                                           -m.params_b))

    def make(best: ModelSpec, where: str, budget: float, key: str, order: list) -> Recommendation:
        inst = is_inst(best.name)
        reason = (f"{'installed, ' if inst else ''}needs about {getattr(best, key):g} GB "
                  f"{'VRAM' if where == 'gpu' else 'RAM'} of {budget:g} GB usable; good at "
                  f"{', '.join(best.strengths()) or task}")
        return Recommendation(best.name, inst, where, getattr(best, key), budget, reason,
                              [m.name for m in order if m.name != best.name][:3])

    gpu_order = ranked(gpu_b, "vram_gb") if gpu_b > 0 else []
    cpu_order = ranked(cpu_b, "ram_gb") if cpu_b > 0 else []
    if gpu_order and is_inst(gpu_order[0].name):
        return make(gpu_order[0], "gpu", gpu_b, "vram_gb", gpu_order)
    # Nothing installed fits the GPU: an installed model that runs from RAM (CPU / partial offload) beats a download.
    if cpu_order and is_inst(cpu_order[0].name):
        return make(cpu_order[0], "cpu", cpu_b, "ram_gb", gpu_order or cpu_order)
    if gpu_order:
        return make(gpu_order[0], "gpu", gpu_b, "vram_gb", gpu_order)
    if cpu_order:
        return make(cpu_order[0], "cpu", cpu_b, "ram_gb", cpu_order)
    return None


def recommended_ollama_model(task: str = "chat", hw: dict | None = None, installed=True, light: bool = False,
                             installed_only: bool = True) -> str:
    """The value Config.OLLAMA_MODEL should hold here. With ``installed_only`` (default) only a pulled model is
    returned (never one that would need a download); "" when none fits."""
    if installed is True:
        installed = installed_models()
    rec = recommend(hw, task, installed or [], light=light)
    if light and installed_only and (rec is None or not rec.installed):
        rec = recommend(hw, task, installed or [])          # nothing smaller is pulled: the normal pick
    if rec is None or (installed_only and not rec.installed):
        return ""
    return rec.model


def configured_model() -> str:
    try:
        from utils.config import Config  # noqa: PLC0415
        return str(getattr(Config, "OLLAMA_MODEL", "") or os.environ.get("OLLAMA_MODEL", "") or "")
    except Exception:  # noqa: BLE001
        return os.environ.get("OLLAMA_MODEL", "")


def fit_report(model: str | None = None, hw: dict | None = None, installed=True, task: str = "tools") -> dict:
    """How well ``model`` (default: Config.OLLAMA_MODEL) suits this machine.

    {"status": "good"|"weak"|"too_big"|"missing"|"unknown"|"no_ollama", "model", "detail", "better": str}
    ``task`` defaults to "tools": the agent layer needs JSON tool calls from the local model.
    """
    model = model or configured_model()
    if hw is None:
        from core.inference.hardware import get_hardware  # noqa: PLC0415
        hw = get_hardware()
    if installed is True:
        installed = installed_models()
    if installed is None:
        return {"status": "no_ollama", "model": model, "detail": "Ollama not reachable", "better": ""}
    names = [r["name"] for r in installed]
    rec = recommend(hw, task, installed)
    better_inst = recommended_ollama_model(task, hw, installed)
    better = better_inst if better_inst and not _same(better_inst, model) else ""
    if not any(_same(model, n) for n in names):
        return {"status": "missing", "model": model, "better": better or (rec.model if rec else ""),
                "detail": f"{model or '(none)'} is not pulled in Ollama"}
    spec = spec_for(model, installed)
    if spec is None:
        return {"status": "unknown", "model": model, "better": better, "detail": f"{model}: size unknown"}
    gpu_b, cpu_b = budgets(hw)
    on_gpu = gpu_b > 0 and spec.vram_gb <= gpu_b
    if not on_gpu and spec.ram_gb > cpu_b:
        return {"status": "too_big", "model": model, "better": better,
                "detail": f"{model} needs ~{spec.vram_gb:g} GB; {gpu_b:g} GB VRAM / {cpu_b:g} GB RAM usable"}
    where = "fits in VRAM" if on_gpu else ("runs on CPU/partly GPU" if gpu_b > 0 else "runs on CPU")
    best_score = spec_for(better, installed).scores.get(task, 0) if better and spec_for(better, installed) else 0
    if spec.scores.get(task, 0) < 5 or best_score > spec.scores.get(task, 0) + 1:
        return {"status": "weak", "model": model, "better": better,
                "detail": f"{model} {where} but is weak at {task} ({spec.scores.get(task, 0)}/10)"}
    if not on_gpu and gpu_b > 0 and better and (spec_for(better, installed).vram_gb <= gpu_b):
        return {"status": "weak", "model": model, "better": better,
                "detail": f"{model} does not fit in {gpu_b:g} GB usable VRAM; {better} does"}
    return {"status": "good", "model": model, "better": "", "detail": f"{model} {where} (~{spec.vram_gb:g} GB)"}


def describe_recommendation(rec: Recommendation | None) -> str:
    if rec is None:
        return "No local model in my catalog fits this machine."
    head = f"{rec.model} ({'already installed' if rec.installed else 'not installed yet'}, runs on the {rec.where.upper()})"
    tail = f" Pull it with: {rec.pull_command}." if rec.pull_command else ""
    return f"Best local model here: {head}. {rec.reason[:1].upper() + rec.reason[1:]}.{tail}"
