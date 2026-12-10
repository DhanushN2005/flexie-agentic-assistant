"""core/security/sandbox.py and its call sites (coding_tools terminal/test/python exec, developer terminal and the
autonomous build's script run, coding_agents.launch_python). Real child processes, tmp folders only."""
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core.security import sandbox

WIN = sys.platform == "win32"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FLEXIE_SANDBOX", "1")


def _py(code):
    return [sys.executable, "-c", code]


# ------------------------------------------------------------------------------------------- environment
def test_env_has_no_secrets_and_soft_blocks_network(monkeypatch):
    for k in ("GROQ_API_KEY", "GITHUB_TOKEN", "MY_SECRET_THING", "DB_PASSWORD", "FLEXIE_PASS", "SOME_KEY"):
        monkeypatch.setenv(k, "x" * 20)
    env = sandbox.sandbox_env(allow_network=False, extra={"OPENAI_API_KEY": "sk-x", "FOO": "bar"})
    assert not any(sandbox.is_secret_env_name(k) for k in env)
    assert "OPENAI_API_KEY" not in env and env["FOO"] == "bar"
    assert env["HTTPS_PROXY"] == sandbox.BLOCKED_PROXY and env["HTTP_PROXY"] == sandbox.BLOCKED_PROXY
    assert env["PIP_NO_INDEX"] == "1" and "PATH" in {k.upper() for k in env}
    open_env = sandbox.sandbox_env(allow_network=True)
    assert open_env.get("HTTPS_PROXY") != sandbox.BLOCKED_PROXY


def test_secret_name_rule():
    for bad in ("GROQ_API_KEY", "X_TOKEN", "AWS_SECRET_ACCESS_KEY", "PASSWORD", "FLEXIE_PASS", "client_secret"):
        assert sandbox.is_secret_env_name(bad), bad
    for ok in ("PATH", "PATHEXT", "COMSPEC", "TEMP", "KEYBOARD_LAYOUT", "TOKENIZERS_PARALLELISM"):
        assert not sandbox.is_secret_env_name(ok), ok


def test_cwd_must_be_inside_root(tmp_path):
    inner = tmp_path / "proj"
    inner.mkdir()
    assert sandbox.resolve_cwd(str(inner), str(tmp_path)) == os.path.realpath(str(inner))
    with pytest.raises(sandbox.SandboxError):
        sandbox.resolve_cwd(str(tmp_path), str(inner))
    with pytest.raises(sandbox.SandboxError):
        sandbox.resolve_cwd(str(tmp_path / "missing"), str(tmp_path))
    if WIN:
        with pytest.raises(sandbox.SandboxError):
            sandbox.resolve_cwd("C:\\Windows", "C:\\")


def test_argv_must_be_a_list(tmp_path):
    with pytest.raises(sandbox.SandboxError):
        sandbox.run_sandboxed("echo hi", cwd=str(tmp_path), root=str(tmp_path))
    with pytest.raises(sandbox.SandboxError):
        sandbox.run_sandboxed([], cwd=str(tmp_path), root=str(tmp_path))


# ------------------------------------------------------------------------------------------- real runs
def test_run_strips_keys_and_records_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "a1" * 20)
    res = sandbox.run_sandboxed(_py("import os;print(os.environ.get('GROQ_API_KEY'), os.getcwd())"),
                                cwd=str(tmp_path), root=str(tmp_path), timeout=30)
    assert res.ok and res.returncode == 0
    assert res.stdout.split()[0] == "None"
    assert os.path.normcase(res.stdout.split(None, 1)[1].strip()) == os.path.normcase(os.path.realpath(tmp_path))
    if WIN:
        assert res.contained
    from core.security import audit_log
    last = audit_log.entries()[-1]
    assert last["action"] == "sandbox.run" and last["source"] == "agent" and last["result"] == "ok"
    assert "gsk_" not in str(last)


def test_timeout_kills_the_whole_tree(tmp_path):
    marker = tmp_path / "child.pid"
    code = ("import subprocess,sys,time\n"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
            f"open(r'{marker}','w').write(str(p.pid))\n"
            "time.sleep(60)\n")
    t0 = time.monotonic()
    res = sandbox.run_sandboxed(_py(code), cwd=str(tmp_path), root=str(tmp_path), timeout=3)
    assert res.timed_out and not res.ok
    assert time.monotonic() - t0 < 20
    deadline = time.monotonic() + 5
    pid = int(marker.read_text()) if marker.exists() else None
    if pid is not None:
        import psutil
        while time.monotonic() < deadline:
            if not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                break
            time.sleep(0.2)
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_output_is_capped_to_the_tail(tmp_path):
    res = sandbox.run_sandboxed(_py("print('A'*50000); print('LAST')"), cwd=str(tmp_path), root=str(tmp_path),
                                timeout=30, max_output=1000)
    assert res.truncated and len(res.stdout) <= 1000 and res.stdout.strip().endswith("LAST")


@pytest.mark.skipif(not WIN, reason="Job Objects are Windows only")
def test_memory_cap_applies(tmp_path):
    res = sandbox.run_sandboxed(_py("x = bytearray(600 * 1024 * 1024); print('allocated')"), cwd=str(tmp_path),
                                root=str(tmp_path), timeout=30, memory_mb=200)
    assert res.contained and res.returncode != 0 and "allocated" not in res.stdout


def test_missing_program_raises_file_not_found(tmp_path):
    with pytest.raises((FileNotFoundError, OSError)):
        sandbox.run_sandboxed(["definitely-not-a-real-binary-xyz"], cwd=str(tmp_path), root=str(tmp_path))


def test_enabled_flag(monkeypatch):
    monkeypatch.setenv("FLEXIE_SANDBOX", "0")
    assert not sandbox.enabled()
    monkeypatch.setenv("FLEXIE_SANDBOX", "1")
    assert sandbox.enabled()


# ------------------------------------------------------------------------------------------- call sites
@pytest.fixture
def tools(tmp_path, monkeypatch):
    from core import coding_tools as ct
    from core.tool_registry import ToolRegistry
    root = str(tmp_path)
    for mod in ("core.coding_tools",):
        monkeypatch.setattr(f"{mod}.project_root", lambda: root)
    reg = ToolRegistry()
    ct.register_coding_tools(reg, SimpleNamespace(memory_manager=None, voice=SimpleNamespace(confirm=lambda q: True)))
    return reg


def _fn(reg, name):
    return reg.get(name).execute_fn


def test_terminal_run_goes_through_the_sandbox(tools, on, tmp_path):
    seen = {}

    def fake(argv, **kw):
        seen.update(kw, argv=argv)
        return sandbox.SandboxResult(args=argv, returncode=0, stdout="hi", contained=True)

    with patch("core.security.sandbox.run_sandboxed", side_effect=fake), \
            patch("core.coding_tools.subprocess.run", side_effect=AssertionError("must not bypass the sandbox")):
        res = _fn(tools, "terminal.run")("git status")
    assert res.success and res.data["output"] == "hi"
    assert seen["allow_network"] is False and seen["cwd"] == str(tmp_path) and seen["argv"][1:] == ["status"]


def test_terminal_run_timeout_in_sandbox(tools, on):
    with patch("core.security.sandbox.run_sandboxed",
               return_value=sandbox.SandboxResult(args=["git"], returncode=-1, timed_out=True)):
        res = _fn(tools, "terminal.run")("git status", timeout=2)
    assert not res.success and "Timeout" in res.message


def test_terminal_run_falls_back_when_sandbox_off(tools, monkeypatch):
    monkeypatch.setenv("FLEXIE_SANDBOX", "0")
    with patch("core.security.sandbox.run_sandboxed", side_effect=AssertionError("sandbox is off")), \
            patch("core.coding_tools.subprocess.run", return_value=MagicMock(stdout="ok", stderr="", returncode=0)):
        assert _fn(tools, "terminal.run")("git status").success


def test_test_run_and_python_exec_use_the_sandbox(tools, on, tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_a(): pass\n")
    calls = []

    def fake(argv, **kw):
        calls.append(argv)
        return sandbox.SandboxResult(args=argv, returncode=0, stdout="1 passed")

    monkeypatch.setenv("FLEXIE_ALLOW_UNSANDBOXED_EXEC", "1")       # no Docker: the host path is the sandbox now
    with patch("core.security.sandbox.run_sandboxed", side_effect=fake), \
            patch("core.coding_tools.subprocess.run", side_effect=AssertionError("bypass")):
        assert _fn(tools, "test.run")("tests/test_x.py").success
        assert _fn(tools, "python.exec")("print(1)").success
    assert calls[0][1:3] == ["-m", "pytest"] and calls[1][1] == "-c"


def test_python_exec_really_runs_sandboxed(tools, on, monkeypatch):
    monkeypatch.setenv("FLEXIE_ALLOW_UNSANDBOXED_EXEC", "1")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "b2" * 20)
    res = _fn(tools, "python.exec")("import os; print('key', os.environ.get('GROQ_API_KEY'))")
    assert res.success and "key None" in res.data["output"]


class _Orch:
    def __init__(self):
        self.brain = SimpleNamespace(ask=lambda *a, **k: "summary")
        self.vision = None
        self.voice = SimpleNamespace(confirm=lambda q: True)
        self.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        self.spoken = []

    def speak(self, text, **k):
        self.spoken.append(text)


def test_developer_terminal_uses_the_sandbox(on, tmp_path, monkeypatch):
    from engines.developer import DeveloperEngine
    eng = DeveloperEngine(_Orch())
    monkeypatch.setattr(DeveloperEngine, "_project_root", staticmethod(lambda: str(tmp_path)))
    seen = {}

    def fake(argv, **kw):
        seen.update(kw)
        return sandbox.SandboxResult(args=argv, returncode=0, stdout="hello")

    with patch("core.security.sandbox.run_sandboxed", side_effect=fake), \
            patch("engines.developer.subprocess.run", side_effect=AssertionError("bypass")):
        out = eng.execute_terminal("git --version")
    assert "hello" in out and seen["cwd"] == str(tmp_path) and seen["timeout"] == 15


def test_developer_generated_script_runs_sandboxed(on, tmp_path, monkeypatch):
    from engines.developer import DeveloperEngine
    eng = DeveloperEngine(_Orch())
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "c3" * 20)
    script = tmp_path / "main.py"
    script.write_text("import os\nprint('key', os.environ.get('GROQ_API_KEY'))\n")
    out = eng._run_generated_script(str(script), str(tmp_path))
    assert "key None" in out and "Execution Failure" not in out
    script.write_text("raise SystemExit(3)\n")
    assert "Execution Failure" in eng._run_generated_script(str(script), str(tmp_path))


def test_developer_generated_script_old_path_when_off(tmp_path, monkeypatch):
    from engines.developer import DeveloperEngine
    monkeypatch.setenv("FLEXIE_SANDBOX", "0")
    used = {}

    class Ex:
        def __init__(self, timeout, allow_host_fallback):
            used["fallback"] = allow_host_fallback

        def run_python_script(self, path):
            return "ran"

    assert DeveloperEngine(_Orch())._run_generated_script(str(tmp_path / "m.py"), str(tmp_path), Ex) == "ran"
    assert used["fallback"] is True


@pytest.mark.skipif(not WIN, reason="Job Objects are Windows only")
def test_launch_python_puts_the_game_in_a_job(on, tmp_path):
    from core import coding_agents as ca
    (tmp_path / "game.py").write_text("import time\ntime.sleep(2)\n")
    before = set(sandbox._LIVE_JOBS)
    assert ca.launch_python(str(tmp_path), "game.py", wait_s=0.5)[0] == "running"
    new = set(sandbox._LIVE_JOBS) - before
    assert new
    for pid in new:
        proc, job = sandbox._LIVE_JOBS.pop(pid)
        job.close()                                     # kill-on-close ends the game
        proc.wait(timeout=10)


def test_contain_ignores_fakes_and_disabled(monkeypatch):
    assert sandbox.contain(SimpleNamespace(pid=1)) is False
    monkeypatch.setenv("FLEXIE_SANDBOX", "0")
    assert sandbox.contain(subprocess.Popen) is False
