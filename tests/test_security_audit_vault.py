"""core/security/audit_log.py, core/features/audit.py, the controller audit hook and core/security/vault.py.

Everything uses tmp files (conftest points FLEXIE_AUDIT_LOG / FLEXIE_VAULT_PATH at tmp); the real .env is never
read or written and `migrate` is not run."""
import json
import os
import sys
from types import SimpleNamespace

import pytest

from core.security import audit_log
from core.security.audit_log import AuditLog

WIN = sys.platform == "win32"


# ------------------------------------------------------------------------------------------- audit log
def test_records_are_chained_and_verify(tmp_path):
    log = AuditLog(str(tmp_path / "a.jsonl"))
    for i in range(5):
        assert log.record("file.delete", source="user", result="ok", detail=f"deleted {i}.txt")
    lines = (tmp_path / "a.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["prev"] == audit_log.GENESIS
    import hashlib
    assert json.loads(lines[1])["prev"] == hashlib.sha256(lines[0].encode()).hexdigest()
    check = log.verify_chain()
    assert check.ok and check.entries == 5
    e = log.entries()[0]
    assert set(e) >= {"ts", "action", "source", "result", "prev"}


@pytest.mark.parametrize("tamper", ["edit", "delete", "insert", "reorder"])
def test_tampering_is_detected(tmp_path, tamper):
    path = tmp_path / "a.jsonl"
    log = AuditLog(str(path))
    for i in range(4):
        log.record("power", detail=f"step {i}")
    lines = path.read_text(encoding="utf-8").splitlines()
    if tamper == "edit":
        lines[1] = lines[1].replace("step 1", "step X")
    elif tamper == "delete":
        del lines[1]
    elif tamper == "insert":
        lines.insert(2, lines[1])
    else:
        lines[1], lines[2] = lines[2], lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    check = log.verify_chain()
    assert not check.ok and check.line >= 2 and check.problem


def test_secrets_are_stripped(tmp_path):
    log = AuditLog(str(tmp_path / "a.jsonl"))
    key = "gsk_" + "AbC123xyz" * 5
    log.record("email.send", detail=f"api key {key}", extra={"token": f"Bearer {key}"})
    text = (tmp_path / "a.jsonl").read_text(encoding="utf-8")
    assert key not in text and "REDACTED" in text


def test_source_normalised_and_classification():
    assert audit_log.normalise_source("automation") == "schedule"
    assert audit_log.normalise_source("agent") == "agent"
    assert audit_log.normalise_source("weird") == "system"
    assert audit_log.classify_action("shut down the computer") == "power"
    assert audit_log.classify_action("send an email to bob saying hi") == "email.send"
    assert audit_log.classify_action("delete report.docx") == "file.delete"
    assert audit_log.classify_action("install the weather skill") == "skill.install"
    assert audit_log.classify_action("open notepad") == "approved_action"


def test_rotation_keeps_the_chain(tmp_path):
    path = tmp_path / "a.jsonl"
    log = AuditLog(str(path), max_bytes=600)
    for i in range(12):
        log.record("sandbox.run", detail=f"run {i} " + "x" * 40)
    rotated = log.rotated_files()
    assert rotated and path.exists()
    assert log.verify_chain().ok
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["prev"] != audit_log.GENESIS
    for p in rotated:                                     # remove the older files: the link is now unverifiable
        os.replace(p, p + ".moved")
    assert not log.verify_chain().ok


def test_record_never_raises(tmp_path):
    log = AuditLog(str(tmp_path))                          # a directory, not a file
    assert log.record("x") is None


def test_today_and_default_log_uses_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_AUDIT_LOG", str(tmp_path / "d.jsonl"))
    audit_log.record("power", source="user", result="ok")
    assert (tmp_path / "d.jsonl").exists()
    assert [e["action"] for e in audit_log.today()] == ["power"]


# ------------------------------------------------------------------------------------------- feature intents
class _Orch:
    def __init__(self):
        self.said = []

    def speak(self, text, **k):
        self.said.append(text)


def test_feature_intents_match_and_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_AUDIT_LOG", str(tmp_path / "f.jsonl"))
    import importlib

    from core import feature_registry as fr
    import core.features.audit as fa
    importlib.reload(fa)                                   # (re-)register even if another test reset the registry
    for intent, cmd in (("audit_today", "what did you do today"), ("audit_show", "show the audit log"),
                        ("audit_verify", "verify the audit log"), ("audit_show", "flexie show me the audit trail")):
        feat = fr._FEATURES[intent]
        assert feat.effect == "read" and any(rx.search(cmd) for rx, _c in feat.patterns), cmd
    assert not any(rx.search("show the weather") for rx, _c in fr._FEATURES["audit_show"].patterns)
    orch = _Orch()
    fa.handle_today(orch, "what did you do today")
    assert "nothing" in orch.said[-1]
    audit_log.record("email.send", result="executed")
    audit_log.record("sandbox.run", source="agent", result="exit 1")
    fa.handle_today(orch, "what did you do today")
    assert "2 actions" in orch.said[-1] and "1 of them did not succeed" in orch.said[-1]
    fa.handle_show(orch, "show the audit log")
    assert "sandboxed run" in orch.said[-1]
    fa.handle_verify(orch, "verify the audit log")
    assert "intact" in orch.said[-1]
    p = tmp_path / "f.jsonl"
    p.write_text(p.read_text(encoding="utf-8").replace("email.send", "power"), encoding="utf-8")
    fa.handle_verify(orch, "verify the audit log")
    assert "failed verification" in orch.said[-1]


# ------------------------------------------------------------------------------------------- controller hook
def test_controller_records_an_approved_action(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_AUDIT_LOG", str(tmp_path / "c.jsonl"))
    from core.controller import FlexieController
    ctl = FlexieController.__new__(FlexieController)
    ctl.pending_confirmation = "delete old_report.txt"
    ctl.pending_request_id = None
    ctl.permission_system = None
    ctl._cmd_source = "user"
    ctl.logger = SimpleNamespace(debug=lambda *a, **k: None)
    ctl.orch = SimpleNamespace(speak=lambda *a, **k: None)
    ctl._invoke = lambda command, trace=None: "executed"
    assert ctl._approve_pending() == "executed"
    rec = audit_log.entries()[-1]
    assert rec["action"] == "file.delete" and rec["result"] == "executed" and rec["source"] == "user"
    assert rec["approval"] == "spoken" and "old_report.txt" in rec["detail"]


# ------------------------------------------------------------------------------------------- vault
@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_vault_roundtrip_encrypted_names_only(tmp_path):
    from core.security.vault import Vault
    v = Vault(str(tmp_path / "v.bin"))
    secret = "gsk_" + "Zz9" * 15
    v.set("GROQ_API_KEY", secret)
    raw = (tmp_path / "v.bin").read_text(encoding="utf-8")
    assert secret not in raw and "GROQ_API_KEY" in raw
    assert v.get("GROQ_API_KEY") == secret and v.names() == ["GROQ_API_KEY"]
    assert v.delete("GROQ_API_KEY") and not v.delete("GROQ_API_KEY") and v.names() == []


@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_ctypes_dpapi_matches_pywin32_format(tmp_path):
    from core.security import vault
    blob = vault._ctypes_dpapi(b"hello", protect=True)
    assert vault._unprotect(blob) == b"hello"
    assert vault._ctypes_dpapi(vault._protect(b"x2"), protect=False) == b"x2"


@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_environment_wins_over_vault(tmp_path):
    from core.security.vault import Vault, load_into_environ
    p = str(tmp_path / "v.bin")
    v = Vault(p)
    v.set("GROQ_API_KEY", "from-vault-1")
    v.set("GEMINI_API_KEY", "from-vault-2")
    env = {"GROQ_API_KEY": "from-env", "GEMINI_API_KEY": ""}
    assert load_into_environ(env, path=p) == ["GEMINI_API_KEY"]
    assert env == {"GROQ_API_KEY": "from-env", "GEMINI_API_KEY": "from-vault-2"}


@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_config_reads_vault_only_when_env_is_empty(tmp_path, monkeypatch):
    from core.security.vault import Vault
    from utils import config
    p = str(tmp_path / "v.bin")
    Vault(p).set("MISTRAL_API_KEY", "vault-mistral")
    monkeypatch.setenv("FLEXIE_VAULT_PATH", p)
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    assert config.Config.get_api_key("mistral") == "vault-mistral"
    monkeypatch.setenv("MISTRAL_API_KEY", "env-mistral")
    assert config.Config.get_api_key("mistral") == "env-mistral"
    monkeypatch.delenv("MISTRAL_API_KEY")
    monkeypatch.setenv("FLEXIE_NO_VAULT", "1")
    assert config.Config.get_api_key("mistral") == ""
    monkeypatch.delenv("FLEXIE_NO_VAULT")
    env_before = dict(os.environ)
    assert config._load_vault_keys() == ["MISTRAL_API_KEY"]
    assert os.environ["MISTRAL_API_KEY"] == "vault-mistral"
    os.environ.clear()
    os.environ.update(env_before)


def test_config_without_vault_file_changes_nothing(tmp_path, monkeypatch):
    from utils import config
    monkeypatch.setenv("FLEXIE_VAULT_PATH", str(tmp_path / "none.bin"))
    monkeypatch.delenv("COHERE_API_KEY", raising=False)
    assert config._load_vault_keys() == [] and config.Config.get_api_key("cohere") == ""


def test_vault_cli_set_list_delete(tmp_path, monkeypatch):
    from core.security import vault
    monkeypatch.setenv("FLEXIE_VAULT_PATH", str(tmp_path / "v.bin"))
    out = []
    if not WIN:
        assert vault.main(["list"], out=out.append) == 2 and "only on Windows" in out[0]
        return
    asked = []
    assert vault.main(["set", "OPENAI_API_KEY"], getpass_fn=lambda prompt: asked.append(prompt) or "sk-test-123",
                      out=out.append) == 0
    assert "hidden" in asked[0] and "sk-test-123" not in " ".join(out)
    assert vault.main(["list"], out=out.append) == 0 and out[-1] == "OPENAI_API_KEY"
    assert vault.main(["set", "bad name"], getpass_fn=lambda p: "x", out=out.append) == 1
    assert vault.main(["delete", "OPENAI_API_KEY"], out=out.append) == 0
    assert vault.main(["delete", "OPENAI_API_KEY"], out=out.append) == 1
    assert [e["action"] for e in audit_log.entries()][-2:] == ["vault.set", "vault.delete"]


def test_non_windows_refuses(monkeypatch, tmp_path):
    from core.security import vault
    monkeypatch.setattr(vault.sys, "platform", "linux")
    out = []
    assert vault.main(["list"], out=out.append) == 2 and "only on Windows" in out[0]
    assert vault.get_secret("X") is None and vault.load_into_environ({}) == []
    with pytest.raises(vault.VaultError):
        vault.Vault(str(tmp_path / "v.bin")).set("X", "y")


def test_env_migration_text_helpers():
    from core.security.vault import env_secrets, env_without
    text = ("# comment\nGROQ_API_KEY=gsk_abc\nFLEXIE_MODE=professional\nexport GITHUB_TOKEN='ghp_x'\n"
            "EMPTY_API_KEY=\nFLEXIE_PASS=\"p w\"\r\n# OLD_API_KEY=commented\n")
    found = env_secrets(text)
    assert found == {"GROQ_API_KEY": "gsk_abc", "GITHUB_TOKEN": "ghp_x", "FLEXIE_PASS": "p w"}
    new = env_without(text, found)
    assert "gsk_abc" not in new and "ghp_x" not in new and "p w" not in new
    assert "FLEXIE_MODE=professional" in new and "# OLD_API_KEY=commented" in new
    assert "# GROQ_API_KEY is kept in the encrypted vault" in new and new.count("\r\n") == 1
