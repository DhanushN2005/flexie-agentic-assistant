"""Per-command performance telemetry (core/telemetry/perf.py) and the performance / model voice intents."""
from __future__ import annotations

import importlib
import json
import time
from types import SimpleNamespace

import pytest

from core import feature_registry as fr
from core.self_model import CommandLog
from core.telemetry import perf
from core.telemetry.usage import UsageTracker, begin_command, end_command, set_tracker


@pytest.fixture
def store(tmp_path):
    s = perf.PerfStore(str(tmp_path / "flexie_perf.jsonl"))
    prev = perf.set_store(s)
    yield s
    perf.set_store(prev)


@pytest.fixture
def tracker():
    t = UsageTracker(persist=False)
    prev = set_tracker(t)
    yield t
    set_tracker(prev)


def test_store_appends_and_rotates_at_the_cap(tmp_path):
    s = perf.PerfStore(str(tmp_path / "p.jsonl"), max_bytes=600)
    for i in range(20):
        s.append({"ts": time.time(), "cmd": f"command {i}", "ms": i})
    assert (tmp_path / "p.jsonl").stat().st_size <= 600
    assert (tmp_path / "p.jsonl.1").exists()
    assert len(s.rows()) >= 3 and s.rows()[-1]["cmd"] == "command 19"


def test_row_collects_models_tokens_cost_and_local_share(store, tracker):
    tok = begin_command("cmd-1")
    tracker.record("groq", "qwen", 100, 20, 0.5, False)
    tracker.record("ollama", "llama3.2:3b", 50, 10, 1.0, False)
    tracker.record_failure("openai", "gpt", 0.2, "RateLimitError")
    end_command(tok)
    row = perf.record_command("what is the weather sk-abcdefghijklmnop1234567890", "weather", True, 812.3, "cmd-1",
                              energy_j=12.5)
    assert row["models"] == ["groq:qwen", "ollama:llama3.2:3b"] and row["model_calls"] == 2
    assert row["local_calls"] == 1 and row["cloud_calls"] == 1 and row["failed_calls"] == 1
    assert row["tokens"] == 180 and row["gpu_energy_j"] == 12.5
    assert "sk-abc" not in row["cmd"]                                         # commands are stripped before storage
    assert json.loads(open(store.path, encoding="utf-8").read().splitlines()[-1])["intent"] == "weather"


def test_summary_percentiles_slowest_intents_and_today_only(store):
    now = time.time()
    store.append({"ts": now - 3 * 86400, "intent": "old", "ms": 99999, "ok": True})       # yesterday-ish: ignored
    for ms, intent in [(100, "calc"), (200, "calc"), (300, "weather"), (5000, "dev_build"), (400, "weather")]:
        store.append({"ts": now, "intent": intent, "ms": ms, "ok": True, "local_calls": 1, "cloud_calls": 1,
                      "tokens": 10, "cost_usd": 0.001, "models": ["groq:q"]})
    store.append({"ts": now, "intent": "mail_send", "ms": 50, "ok": False})
    s = perf.summary_today(store, now)
    assert s["commands"] == 6 and s["failed"] == 1
    assert s["p50_ms"] == 300 and s["p95_ms"] == 5000
    assert s["slowest_intents"][0]["intent"] == "dev_build"
    assert s["local_share"] == 0.5 and s["model_calls"] == 10 and s["cost_usd"] == pytest.approx(0.005)


def test_install_hooks_orchestrator_without_editing_it(store, tracker, monkeypatch):
    class TC:
        def start(self, cmd, **k):
            return SimpleNamespace(trace_id="tr-9")

    energy = iter([100.0, 130.0])
    monkeypatch.setattr(perf._energy, "read", lambda: next(energy))
    orch = SimpleNamespace(command_log=CommandLog(), trace_collector=TC())
    assert perf.install(orch) and perf.install(orch)                          # idempotent
    trace = orch.trace_collector.start("open notepad", agent="orchestrator")
    assert trace.trace_id == "tr-9"
    tok = begin_command("tr-9")
    tracker.record("groq", "qwen", 10, 5, 0.1, False)
    end_command(tok)
    orch.command_log.add("open notepad", "app_op", True, None, "Opening notepad.", 432.0)
    rows = store.rows()
    assert rows[-1]["intent"] == "app_op" and rows[-1]["ms"] == 432.0 and rows[-1]["models"] == ["groq:qwen"]
    assert rows[-1]["gpu_energy_j"] == 30.0
    assert orch.command_log.last(1)[0]["cmd"] == "open notepad"               # the original log still works


def test_gpu_energy_is_optional(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_pynvml(name, *a, **k):
        if name == "pynvml":
            raise ImportError("no pynvml")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_pynvml)
    assert perf.GpuEnergy().read() is None


# ------------------------------------------------------------------ voice intents
@pytest.fixture
def perf_feature():
    fr._reset_for_tests()
    fr._loaded = True
    import core.features.performance as mod
    mod = importlib.reload(mod)
    yield mod
    fr._reset_for_tests()


class Orch:
    def __init__(self, brain=None):
        self.said, self.brain = [], brain

    def speak(self, t, **k):
        self.said.append(t)


def test_performance_intents_route(perf_feature):
    for text in ("performance report", "how fast are you", "show me your performance stats",
                 "how much did you cost today"):
        assert fr.match(text)[0] == "performance_report", text
    for text in ("which model are you using", "what model are you using right now", "are you rate limited"):
        assert fr.match(text)[0] == "model_status", text
    assert fr.match("open performance monitor") is None
    assert fr.get("performance_report").effect == "read"


def test_performance_report_text(perf_feature, store):
    now = time.time()
    for ms, intent in [(800, "weather"), (1200, "weather"), (9000, "dev_build")]:
        store.append({"ts": now, "intent": intent, "ms": ms, "ok": True, "local_calls": 1, "cloud_calls": 3,
                      "tokens": 1000, "cost_usd": 0.002, "models": ["groq:q"]})
    brain = SimpleNamespace(describe_fallback=lambda: "Cooling down: groq qwen (rate limited, 40 s left).")
    o = Orch(brain)
    assert fr.dispatch(o, "performance_report", "performance report")
    said = o.said[-1]
    assert "3 commands" in said and "1.2 seconds" in said and "dev_build" in said
    assert "25 percent ran on this computer" in said and "$0.0060" in said and "Cooling down: groq" in said


def test_performance_report_with_no_data(perf_feature, store):
    o = Orch()
    fr.dispatch(o, "performance_report", "how fast are you")
    assert "haven't timed any commands" in o.said[-1]


def test_model_status_includes_fallback_state(perf_feature):
    brain = SimpleNamespace(describe_fallback=lambda: "Every cloud model is cooling down, so I'm answering with the local model.",
                            groq_client=object(), _active_provider=lambda: "auto")
    o = Orch(brain)
    fr.dispatch(o, "model_status", "which model are you using")
    assert "Cloud: groq" in o.said[-1] and "local model" in o.said[-1]
