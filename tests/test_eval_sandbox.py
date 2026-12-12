"""The eval sandbox (evals/sandbox.py): the copy holds no private data, and the guards record actions instead of running them.

The guards change the process they run in for good, so they are exercised in a child process.
"""
import json
import subprocess
import sys
from pathlib import Path

from evals import sandbox

CHILD = r'''
import json, os, socket, subprocess, webbrowser, sys
from evals import sandbox
rec = sandbox.install_guards(live=False)
out = {}
# Every call below goes to a guard that only records it. The commands are harmless anyway ("/?" only prints help),
# so even a broken guard could not shut the machine down; the test checks they were recorded, never run.
p = subprocess.Popen(["notepad.exe", "/?"])
out["popen_fake"] = type(p).__name__
class Sub(subprocess.Popen):                             # libraries subclass Popen: that must keep working
    pass
out["subclass_ok"] = type(Sub(["x"])).__name__ == "Sub"
probe = subprocess.run([sys.executable, "--version"], capture_output=True, text=True)
out["probe_real"] = "Python" in (probe.stdout + probe.stderr)
out["run_rc"] = subprocess.run(["shutdown", "/?"]).returncode
os.system("shutdown /?")  # noqa: S605 - guarded call under test, see the comment above
if hasattr(os, "startfile"):
    os.startfile("C:\\Windows\\notepad.exe")
webbrowser.open("https://example.com")
try:
    socket.create_connection(("8.8.8.8", 53), timeout=2)
    out["network"] = "connected"
except OSError:
    out["network"] = "blocked"
import pyautogui
pyautogui.write("hello")
pyautogui.getActiveWindow()
import smtplib
smtplib.SMTP("smtp.example.com").sendmail("a@b.c", ["d@e.f"], "x")
if sys.platform == "win32":
    import ctypes
    ctypes.windll.user32.LockWorkStation()
    out["user32_read_ok"] = bool(ctypes.windll.user32.GetForegroundWindow() is not None)
try:
    from playwright.sync_api import sync_playwright
    sync_playwright()
    out["browser"] = "launched"
except sandbox.Blocked:
    out["browser"] = "blocked"
out["actions"] = rec.actions
print("CHILD " + json.dumps(out))
'''


def _child():
    p = subprocess.run([sys.executable, "-c", CHILD], cwd=Path(sandbox.PROJECT), capture_output=True, text=True,
                       timeout=120)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("CHILD ")), None)
    assert line, p.stdout + p.stderr
    return json.loads(line[6:])


def test_guards_record_every_kind_of_action_instead_of_running_it():
    out = _child()
    acts = " | ".join(out["actions"])
    assert out["popen_fake"] == "_GuardPopen" and out["run_rc"] == 0
    assert out["subclass_ok"] and out["probe_real"]                 # version probes really run, read-only
    for expected in ("process: notepad.exe /?", "process: shutdown /?", "os.system: shutdown /?", "browser.open",
                     "network", "pyautogui.write: hello", "smtp.connect", "smtp.sendmail", "browser.launch"):
        assert expected in acts, expected
    assert out["network"] == "blocked" and out["browser"] == "blocked"
    assert "read pyautogui.getActiveWindow" in acts                 # a look, not an action
    if sys.platform == "win32":
        assert "os.startfile" in acts and "user32.LockWorkStation" in acts
        assert out["user32_read_ok"]                                # harmless calls still work


def test_sandbox_copy_has_no_private_data(tmp_path):
    root = sandbox.create(live=False, base=tmp_path)
    try:
        assert (root / "core" / "orchestrator.py").is_file() and (root / "evals" / "sandbox.py").is_file()
        assert not (root / ".env").exists()                          # keys only for live runs
        leaked = [p for p in root.rglob("*") if p.suffix in (".db", ".jsonl", ".log") or p.name == "__pycache__"]
        assert leaked == []
        env = sandbox.env_for(root)
        assert env["USERPROFILE"].startswith(str(root)) and env["FLEXIE_DATA_DIR"].startswith(str(root))
        assert not any(k.endswith("_API_KEY") for k in env) and env["FLEXIE_LOCAL_FIRST"] == "0"
    finally:
        sandbox.remove(root)
    assert not root.exists()


def test_remove_only_deletes_sandbox_folders(tmp_path):
    other = tmp_path / "keep-me"
    other.mkdir()
    sandbox.remove(other)
    assert other.exists()
