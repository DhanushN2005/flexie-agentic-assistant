"""core/security/file_policy.py, the coding-tools file call sites and the autonomous build's file writes."""
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.security import file_policy as fp

WIN = sys.platform == "win32"
HOME = os.path.expanduser("~")


@pytest.mark.parametrize("path", [
    ".env", "sub/.env.local", "certs/server.pem", "keys/private.key", "id_rsa", ".git-credentials",
    os.path.join(HOME, ".ssh", "config"), os.path.join(HOME, ".aws", "config"),
    os.path.join(HOME, "AppData", "Roaming", "Microsoft", "Credentials", "x"),
    os.path.join(HOME, "AppData", "Local", "Google", "Chrome", "User Data", "Default", "Cookies"),
    os.path.join(HOME, "AppData", "Local", "Microsoft", "Edge", "User Data", "Default", "Login Data"),
    os.path.join(HOME, "AppData", "Roaming", "Mozilla", "Firefox", "Profiles", "x", "logins.json"),
    os.path.join(HOME, "NTUSER.DAT"), "flexie_vault.bin",
])
def test_secret_locations_are_never_readable(path, tmp_path):
    with pytest.raises(fp.PolicyDenied):
        fp.check_read(path, base=str(tmp_path))
    with pytest.raises(fp.PolicyDenied):
        fp.check_write(path, [str(tmp_path)])


@pytest.mark.skipif(not WIN, reason="Windows paths")
@pytest.mark.parametrize("path", ["C:\\Windows\\System32\\drivers\\etc\\hosts", "C:\\Program Files\\x\\a.txt",
                                  "C:\\Windows\\win.ini", "C:\\", "C:\\ProgramData\\x.txt"])
def test_system_locations_denied(path):
    with pytest.raises(fp.PolicyDenied):
        fp.check_read(path)
    with pytest.raises(fp.PolicyDenied):
        fp.check_write(path, ["C:\\"])


def test_ordinary_reads_allowed(tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    assert fp.check_read("notes.txt", base=str(tmp_path)).endswith("notes.txt")
    assert fp.check_read(str(tmp_path / "token_utils.py"))          # source named like a secret is readable


def test_writes_only_inside_roots(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    assert fp.check_write("src/app.py", [str(proj)]).startswith(os.path.realpath(str(proj)))
    for bad in ("../escape.txt", str(tmp_path / "other.txt")):
        with pytest.raises(fp.PolicyDenied):
            fp.check_write(bad, [str(proj)])
    with pytest.raises(fp.PolicyDenied):
        fp.check_write("x.txt", [])


def test_audit_log_is_not_writable_but_readable(tmp_path):
    with pytest.raises(fp.PolicyDenied):
        fp.check_write("flexie_audit.jsonl", [str(tmp_path)])
    assert fp.check_read("flexie_audit.jsonl", base=str(tmp_path))


def test_bad_syntax_and_unc(tmp_path):
    for bad in ("\\\\server\\share\\x", "a\x00b", "file.txt:stream", ""):
        with pytest.raises(fp.PolicyDenied):
            fp.check_write(bad, [str(tmp_path)])


def test_root_cannot_widen_to_system(tmp_path):
    if WIN:
        with pytest.raises(fp.PolicyDenied):
            fp.check_write("C:\\Windows\\Temp\\x.txt", ["C:\\Windows"])


def test_project_rules_apply_inside_flexie_project():
    from utils.path_jail import project_root
    with pytest.raises(fp.PolicyDenied):
        fp.check_write(os.path.join(project_root(), "core", "evil.py"))
    assert fp.check_write(os.path.join(project_root(), "workspace", "ok.txt"))


def test_extra_roots_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_AGENT_WRITE_ROOTS", str(tmp_path))
    assert fp.check_write(str(tmp_path / "a.txt"))
    assert fp.allowed(str(tmp_path / "a.txt"), "write") and not fp.allowed(".env", "read")


# ------------------------------------------------------------------------------------------- call sites
def test_coding_tools_file_tools_apply_the_policy(tmp_path, monkeypatch):
    from core import coding_tools as ct
    from core.tool_registry import ToolRegistry
    (tmp_path / "workspace").mkdir()
    monkeypatch.setattr(ct, "project_root", lambda: str(tmp_path))
    reg = ToolRegistry()
    ct.register_coding_tools(reg, MagicMock())
    w, r = reg.get("file.write").execute_fn, reg.get("file.read").execute_fn
    assert w("workspace/ok.txt", "fine").success
    assert not w("workspace/flexie_vault.bin", "x").success
    assert not w("workspace/flexie_audit.jsonl", "x").success
    assert not w("workspace/browser_session/x.txt", "x").success
    (tmp_path / "workspace" / "flexie_vault.bin").write_text("{}")
    assert not r("workspace/flexie_vault.bin").success
    assert r("workspace/ok.txt").data["content"] == "fine"


class _Orch:
    def __init__(self, base, plan, code="print('hi')\n"):
        answers = iter([json.dumps(plan)] + [code] * 20)
        self.brain = SimpleNamespace(ask=lambda *a, **k: next(answers, code))
        self.vision = None
        self.voice = SimpleNamespace(confirm=lambda q: False)
        self.ctx = SimpleNamespace(last_path=str(base), update=lambda **k: None)
        self.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        self.files = SimpleNamespace(open_item=lambda *a, **k: "Opening")
        self.current_mode = ""

    def speak(self, *a, **k):
        pass


def test_autonomous_build_keeps_model_paths_inside_the_project(tmp_path, monkeypatch):
    from engines.developer import DeveloperEngine
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: True)
    base = tmp_path / "base"
    base.mkdir()
    plan = {"folder_name": "Proj", "files": [{"name": "main.txt", "description": "ok"},
                                             {"name": "../../escaped.txt", "description": "evil"},
                                             {"name": ".env", "description": "evil"}],
            "main_file": "main.txt"}
    DeveloperEngine(_Orch(base, plan)).autonomous_build("make it")
    assert (base / "Proj" / "main.txt").exists()
    assert not (tmp_path / "escaped.txt").exists() and not (base / "Proj" / ".env").exists()


def test_autonomous_build_refuses_folder_escape(tmp_path):
    from engines.developer import DeveloperEngine
    base = tmp_path / "base"
    base.mkdir()
    plan = {"folder_name": "..\\..\\outside", "files": []}
    out = DeveloperEngine(_Orch(base, plan)).autonomous_build("make it")
    assert "refused" in out.lower()
    assert not (tmp_path.parent / "outside").exists()
