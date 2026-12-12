"""Ollama auto-start: only a local, installed, stopped Ollama is started, hidden, on 127.0.0.1, at most once a minute."""
from core.inference import ollama_launcher as L


def _setup(monkeypatch, up_after_start=True, exe="C:/ollama/ollama.exe"):
    monkeypatch.setenv("FLEXIE_OLLAMA_AUTOSTART", "1")
    monkeypatch.setattr(L, "_last_attempt", 0.0)
    state = {"started": [], "up": False}
    monkeypatch.setattr(L, "_up", lambda base, timeout=0.8: state["up"])
    monkeypatch.setattr(L, "find_ollama", lambda: exe)

    def fake_popen(argv, **kw):
        state["started"].append((argv, kw["env"].get("OLLAMA_HOST")))
        state["up"] = up_after_start
    monkeypatch.setattr(L.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    return state


def test_starts_a_stopped_local_ollama_on_loopback_only(monkeypatch):
    st = _setup(monkeypatch)
    ok, msg = L.ensure_running("http://localhost:11434")
    assert ok and "started" in msg.lower()
    assert st["started"] == [(["C:/ollama/ollama.exe", "serve"], "127.0.0.1:11434")]


def test_never_starts_a_remote_or_missing_or_disabled_ollama(monkeypatch):
    st = _setup(monkeypatch)
    assert L.ensure_running("http://192.168.1.20:11434")[0] is False
    monkeypatch.setattr(L, "find_ollama", lambda: None)
    assert "isn't installed" in L.ensure_running("http://localhost:11434")[1]
    monkeypatch.setenv("FLEXIE_OLLAMA_AUTOSTART", "0")
    assert "auto-start is off" in L.ensure_running("http://localhost:11434")[1]
    assert st["started"] == []


def test_already_running_is_left_alone_and_retries_are_rate_limited(monkeypatch):
    st = _setup(monkeypatch, up_after_start=False)
    st["up"] = True
    assert L.ensure_running("http://localhost:11434") == (True, "Ollama is running.") and st["started"] == []
    st["up"] = False
    monkeypatch.setattr(L.time, "time", iter([1000.0, 1000.0, 1000.0, 1011.0] + [1012.0] * 50).__next__)
    assert L.ensure_running("http://localhost:11434", wait=10)[0] is False     # started, never answered
    assert "a moment ago" in L.ensure_running("http://localhost:11434")[1]      # no second spawn within a minute
    assert len(st["started"]) == 1
