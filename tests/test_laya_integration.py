"""Laya integration glue: domain map in step with the training schema, sidecar housekeeping, install script, shadow report."""
import json

from core.agent import decision, sidecar


def test_domain_json_matches_training_schema():
    from training.laya_schema import DOMAINS
    on_disk = json.loads((sidecar.ROOT / "core" / "agent" / "laya_domains.json").read_text(encoding="utf-8"))
    assert on_disk == {d: list(m) for d, m in DOMAINS.items()}


def test_domains_loaded_at_import_so_same_domain_agreement_works():
    decision._load_domains()                     # other tests replace the map; reload the shipped one
    assert decision._same_domain("mail_send", "mail")
    assert not decision._same_domain("mail_send", "system")
    d = decision.Decision("act", "time_notes", "alarm", "auto", 0.97)
    assert decision.reconcile("remind_me", 1.0, d).do == "exact"        # same domain: agree, run exact


def test_sidecar_never_starts_without_a_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEXIE_LAYA_MODEL", str(tmp_path / "missing"))
    monkeypatch.setattr(sidecar, "healthy", lambda *a, **k: False)
    started = []
    monkeypatch.setattr(sidecar.subprocess, "Popen", lambda *a, **k: started.append(a))
    assert sidecar.ensure_running() == "unavailable" and not started


def test_sidecar_never_starts_for_a_remote_url(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text("{}")
    monkeypatch.setenv("FLEXIE_LAYA_MODEL", str(tmp_path))
    monkeypatch.setenv("FLEXIE_LAYA_URL", "http://example.com:8765")
    monkeypatch.setattr(sidecar, "healthy", lambda *a, **k: False)
    monkeypatch.setattr(sidecar.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")))
    assert sidecar.ensure_running() == "unavailable"


def test_sidecar_starts_once_and_keeps_token_off_argv(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text("{}")
    fake_py = tmp_path / "python.exe"
    fake_py.write_text("")
    monkeypatch.setenv("FLEXIE_LAYA_MODEL", str(tmp_path))
    monkeypatch.setenv("FLEXIE_LAYA_PYTHON", str(fake_py))
    monkeypatch.delenv("FLEXIE_LAYA_TOKEN", raising=False)
    monkeypatch.setattr(sidecar, "healthy", lambda *a, **k: False)
    monkeypatch.setattr(sidecar, "_proc", None)
    monkeypatch.setattr(sidecar, "_last_attempt", 0.0)
    calls = []

    class P:
        pid = 1
        def poll(self):
            return None
    monkeypatch.setattr(sidecar.subprocess, "Popen", lambda argv, **k: calls.append((argv, k)) or P())
    assert sidecar.ensure_running(now=100.0) == "starting"
    assert sidecar.ensure_running(now=101.0) == "starting" and len(calls) == 1       # no second process
    argv, kw = calls[0]
    assert "--token" not in argv and kw["env"]["FLEXIE_LAYA_TOKEN"]
    monkeypatch.delenv("FLEXIE_LAYA_TOKEN", raising=False)


def test_laya_stage_starts_sidecar_only_when_unreachable(monkeypatch):
    from core.agent import _laya_stage
    monkeypatch.setenv("FLEXIE_LAYA", "on")
    ensured = []
    monkeypatch.setattr("core.agent.sidecar.ensure_running", lambda *a, **k: ensured.append(1) or "starting")
    monkeypatch.setattr(decision, "decide", lambda t, call=None: None)
    act = _laya_stage(object(), "open chrome please", "open chrome please", "app_op", 1.0, False, 0, "user")
    assert ensured and act.do == "exact"                      # Laya unavailable: router decides as before
    ensured.clear()
    monkeypatch.setattr(decision, "decide", lambda t, call=None: decision.Decision("act", "system", "app_op", "auto", 0.97))
    _laya_stage(object(), "open chrome please", "open chrome please", "app_op", 1.0, False, 0, "user")
    assert not ensured


def test_shadow_report_runs(tmp_path, capsys):
    from evals import shadow_report
    log = tmp_path / "s.jsonl"
    log.write_text(json.dumps({"t": "x", "text": "shut down", "router": ["power", 0.97], "laya": {"kind": "chat", "domain": "", "intent": "", "route": "auto", "p": 0.9, "ms": 80}, "would": "agent", "why": "w"}) + "\n")
    assert shadow_report.main(str(log)) == 0
    assert "power" in capsys.readouterr().out
