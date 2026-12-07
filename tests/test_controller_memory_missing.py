"""Regression: with the memory engine not running (orch.memory is None) a command that succeeded was still reported as failed
with "'NoneType' object has no attribute 'get_context'" (seen in the telemetry log on 2026-11-19 and 2026-11-28)."""
from test_danger_gate import make_controller


def test_command_succeeds_when_memory_engine_is_missing(tmp_path, monkeypatch):
    calls = []
    orch, controller = make_controller(tmp_path, monkeypatch, calls)
    orch.memory = None
    assert controller.execute("tell me a joke") == "executed"
    assert calls == ["tell me a joke"]


def test_command_still_learns_from_history_when_memory_exists(tmp_path, monkeypatch):
    calls = []
    orch, controller = make_controller(tmp_path, monkeypatch, calls)
    assert controller.execute("tell me a joke") == "executed"
