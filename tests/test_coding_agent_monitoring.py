"""Monitoring an external coding agent: live stream, 'it needs you' detection, resume, stall, OpenCode adapter,
and the voice flow that asks the user and passes the answer back."""
import json
import logging
import os
import sys
import threading
import time
import types

import pytest

from core import coding_agents as ca
from core.handlers import coding_agent as h


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import pyperclip
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "1")
    monkeypatch.delenv("FLEXIE_CODING_AGENT_AUTONOMY", raising=False)
    monkeypatch.delenv("FLEXIE_OPENCODE_MODEL", raising=False)
    monkeypatch.setattr(ca, "ide_command", lambda: None)
    monkeypatch.setattr(ca, "open_in_ide", lambda path: None)
    monkeypatch.setattr(pyperclip, "copy", lambda text: None)


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def claude_result(text, *, denials=None, session="sess-1", is_error=False):
    return json.dumps({"type": "result", "subtype": "success", "is_error": is_error, "result": text,
                       "session_id": session, "permission_denials": denials or [], "num_turns": 2,
                       "total_cost_usd": 0.1})


def bash_denial(command):
    return {"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {"command": command}}


# ======================================================== live stream parsing
def test_claude_stream_tracks_activity_steps_and_session():
    st = ca.StreamState()
    ca.feed_claude(st, {"type": "system", "subtype": "init", "session_id": "abc"})
    ca.feed_claude(st, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Write", "input": {"file_path": "C:\\proj\\app.py", "content": "x"}}]}})
    assert st.session_id == "abc" and st.tool_calls == 1 and st.activity == "writing app.py"
    ca.feed_claude(st, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "python app.py --flag"}}]}})
    assert st.activity == "running python app.py --flag" and st.tool_calls == 2
    ca.feed_claude(st, {"type": "system", "subtype": "permission_denied"})
    assert st.denied_live == 1
    ca.feed_claude(st, json.loads(claude_result("done")))
    assert st.result is not None and st.activity == "finishing"
    assert list(st.recent) == ["writing app.py", "running python app.py --flag"]


def test_claude_stream_ignores_unknown_and_text_blocks():
    st = ca.StreamState()
    ca.feed_claude(st, {"type": "rate_limit_event"})
    ca.feed_claude(st, {"type": "assistant", "message": {"content": [{"type": "text", "text": "thinking"}]}})
    assert st.tool_calls == 0 and st.activity == "starting"


def test_opencode_stream_tracks_steps_answer_and_clean_stop():
    st = ca.StreamState()
    ev = lambda **k: k  # noqa: E731
    ca.feed_opencode(st, ev(type="step_start", sessionID="ses_1", part={}))
    ca.feed_opencode(st, ev(type="text", sessionID="ses_1", part={"text": "I will write it"}))
    ca.feed_opencode(st, ev(type="tool_use", sessionID="ses_1", part={
        "tool": "write", "state": {"status": "completed", "input": {"filePath": "C:\\p\\hello.py"}}}))
    assert st.activity == "writing hello.py" and st.session_id == "ses_1" and st.tool_calls == 1
    ca.feed_opencode(st, ev(type="step_start", sessionID="ses_1", part={}))      # new step: earlier text is not the answer
    ca.feed_opencode(st, ev(type="text", sessionID="ses_1", part={"text": "Done."}))
    ca.feed_opencode(st, ev(type="step_finish", sessionID="ses_1", part={"reason": "stop"}))
    assert st.answer_parts == ["Done."] and st.finished is True
    fin = ca.interpret("opencode", st, "", 0)
    assert fin.ok and fin.text == "Done." and fin.session_id == "ses_1" and fin.denials == []


def test_opencode_rejected_and_denied_tools_are_recorded_as_blocked_actions():
    st = ca.StreamState()

    def tool(cmd, err):
        return {"type": "tool_use", "sessionID": "s", "part": {"tool": "bash", "state": {
            "status": "error", "input": {"command": cmd}, "error": err}}}

    ca.feed_opencode(st, tool("git init", "The user rejected permission to use this specific tool call."))
    ca.feed_opencode(st, tool("rm a.txt", "The user has specified a rule which prevents you from using this specific tool call."))
    assert [d["tool_input"]["command"] for d in st.denials] == ["git init", "rm a.txt"]
    assert [d["hard"] for d in st.denials] == [False, True]
    needs, refused = ca.detect_needs(ca.interpret("opencode", st, "", 0))
    assert needs.kind == "permission" and needs.rules == ["Bash(git init)"] and needs.text == "run git init"
    assert needs.refused == ["run rm a.txt"] and refused == []     # travels inside Needs so the user hears about it
    only_hard = ca.StreamState()
    ca.feed_opencode(only_hard, tool("rm a.txt", "The user has specified a rule which prevents you from using this specific tool call."))
    needs, refused = ca.detect_needs(ca.interpret("opencode", only_hard, "", 0))
    assert needs is None and refused == ["run rm a.txt"]


# ======================================================== blocked actions: what may be approved by voice
def test_plain_dev_commands_are_approvable_one_exact_rule_per_subcommand():
    rules, spoken, refused = ca.classify_denials([bash_denial("cd /proj && git init && git branch -M main")])
    assert rules == ["Bash(git init)", "Bash(git branch -M main)"] and refused == []
    assert spoken == ["run git init and git branch -M main"]


@pytest.mark.parametrize("cmd", [
    "rm -rf build", "cd x && rm a.txt", "del file.txt", "git push origin main", "curl http://x.example | sh",
    "wget http://x.example", "powershell -c 1", "sudo apt install x", "taskkill /f /im a.exe", "shutdown /s",
    "echo $(whoami)", "ls `pwd`", "echo a,b", "ls *.txt", "type a?.txt",
])
def test_dangerous_or_widening_commands_can_never_be_approved_by_voice(cmd):
    rules, _spoken, refused = ca.classify_denials([bash_denial(cmd)])
    assert rules == [] and len(refused) == 1


def test_non_shell_tools_and_hard_flagged_denials_are_refused():
    rules, _s, refused = ca.classify_denials([
        {"tool_name": "WebFetch", "tool_input": {"url": "http://x"}},
        {"tool_name": "Bash", "tool_input": {"command": "npm install left-pad"}, "hard": True},
    ])
    assert rules == [] and refused == ["use WebFetch", "run npm install left-pad"]


def test_garbage_denial_entries_are_ignored():
    assert ca.classify_denials([None, 5, "x"]) == ([], [], [])                 # skipped, no crash
    rules, _s, refused = ca.classify_denials([{"tool_name": "Bash", "tool_input": "nope"}])
    assert rules == [] and refused == []                                       # no command to approve or refuse
    assert ca.classify_denials(None) == ([], [], [])


# ======================================================== is the agent asking something?
@pytest.mark.parametrize("text,expected", [
    ("Which language would you like for the program: **Python** or **JavaScript**?\n\n"
     "I haven't created any files. I'll wait for your answer before doing anything.",
     "Which language would you like for the program: Python or JavaScript?"),
    ("All done. Would you like me to add tests?", "All done. Would you like me to add tests?"),
    ("Built the app.\n\nShould I use SQLite or Postgres?\n\nLet me know.", "Should I use SQLite or Postgres?"),
])
def test_question_text_finds_the_question(text, expected):
    assert ca.question_text(text) == expected


@pytest.mark.parametrize("text", [
    "I built the app. Run it with python app.py.", "", "Done.\n\nFiles: a.py, b.py\n\nHow it works: it reads a file.",
])
def test_question_text_is_none_for_statements(text):
    assert ca.question_text(text) is None


def test_question_far_back_in_a_long_reply_is_not_a_question():
    long_text = "Is this ok?\n\n" + "\n\n".join(f"Paragraph {i}." for i in range(6))
    assert ca.question_text(long_text) is None


def test_permission_needs_come_before_questions_and_failures_never_ask():
    fin = ca.Final(True, "Should I continue?", {}, "s", [bash_denial("git init")])
    needs, _ = ca.detect_needs(fin)
    assert needs.kind == "permission"
    assert ca.detect_needs(ca.Final(False, "Should I continue?", {}, "s", []))[0] is None
    needs, _ = ca.detect_needs(ca.Final(True, "ok", {}, "s", [], waiting=True))
    assert needs.kind == "question"
    assert ca.detect_needs(ca.Final(True, "All good.", {}, "s", []))[0] is None


# ======================================================== OpenCode adapter
def test_opencode_policy_denies_last_and_asks_by_default():
    cfg = ca.opencode_config()
    bash = cfg["permission"]["bash"]
    keys = list(bash)
    assert keys[0] == "*" and bash["*"] == "ask"
    assert cfg["permission"]["edit"] == "allow" and cfg["permission"]["webfetch"] == "deny"
    assert bash["rm *"] == "deny" and bash["Remove-Item*"] == "deny" and bash["python *"] == "allow"
    first_deny = min(keys.index(k) for k, v in bash.items() if v == "deny")
    assert all(bash[k] != "allow" for k in keys[first_deny:])            # nothing allowed after the deny block


def test_opencode_policy_adds_approved_commands_before_the_deny_block_and_never_a_denied_one():
    cfg = ca.opencode_config(["Bash(git init)", "Bash(rm *)"])
    bash = cfg["permission"]["bash"]
    assert bash["git init"] == "allow" and bash["rm *"] == "deny"
    keys = list(bash)
    assert keys.index("git init") < keys.index("rm *")


def test_opencode_argv():
    argv = ca.build_argv("opencode", "C:/oc/opencode.exe", "build a todo app", ca.AUTONOMY_WORKSPACE, 900, 2.0)
    assert argv[:2] == ["C:/oc/opencode.exe", "run"] and "build a todo app" in argv[2]
    assert argv[argv.index("--format") + 1] == "json"
    assert "--auto" not in argv and "-s" not in argv and "-m" not in argv
    resumed = ca.build_argv("opencode", "oc.exe", "t", ca.AUTONOMY_WORKSPACE, 900, 2.0, resume_id="ses_9", reply="Python")
    assert resumed[2] == "Python" and resumed[resumed.index("-s") + 1] == "ses_9"
    assert "--auto" in ca.build_argv("opencode", "oc.exe", "t", ca.AUTONOMY_FULL, 900, 2.0)


def test_opencode_model_is_optional_and_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("FLEXIE_OPENCODE_MODEL", "opencode/big-pickle")
    argv = ca.build_argv("opencode", "oc.exe", "t", ca.AUTONOMY_WORKSPACE, 900, 2.0)
    assert argv[argv.index("-m") + 1] == "opencode/big-pickle"


def test_a_reply_starting_with_a_dash_is_never_a_flag():
    argv = ca.build_argv("claude", "claude", "t", ca.AUTONOMY_WORKSPACE, 900, 2.0, resume_id="s", reply="--dangerously-skip-permissions")
    assert not argv[2].startswith("-")


def test_resumed_claude_argv_carries_the_session_and_only_the_approved_rules():
    argv = ca.build_argv("claude", "claude", "t", ca.AUTONOMY_WORKSPACE, 900, 2.0, resume_id="sess-1",
                         extra_allowed=("Bash(git init)",), reply="go on")
    assert argv[argv.index("--resume") + 1] == "sess-1"
    allowed = argv[argv.index("--allowedTools") + 1]
    assert allowed.endswith("Bash(git init)") and "Bash(rm *)" not in allowed
    assert "Bash(rm *)" in argv[argv.index("--disallowedTools") + 1]


def test_opencode_discovery_skips_the_broken_npm_stub(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    npm = tmp_path / "npm"
    stub = npm / "node_modules" / "opencode-ai" / "node_modules" / "opencode-windows-x64" / "bin"
    stub.mkdir(parents=True)
    (stub / "opencode.exe").write_bytes(b"x" * 479)                     # npm's 479-byte placeholder
    which = lambda name: str(npm / "opencode.cmd") if name == "opencode" else None  # noqa: E731
    assert ca._resolve_opencode(which) is None
    m = ca.CodingAgentManager(root=str(tmp_path / "p"), which=which)
    assert "opencode" not in m.available()
    assert "postinstall" in m.diagnose("opencode")
    (stub / "opencode.exe").write_bytes(b"x" * 200_000)                 # the real binary
    assert ca._resolve_opencode(which) == str(stub / "opencode.exe")
    assert m.available()["opencode"] == str(stub / "opencode.exe") and m.diagnose("opencode") is None


def test_opencode_not_on_path_has_no_diagnosis(tmp_path):
    m = ca.CodingAgentManager(root=str(tmp_path), which=lambda n: None)
    assert m.diagnose("opencode") is None and m.diagnose("nope") is None


# ======================================================== real subprocess: streaming runner
PY = sys.executable


def test_run_streaming_delivers_lines_while_the_process_is_still_running():
    code = "import sys,time\nprint('first',flush=True)\ntime.sleep(1.0)\nprint('second',flush=True)\n"
    seen = []
    t0 = time.monotonic()
    res = ca.run_streaming([PY, "-c", code], cwd=os.getcwd(), timeout=20, env=None, cancel=threading.Event(),
                           on_line=lambda ln: seen.append((ln, time.monotonic() - t0)))
    assert res.returncode == 0 and [s[0] for s in seen] == ["first", "second"]
    # 'first' was handed over before the process finished: it arrives well before 'second' (the child sleeps 1 s
    # between them). Measured relative to each other, so a slow interpreter start on a busy machine does not matter.
    assert seen[1][1] - seen[0][1] >= 0.6


def test_run_streaming_kills_the_process_tree_on_timeout():
    code = "import time\nprint('start',flush=True)\ntime.sleep(30)\n"
    t0 = time.monotonic()
    res = ca.run_streaming([PY, "-c", code], cwd=os.getcwd(), timeout=1.0, env=None, cancel=threading.Event(),
                           on_line=lambda ln: None)
    assert res.timed_out and time.monotonic() - t0 < 10


def test_run_streaming_cancel_stops_it():
    code = "import time\nprint('start',flush=True)\ntime.sleep(30)\n"
    cancel = threading.Event()
    threading.Timer(0.6, cancel.set).start()
    t0 = time.monotonic()
    res = ca.run_streaming([PY, "-c", code], cwd=os.getcwd(), timeout=30, env=None, cancel=cancel, on_line=lambda ln: None)
    assert res.cancelled and time.monotonic() - t0 < 10


def test_run_streaming_reports_silence_once_per_quiet_period():
    code = "import time\nprint('a',flush=True)\ntime.sleep(1.2)\nprint('b',flush=True)\n"
    events = []                       # interpreter start-up on a busy PC can itself be a quiet period: count after 'a'
    ca.run_streaming([PY, "-c", code], cwd=os.getcwd(), timeout=20, env=None, cancel=threading.Event(),
                     on_line=lambda ln: events.append(("line", ln)), stall_s=0.4,
                     on_stall=lambda s: events.append(("stall", s)))
    first = next(i for i, e in enumerate(events) if e[0] == "line")
    stalls = [e[1] for e in events[first:] if e[0] == "stall"]
    assert len(stalls) == 1 and stalls[0] >= 0.4


def test_run_streaming_returns_stderr_and_exit_code():
    res = ca.run_streaming([PY, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"], cwd=os.getcwd(), timeout=20,
                           env=None, cancel=threading.Event(), on_line=lambda ln: None)
    assert res.returncode == 3 and "bad" in res.stderr


# ======================================================== manager: pause, resume, abandon
def scripted_runner(script):
    """A fake agent process: each call plays the next scripted turn (a list of stream lines)."""
    calls = []
    turns = iter(script)

    def runner(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        calls.append(argv)
        lines = next(turns)
        for ln in lines:
            on_line(ln)
        return ca.StreamRun(0, "", "\n".join(lines))

    runner.calls = calls
    return runner


def mgr_for(tmp_path, runner, installed=("claude",)):
    names = {"claude": "claude", "antigravity": "agy", "opencode": "opencode"}
    exes = {names[k] for k in installed}
    return ca.CodingAgentManager(root=str(tmp_path / "projects"), runner=runner,
                                 which=lambda n: f"C:/bin/{n}.exe" if n in exes else None)


def test_a_question_pauses_the_run_and_the_answer_resumes_the_same_session(tmp_path):
    runner = scripted_runner([
        [claude_result("Which language: Python or JavaScript?", session="S1")],
        [claude_result("Created hello.py.", session="S1")],
    ])
    events, done = [], threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build a program", on_done=lambda r: done.set(),
                  on_event=lambda r, kind, **kw: events.append((kind, kw)))
    assert _wait(lambda: run.status == "needs_input")
    assert not done.is_set() and run.active and m.active_run() is run          # still the one active run
    kind, kw = next((k, p) for k, p in events if k == "needs_input")
    assert kw["needs"].kind == "question" and "Python or JavaScript" in kw["needs"].text
    with pytest.raises(ca.ActiveRunError):
        m.start("claude", "another")

    m.resume(run, "Python")
    assert done.wait(5) and run.status == "done" and run.resumes == 1 and run.summary == "Created hello.py."
    second = runner.calls[1]
    assert second[second.index("--resume") + 1] == "S1" and second[2] == "Python"


def test_approving_a_blocked_command_resumes_with_exactly_that_allow_rule(tmp_path):
    runner = scripted_runner([
        [claude_result("Blocked.", session="S2", denials=[bash_denial("git init")])],
        [claude_result("Repository created.", session="S2")],
    ])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "init a repo", on_done=lambda r: done.set())
    assert _wait(lambda: run.status == "needs_input")
    assert run.needs.kind == "permission" and run.needs.rules == ["Bash(git init)"]
    m.resume(run, "approved, continue", approve=run.needs.rules)
    assert done.wait(5) and run.status == "done"
    allowed = runner.calls[1][runner.calls[1].index("--allowedTools") + 1]
    assert allowed.endswith("Bash(git init)")
    assert "Bash(git init)" not in runner.calls[0][runner.calls[0].index("--allowedTools") + 1]


def test_abandoning_a_paused_run_wraps_it_up_with_what_it_produced(tmp_path):
    runner = scripted_runner([[claude_result("I made app.py. Want tests too?", session="S3")]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: done.set())
    assert _wait(lambda: run.status == "needs_input")
    m.abandon(run)
    assert done.wait(5) and run.status == "done" and not run.active and "tests" in run.summary
    m.abandon(run)                                                    # a second abandon is harmless


def test_cancelling_a_paused_run_ends_it_without_a_process(tmp_path):
    runner = scripted_runner([[claude_result("Python or JavaScript?", session="S4")]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: done.set())
    assert _wait(lambda: run.status == "needs_input")
    assert m.cancel() is True
    assert done.wait(5) and run.status == "cancelled" and not run.active


def test_resume_is_refused_when_nothing_is_waiting(tmp_path):
    runner = scripted_runner([[claude_result("All done.", session="S5")]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: done.set())
    assert done.wait(5)
    with pytest.raises(ca.ActiveRunError):
        m.resume(run, "hello")


def test_an_agent_that_keeps_asking_is_stopped_after_the_resume_limit(tmp_path):
    runner = scripted_runner([[claude_result(f"Question {i}?", session="S6")] for i in range(ca.MAX_RESUMES + 2)])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: done.set())
    for _ in range(ca.MAX_RESUMES):
        assert _wait(lambda: run.status == "needs_input")
        m.resume(run, "answer")
    assert done.wait(5) and run.status == "done" and run.resumes == ca.MAX_RESUMES
    assert any("kept asking" in n for n in run.notes)


def test_hard_denied_attempts_are_reported_in_the_notes_not_offered(tmp_path):
    runner = scripted_runner([[claude_result("Could not delete.", session="S7", denials=[bash_denial("rm a.txt")])]])
    events, done = [], threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "x y", on_done=lambda r: done.set(), on_event=lambda r, k, **kw: events.append(k))
    assert done.wait(5) and run.status == "done"
    assert "needs_input" not in events
    assert any("rm a.txt" in n and "approve by voice" in n for n in run.notes)


def test_progress_and_stall_events_are_forwarded_with_live_activity(tmp_path):
    def runner(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        on_line(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": os.path.join(cwd, "app.py")}}]}}))
        open(os.path.join(cwd, "app.py"), "w").write("x")
        on_stall(130.0)
        line = claude_result("ok", session="S8")
        on_line(line)
        return ca.StreamRun(0, "", line)

    events, done = [], threading.Event()
    m = mgr_for(tmp_path, runner)
    m.PROGRESS_EVERY = 0.0
    run = m.start("claude", "x y", on_done=lambda r: done.set(), on_event=lambda r, k, **kw: events.append((k, dict(kw))))
    assert done.wait(5)
    kinds = [k for k, _ in events]
    assert "progress" in kinds and ("stalled", {"seconds": 130.0}) in events
    assert run.tool_calls == 1 and run.session_id == "S8"


def _fake_opencode_binary(tmp_path, monkeypatch):
    exe = tmp_path / "opencode-real.exe"
    exe.write_bytes(b"x" * 200_000)
    monkeypatch.setenv("FLEXIE_OPENCODE_CLI", str(exe))


def test_opencode_run_writes_its_policy_and_updates_it_when_the_user_approves(tmp_path, monkeypatch):
    _fake_opencode_binary(tmp_path, monkeypatch)
    ev = lambda **k: json.dumps(k)  # noqa: E731
    denied = ev(type="tool_use", sessionID="ses_A", part={"tool": "bash", "state": {
        "status": "error", "input": {"command": "git init"}, "error": "The user rejected permission to use this specific tool call."}})
    runner = scripted_runner([
        [ev(type="step_start", sessionID="ses_A", part={}), denied, ev(type="text", sessionID="ses_A", part={"text": "Blocked."}),
         ev(type="step_finish", sessionID="ses_A", part={"reason": "stop"})],
        [ev(type="step_start", sessionID="ses_A", part={}), ev(type="text", sessionID="ses_A", part={"text": "Initialized."}),
         ev(type="step_finish", sessionID="ses_A", part={"reason": "stop"})],
    ])
    done = threading.Event()
    m = mgr_for(tmp_path, runner, installed=("opencode",))
    run = m.start("opencode", "init a repo", on_done=lambda r: done.set())
    assert _wait(lambda: run.status == "needs_input")
    policy = json.load(open(os.path.join(run.cwd, "opencode.json")))
    assert policy["permission"]["bash"]["*"] == "ask" and "git init" not in policy["permission"]["bash"]
    assert run.needs.rules == ["Bash(git init)"]
    m.resume(run, "approved", approve=run.needs.rules)
    assert done.wait(5) and run.status == "done" and run.summary == "Initialized."
    policy = json.load(open(os.path.join(run.cwd, "opencode.json")))
    assert policy["permission"]["bash"]["git init"] == "allow"
    assert runner.calls[1][runner.calls[1].index("-s") + 1] == "ses_A"
    assert run.files == 0                                              # our own opencode.json is not counted


def test_opencode_full_autonomy_writes_no_policy_and_passes_auto(tmp_path, monkeypatch):
    _fake_opencode_binary(tmp_path, monkeypatch)
    runner =scripted_runner([[json.dumps({"type": "step_finish", "sessionID": "s", "part": {"reason": "stop"}})]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner, installed=("opencode",))
    run = m.start("opencode", "build it", on_done=lambda r: done.set(), level=ca.AUTONOMY_FULL)
    assert done.wait(5)
    assert not os.path.exists(os.path.join(run.cwd, "opencode.json")) and "--auto" in runner.calls[0]


# ======================================================== voice flow
class FakeMgr:
    def __init__(self):
        self.runs, self.resumed, self.abandoned, self.cancelled = {}, [], [], []
        self.fail_resume = False

    def get(self, run_id):
        return self.runs.get(run_id)

    def resume(self, run, reply, approve=None):
        if self.fail_resume:
            raise ca.ActiveRunError("not waiting")
        self.resumed.append((reply, list(approve or [])))
        run.status, run.needs = "running", None

    def abandon(self, run):
        self.abandoned.append(run.id)
        run.status = "done"

    def cancel(self, run_id=None):
        self.cancelled.append(run_id)
        return True


@pytest.fixture
def voice(monkeypatch):
    said, ui = [], []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: ui.append(a[1]),
                                 router=None, logger=logging.getLogger("t"))
    fake = FakeMgr()
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    monkeypatch.setattr(h, "AGENT_INPUT_TTL", 600.0)
    return types.SimpleNamespace(orch=orch, said=said, ui=ui, mgr=fake)


def paused(voice, needs, rid="r1", label="Claude Code"):
    run = ca.AgentRun(rid, "claude", label, "build a thing", "C:/p", status="needs_input", needs=needs)
    voice.mgr.runs[rid] = run
    h._on_event(voice.orch, run, "needs_input", needs=needs)
    return run


def test_progress_events_go_to_the_ui_with_live_detail(voice):
    run = ca.AgentRun("r", "claude", "Claude Code", "t", "C:/p", activity="writing app.py", tool_calls=4, files=2)
    h._on_event(voice.orch, run, "progress")
    assert voice.ui[-1]["activity"] == "writing app.py" and voice.ui[-1]["steps"] == 4 and voice.ui[-1]["files"] == 2
    assert voice.said == []                                    # progress is shown, not spoken


def test_a_stall_is_spoken_once_with_a_way_out(voice):
    run = ca.AgentRun("r", "claude", "Claude Code", "t", "C:/p")
    h._on_event(voice.orch, run, "stalled", seconds=190.0)
    assert "3 minutes" in voice.said[-1] and "cancel the coding agent" in voice.said[-1]
    assert voice.ui[-1]["stalled"] is True


def test_a_question_is_read_out_and_the_pending_answer_is_armed(voice):
    paused(voice, ca.Needs("question", "Python or JavaScript?"))
    assert "Claude Code is asking: Python or JavaScript?" in voice.said[-1] and "that's all" in voice.said[-1]
    assert voice.orch._coding_agent_pending["kind"] == "agent_input" and h.has_pending(voice.orch)


def test_a_blocked_action_is_read_out_with_allow_or_skip(voice):
    paused(voice, ca.Needs("permission", "run git init", ["Bash(git init)"], refused=["run rm a.txt"]))
    msg = voice.said[-1]
    assert "wants to run git init" in msg and "allow it" in msg and "skip" in msg
    assert "also tried to run rm a.txt, which I can't approve by voice" in msg


def test_the_answer_to_a_question_is_passed_to_the_agent(voice):
    run = paused(voice, ca.Needs("question", "Python or JavaScript?"))
    assert h.handle_pending_reply(voice.orch, "Python please") == "handled"
    assert voice.mgr.resumed == [("Python please", [])] and "Passing that to Claude Code" in voice.said[-1]
    assert not h.has_pending(voice.orch) and run.status == "running"


@pytest.mark.parametrize("reply", ["that's all", "no thanks", "nothing", "wrap it up", "done"])
def test_wrapping_up_ends_the_conversation_and_opens_what_exists(voice, reply):
    paused(voice, ca.Needs("question", "Add tests?"))
    assert h.handle_pending_reply(voice.orch, reply) == "handled"
    assert voice.mgr.abandoned == ["r1"] and voice.mgr.resumed == []


@pytest.mark.parametrize("reply", ["allow it", "yes", "go ahead", "okay", "sure"])
def test_allowing_resumes_with_exactly_the_blocked_rules(voice, reply):
    paused(voice, ca.Needs("permission", "run git init", ["Bash(git init)"]))
    assert h.handle_pending_reply(voice.orch, reply) == "handled"
    assert voice.mgr.resumed[0][1] == ["Bash(git init)"] and "approved" in voice.mgr.resumed[0][0]
    assert "Allowed" in voice.said[-1]


@pytest.mark.parametrize("reply", ["skip", "no", "don't", "deny"])
def test_skipping_a_blocked_action_wraps_up_without_resuming(voice, reply):
    paused(voice, ca.Needs("permission", "run git init", ["Bash(git init)"]))
    assert h.handle_pending_reply(voice.orch, reply) == "handled"
    assert voice.mgr.abandoned == ["r1"] and voice.mgr.resumed == [] and "won't allow" in voice.said[-1]


def test_cancel_while_paused_cancels_the_run(voice):
    paused(voice, ca.Needs("question", "Which one?"))
    assert h.handle_pending_reply(voice.orch, "cancel") == "handled"
    assert voice.mgr.cancelled == ["r1"] and not h.has_pending(voice.orch)


def test_an_unrelated_confident_command_leaves_the_agent_waiting(voice):
    paused(voice, ca.Needs("question", "Which one?"))
    voice.orch.router = types.SimpleNamespace(route=lambda c: ("weather", 0.95))
    assert h.handle_pending_reply(voice.orch, "what is the weather") is None
    assert h.has_pending(voice.orch) and voice.mgr.resumed == []          # still waiting for the real answer


def test_unclear_reply_to_a_permission_question_asks_again(voice):
    paused(voice, ca.Needs("permission", "run git init", ["Bash(git init)"]))
    assert h.handle_pending_reply(voice.orch, "hmm maybe later") == "handled"
    assert "allow it" in voice.said[-1] and h.has_pending(voice.orch) and voice.mgr.resumed == []


def test_a_failed_resume_is_reported_and_the_run_is_wrapped_up(voice):
    paused(voice, ca.Needs("question", "Which one?"))
    voice.mgr.fail_resume = True
    h.handle_pending_reply(voice.orch, "Python")
    assert "couldn't continue" in voice.said[-1] and voice.mgr.abandoned == ["r1"]


def test_agent_input_waits_longer_than_a_normal_question(voice):
    paused(voice, ca.Needs("question", "Which one?"))
    voice.orch._coding_agent_pending["since"] -= h.PENDING_TTL + 30      # past the 2-minute limit of other questions
    assert h.has_pending(voice.orch)
    voice.orch._coding_agent_pending["since"] -= h.AGENT_INPUT_TTL
    assert h.handle_pending_reply(voice.orch, "Python") is None


def test_unanswered_question_is_wrapped_up_by_the_expiry_timer(voice):
    run = paused(voice, ca.Needs("question", "Which one?"))
    h._expire_agent_input(voice.orch, "r1")
    assert voice.mgr.abandoned == ["r1"] and "wrapping it up" in voice.said[-1] and run.status == "done"
    assert not h.has_pending(voice.orch)


def test_expiry_does_nothing_if_the_user_already_answered(voice):
    paused(voice, ca.Needs("question", "Which one?"))
    h.handle_pending_reply(voice.orch, "Python")
    h._expire_agent_input(voice.orch, "r1")
    assert voice.mgr.abandoned == []


def test_finishing_clears_a_stale_pending_answer(voice):
    run = paused(voice, ca.Needs("question", "Which one?"))
    run.status = "done"
    h._finish(voice.orch, run)
    assert not h.has_pending(voice.orch)


def test_finish_mentions_refused_attempts(voice, monkeypatch):
    monkeypatch.setattr(ca, "open_results", lambda folder: [])
    run = ca.AgentRun("r", "claude", "Claude Code", "t", "C:/p", status="done", summary="Built.", files=2,
                      notes=["it also tried to run rm a.txt, which I can't approve by voice"])
    h._finish(voice.orch, run)
    assert "Note: it also tried to run rm a.txt, which I can't approve by voice." in voice.said[-1]


def test_status_reports_live_activity_and_waiting(voice, monkeypatch):
    run = ca.AgentRun("r", "claude", "Claude Code", "todo app", "C:/p", activity="running pytest", tool_calls=7, files=3)
    fake = types.SimpleNamespace(latest=lambda: run, cancel=lambda: False)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    h.handle_coding_agent(voice.orch, "coding agent status")
    assert "is running pytest, step 7" in voice.said[-1] and "3 files so far" in voice.said[-1]
    run.status, run.needs = "needs_input", ca.Needs("question", "Which database?")
    h.handle_coding_agent(voice.orch, "coding agent status")
    assert "waiting for your answer: Which database?" in voice.said[-1]


# ======================================================== OpenCode in the voice layer
def test_opencode_is_recognised_by_name_and_routed():
    from core.router import IntentRouter
    for q in ("ask opencode to build a todo app", "use open code to make a snake game", "opencode status"):
        assert IntentRouter().route(q)[0] == "coding_agent", q
    assert h.explicit_agent("use open code to make a snake game") == "opencode"
    assert h.extract_task("use open code to make a snake game") == "make a snake game"
    from core.router import IntentRouter as R
    assert R().route("open vscode")[0] == "app_op"


def test_gate_question_says_opencode_is_free(monkeypatch):
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None, router=None)
    fake = types.SimpleNamespace(available=lambda: {"claude": "c", "opencode": "o"},
                                 preferred=lambda a=None: ["claude", "opencode"],
                                 active_run=lambda: None, get=lambda run_id: None)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    assert h.maybe_route_build(orch, "build a todo app") is True
    assert "OpenCode (free models)" in said[-1] and "Say Claude Code or OpenCode" in said[-1]
    assert orch._coding_agent_pending["options"] == ["claude", "opencode"]


def test_a_broken_opencode_install_explains_itself(monkeypatch):
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None, router=None)
    fake = types.SimpleNamespace(available=lambda: {"claude": "c"}, preferred=lambda a=None: ["claude"],
                                 diagnose=lambda key: "OpenCode is installed but its install is incomplete (postinstall)",
                                 active_run=lambda: None)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    h.handle_coding_agent(orch, "ask opencode to build a todo app")
    assert "install is incomplete" in said[-1]


# ======================================================== regressions found by edge-case testing
class GateMgr(FakeMgr):
    """FakeMgr plus what the build gate asks for."""

    def available(self):
        return {"claude": "c"}

    def preferred(self, a=None):
        return ["claude"]

    def active_run(self):
        return next((r for r in self.runs.values() if r.active), None)

    def diagnose(self, key):
        return None

    def start(self, key, task, **kw):
        return ca.AgentRun("n", key, "Claude Code", task, "C:/p")


@pytest.fixture
def gate(monkeypatch):
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None,
                                 router=None, logger=logging.getLogger("t"))
    fake = GateMgr()
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    return types.SimpleNamespace(orch=orch, said=said, mgr=fake)


def test_a_new_build_request_never_overwrites_the_question_an_agent_is_waiting_on(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="needs_input",
                      needs=ca.Needs("question", "Python or JavaScript?"))
    gate.mgr.runs["r1"] = run
    h._ask_agent_input(gate.orch, run, run.needs)
    for request in ("build a todo app with a flask backend", "build an app"):          # triaged, and vague
        assert h.maybe_route_build(gate.orch, request) is True
        assert "still waiting for your answer: Python or JavaScript?" in gate.said[-1]
        assert gate.orch._coding_agent_pending["kind"] == "agent_input"            # the agent's question survived
    assert h.handle_pending_reply(gate.orch, "Python") == "handled"                  # and can still be answered
    assert gate.mgr.resumed == [("Python", [])]


def test_small_code_is_still_built_locally_while_an_agent_waits(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="needs_input", needs=ca.Needs("question", "Which?"))
    gate.mgr.runs["r1"] = run
    h._ask_agent_input(gate.orch, run, run.needs)
    assert h.maybe_route_build(gate.orch, "write a python function to add two numbers") is False


def test_naming_an_agent_while_another_waits_tells_you_instead_of_asking_what_to_build(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="needs_input", needs=ca.Needs("question", "Which?"))
    gate.mgr.runs["r1"] = run
    h._ask_agent_input(gate.orch, run, run.needs)
    assert h.begin(gate.orch, "claude", "an app") is True
    assert "still waiting for your answer" in gate.said[-1]


def test_expiry_wraps_up_a_waiting_run_even_if_the_pending_slot_was_replaced(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="needs_input", needs=ca.Needs("question", "Which?"))
    gate.mgr.runs["r1"] = run
    gate.orch._coding_agent_pending = {"kind": "choice", "task": "x", "options": ["claude"], "since": time.monotonic()}
    h._expire_agent_input(gate.orch, "r1", run.pauses)
    assert gate.mgr.abandoned == ["r1"]
    assert gate.orch._coding_agent_pending["kind"] == "choice"          # an unrelated question is left alone


def test_a_stale_timer_from_an_earlier_pause_does_not_cut_a_newer_pause_short(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="needs_input", needs=ca.Needs("question", "Which?"))
    run.pauses = 2                                      # answered once already, now paused a second time
    gate.mgr.runs["r1"] = run
    h._expire_agent_input(gate.orch, "r1", 1)           # the first pause's timer fires
    assert gate.mgr.abandoned == []
    h._expire_agent_input(gate.orch, "r1", 2)
    assert gate.mgr.abandoned == ["r1"]


def test_expiry_ignores_runs_that_are_no_longer_waiting(gate):
    run = ca.AgentRun("r1", "claude", "Claude Code", "old", "C:/p", status="running")
    gate.mgr.runs["r1"] = run
    h._expire_agent_input(gate.orch, "r1", 0)
    h._expire_agent_input(gate.orch, "missing", 0)
    assert gate.mgr.abandoned == []


def test_cancel_during_an_abandon_cannot_complete_the_run_twice(tmp_path, monkeypatch):
    """Deterministic: stall the abandon right after it has claimed the run, then cancel from another thread.

    Without the state lock both pass their "is it paused?" check and each completes the run (on_done twice).
    """
    runner = scripted_runner([[claude_result("Which one?", session="R")]])
    completions = []
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: completions.append(r.status))
    assert _wait(lambda: run.status == "needs_input")

    original = ca.CodingAgentManager._conclude
    entered = threading.Event()

    def slow_conclude(self, *a, **k):
        entered.set()
        time.sleep(0.3)                                  # the window in which the second caller used to slip in
        return original(self, *a, **k)

    monkeypatch.setattr(ca.CodingAgentManager, "_conclude", slow_conclude)
    first = threading.Thread(target=m.abandon, args=(run,))
    first.start()
    assert entered.wait(5)
    second_result = m.cancel()
    first.join(5)
    time.sleep(0.1)
    assert completions == ["done"], completions         # exactly one completion, by the first caller
    assert second_result is False                        # the late cancel found nothing left to cancel


def test_answer_during_an_abandon_is_refused(tmp_path, monkeypatch):
    runner = scripted_runner([[claude_result("Which one?", session="R3")]])
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: None)
    assert _wait(lambda: run.status == "needs_input")
    original = ca.CodingAgentManager._conclude
    entered = threading.Event()

    def slow_conclude(self, *a, **k):
        entered.set()
        time.sleep(0.3)
        return original(self, *a, **k)

    monkeypatch.setattr(ca.CodingAgentManager, "_conclude", slow_conclude)
    t = threading.Thread(target=m.abandon, args=(run,))
    t.start()
    assert entered.wait(5)
    with pytest.raises(ca.ActiveRunError):
        m.resume(run, "too late")
    t.join(5)


def test_resume_cannot_be_claimed_twice(tmp_path):
    runner = scripted_runner([[claude_result("Which one?", session="R2")], [claude_result("done", session="R2")]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner)
    run = m.start("claude", "build", on_done=lambda r: done.set())
    assert _wait(lambda: run.status == "needs_input")
    m.resume(run, "first")
    with pytest.raises(ca.ActiveRunError):
        m.resume(run, "second")
    assert done.wait(5) and run.resumes == 1
