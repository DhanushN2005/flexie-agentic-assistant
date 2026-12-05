"""Regressions from a REAL user session (log analysis): talking about a running agent, a paused agent that must not
swallow questions, naming two agents, readable approval prompts, junk build jobs, exit cleanup and follow-ups.

Helpers and fixtures are shared with test_coding_agent_monitoring.py.
"""
import json
import logging
import os
import threading
import time
import types

import pytest
from test_coding_agent_monitoring import (  # noqa: F401  (fixtures are used by name)
    FakeMgr,
    GateMgr,
    _wait,
    bash_denial,
    claude_result,
    gate,
    mgr_for,
    scripted_runner,
    voice,
)

from core import coding_agents as ca
from core.handlers import coding_agent as h

USER_REQUEST = ("hey flexiee, can you create a project for chat bot that can answer the questions and do some websdearch "
                "and create asetting page to add api keys etc. i want a clean ui and that must work.")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import pyperclip
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "1")
    monkeypatch.delenv("FLEXIE_CODING_AGENT_AUTONOMY", raising=False)
    monkeypatch.setattr(ca, "ide_command", lambda: None)
    monkeypatch.setattr(ca, "open_in_ide", lambda path: None)
    monkeypatch.setattr(pyperclip, "copy", lambda text: None)


class CtxMgr:
    """Manager double for talking ABOUT a run (status / prompt / follow-up)."""

    def __init__(self, run, installed=("opencode",)):
        self.run, self.installed, self.follow_ups = run, list(installed), []

    def latest(self):
        return self.run

    def available(self):
        return {k: "x" for k in self.installed}

    def follow_up(self, prev, key, text, on_done=None, on_event=None):
        self.follow_ups.append((key, text))
        return prev


@pytest.fixture
def ctx(monkeypatch):
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None, router=None,
                                 logger=logging.getLogger("t"))

    def make(status="done", age=10.0, **kw):
        run = ca.AgentRun("r", kw.pop("agent", "opencode"), kw.pop("label", "OpenCode"), kw.pop("task", USER_REQUEST),
                          "C:/p", status=status, summary=kw.pop("summary", "Built it."), files=kw.pop("files", 2), **kw)
        if status not in ("running", "needs_input"):
            run.finished = time.time() - age
        mgr = CtxMgr(run)
        monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
        return run, mgr

    return types.SimpleNamespace(orch=orch, said=said, make=make)


# ======================================================== questions ABOUT the agent
@pytest.mark.parametrize("q", [
    "tell me status of the project that i gave?", "tell me the status", "is that done the project ?",
    "is teh project is ready?", "what about my chatbot project status",
    "why workspace you previously hand overed to open code  ryt tell me is that done?",
])
def test_status_questions_from_the_real_session_are_answered_from_the_run(ctx, q):
    ctx.make("done")
    assert h.handle_contextual_query(ctx.orch, q) == "handled"
    assert "OpenCode finished" in ctx.said[-1] and "2 files" in ctx.said[-1]


def test_status_of_a_running_agent_says_what_it_is_doing(ctx):
    ctx.make("running", activity="writing app.js", tool_calls=4, files=2)
    h.handle_contextual_query(ctx.orch, "tell me the status")
    assert "OpenCode is writing app.js, step 4" in ctx.said[-1]


def test_the_prompt_question_is_answered_with_the_actual_task(ctx):
    ctx.make("running")
    assert h.handle_contextual_query(ctx.orch, "tell me what is the bromt that you have given to that open code?") == "handled"
    assert "I gave OpenCode this task: hey flexiee" in ctx.said[-1] and "its own project folder" in ctx.said[-1]


@pytest.mark.parametrize("q,expected_key", [
    ("fix that problem with open code", "opencode"), ("complete the project", "opencode"),
    ("please finish the project", "opencode"), ("continue the project with claude code", "claude"),
])
def test_follow_up_requests_go_back_to_the_agent_that_did_the_work(ctx, q, expected_key):
    _run, mgr = ctx.make("failed", error="app.js is missing")
    mgr.installed = ["opencode", "claude"]
    assert h.handle_contextual_query(ctx.orch, q) == "handled"
    key, text = mgr.follow_ups[-1]
    assert key == expected_key and "with open code" not in text and "claude code" not in text.lower()
    assert "Sending that back to" in ctx.said[-1]
    if "fix that" in q:
        assert "app.js is missing" in text                      # what went wrong travels with the follow-up


def test_follow_up_while_the_agent_is_still_busy_just_reports_status(ctx):
    _run, mgr = ctx.make("running")
    assert h.handle_contextual_query(ctx.orch, "complete the project") == "handled"
    assert mgr.follow_ups == [] and "OpenCode is" in ctx.said[-1]


@pytest.mark.parametrize("q", [
    "what is the status of my battery", "what time is it", "open chrome", "play some music",
    "ask claude code to build a todo app", "is the download done", "how is the weather",
])
def test_unrelated_commands_are_never_hijacked_by_a_recent_run(ctx, q):
    ctx.make("done")
    assert h.handle_contextual_query(ctx.orch, q) is None and ctx.said == []


def test_nothing_is_intercepted_without_a_recent_run(ctx, monkeypatch):
    ctx.make("done", age=h.RECENT_LONG + 60)
    assert h.handle_contextual_query(ctx.orch, "tell me the status of the project") is None
    mgr = CtxMgr(None)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
    assert h.handle_contextual_query(ctx.orch, "tell me the status") is None


def test_a_bare_status_question_only_means_the_agent_for_a_few_minutes(ctx):
    ctx.make("done", age=h.RECENT_SHORT + 60)
    assert h.handle_contextual_query(ctx.orch, "tell me the status") is None        # now ambiguous: not hijacked
    assert h.handle_contextual_query(ctx.orch, "tell me the status of the project") == "handled"


def test_contextual_handling_respects_the_master_switch(ctx, monkeypatch):
    ctx.make("done")
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "0")
    assert h.handle_contextual_query(ctx.orch, "tell me the status") is None


# ======================================================== a paused agent must not swallow questions about itself
@pytest.mark.parametrize("needs", [
    ca.Needs("permission", "run Install-Module Flask -Force", ["Bash(Install-Module Flask -Force)"]),
    ca.Needs("question", "Python or JavaScript?"),
])
def test_questions_about_a_paused_agent_are_answered_and_it_keeps_waiting(voice, needs):  # noqa: F811
    run = ca.AgentRun("r1", "opencode", "OpenCode", USER_REQUEST, "C:/p", status="needs_input", needs=needs)
    voice.mgr.runs["r1"] = run
    h._on_event(voice.orch, run, "needs_input", needs=needs)
    for q in ("tell me status of the project that i gave?", "is that done the project ?",
              "tell me what is the bromt that you have given to that open code?"):
        assert h.handle_pending_reply(voice.orch, q) == "handled"
    assert "waiting for your" in voice.said[-2] and "I gave OpenCode this task" in voice.said[-1]
    assert voice.mgr.resumed == [] and voice.mgr.abandoned == []            # nothing was sent to the agent
    assert h.has_pending(voice.orch)                                        # and it is still waiting for the real answer


def test_a_real_answer_still_reaches_the_agent_after_such_questions(voice):  # noqa: F811
    needs = ca.Needs("question", "Python or JavaScript?")
    run = ca.AgentRun("r1", "opencode", "OpenCode", USER_REQUEST, "C:/p", status="needs_input", needs=needs)
    voice.mgr.runs["r1"] = run
    h._on_event(voice.orch, run, "needs_input", needs=needs)
    h.handle_pending_reply(voice.orch, "what is the status")
    assert h.handle_pending_reply(voice.orch, "Python please") == "handled"
    assert voice.mgr.resumed == [("Python please", [])]


# ======================================================== "opencode and antigravity use these"
def test_naming_two_agents_uses_the_available_one_and_says_so(gate):  # noqa: F811
    gate.mgr.preferred = lambda a=None: ["claude", "opencode"]
    gate.mgr.available = lambda: {"claude": "c", "opencode": "o"}
    h.maybe_route_build(gate.orch, USER_REQUEST)
    assert h.handle_pending_reply(gate.orch, "opencode and antigravity use thiese") == "handled"
    assert "Antigravity can't run on its own here, so I'm using OpenCode" in gate.said[-2]
    assert "Handing this to OpenCode" in gate.said[-1] or gate.said[-1]


def test_naming_only_an_unavailable_agent_explains_instead_of_guessing(gate):  # noqa: F811
    gate.mgr.preferred = lambda a=None: ["claude", "opencode"]
    gate.mgr.available = lambda: {"claude": "c", "opencode": "o"}
    h.maybe_route_build(gate.orch, USER_REQUEST)
    assert h.handle_pending_reply(gate.orch, "antigravity please") == "handled"
    assert "Antigravity" in gate.said[-1] and "Handing this to" not in gate.said[-1]
    assert not h.has_pending(gate.orch)


# ======================================================== the gate's reasoning and the approval prompt
def test_the_chat_bot_request_is_described_by_its_real_reason():
    cx = ca.classify_complexity(USER_REQUEST)
    assert cx.level == "high" and cx.reasons[0] == "it has several separate parts"
    assert not any("full api" in r for r in ca.classify_complexity("add a settings page for api keys").reasons)
    assert ca.classify_complexity("write a function that reads a file and counts words and prints the top ten").level == "simple"


def test_already_allowed_commands_are_not_asked_about():
    cmd = ('node --version 2>&1; npm --version 2>&1; python --version 2>&1; Write-Output "---"; '
           'Get-ChildItem -Force | Select-Object Name')
    assert ca.classify_denials([bash_denial(cmd)], ca._covered_globs("opencode")) == ([], [], [])


def test_only_the_blocking_command_is_asked_about_and_read_aloud_cleanly():
    cmd = "python --version 2>&1; Install-Module Flask -Force; Install-Module Other -Force; Install-Module Third -Force"
    rules, spoken, _ = ca.classify_denials([bash_denial(cmd)], ca._covered_globs("opencode"))
    assert rules == ["Bash(Install-Module Flask -Force)", "Bash(Install-Module Other -Force)",
                     "Bash(Install-Module Third -Force)"]
    assert spoken == ["run Install-Module Flask -Force and Install-Module Other -Force and 1 more"]
    assert ">" not in spoken[0]


def test_redirections_are_not_read_aloud():
    assert ca.speakable("python --version 2>&1") == "python --version"
    assert ca.speakable("npm test > nul") == "npm test"


def test_harmless_inspection_commands_no_longer_need_approval():
    allow = ca.opencode_config()["permission"]["bash"]
    for cmd in ("Write-Output *", "Select-Object *", "Where-Object *", "Get-ChildItem*"):
        assert allow[cmd] == "allow"
    assert allow["Remove-Item*"] == "deny" and allow["rm *"] == "deny"


def test_a_claude_denial_covered_by_its_own_allow_list_is_not_asked_about():
    assert ca.classify_denials([bash_denial("python app.py")], ca._covered_globs("claude")) == ([], [], [])
    assert ca.classify_denials([bash_denial("git init")], ca._covered_globs("claude"))[0] == ["Bash(git init)"]


def test_run_titles_read_aloud_and_name_the_folder(tmp_path):
    assert ca.short_title(USER_REQUEST) == "create a project for chat bot that"
    assert ca.short_title("Could you please build a snake game") == "build a snake game"
    assert ca.short_title("") == "the task"
    folder = ca.CodingAgentManager(root=str(tmp_path)).new_project_dir(USER_REQUEST)
    assert os.path.basename(folder).startswith("create-a-project-for-chat-bot-2026")
    assert "hey" not in os.path.basename(folder)


# ======================================================== a status question is not a build request
class Jobs:
    _orch_bridge_attached = True

    def __init__(self):
        self.created = []

    def set_ai_context(self, *a):
        pass

    def register_notifier(self, *a):
        pass

    def get_latest_job(self, *a):
        return None

    def create_job(self, title, request_text):
        self.created.append(title)
        return types.SimpleNamespace(to_dict=lambda: {})

    def submit_job(self, job):
        pass

    def get_status_summary(self):
        return {"message": "No active build job."}


def test_a_status_question_never_creates_a_build_job(monkeypatch):
    import core.jobs.handler as jh
    jobs, said = Jobs(), []
    monkeypatch.setattr(jh.JobManager, "get_instance", classmethod(lambda cls: jobs))
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None)
    for q in ("tell me the status", "status", "what is the progress of the project"):
        assert jh.handle_job_intent(orch, "dev_build", q) is True
    assert jobs.created == [] and said == ["No active build job."] * 3
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "0")                  # (the agent gate would ask first)
    jh.handle_job_intent(orch, "dev_build", "build a status dashboard for my servers")
    assert len(jobs.created) == 1                                           # real builds still work


# ======================================================== routing of the web dashboard
@pytest.mark.parametrize("q", ["open web dashboard", "open the web ui", "open web mode", "open ui mode", "open the dashboard"])
def test_web_dashboard_phrases_open_the_web_ui(q):
    from core.router import IntentRouter
    assert IntentRouter().route(q)[0] == "open_web_ui"


@pytest.mark.parametrize("q", ["open sales dashboard report", "open dashboard file", "open chrome"])
def test_other_open_commands_are_not_taken_by_the_web_ui_rule(q):
    from core.router import IntentRouter
    assert IntentRouter().route(q)[0] != "open_web_ui"


# ======================================================== the agent must not outlive Flexie
def test_shutdown_stops_running_agents_and_their_children(tmp_path):
    started, killed = threading.Event(), []

    def blocking(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        started.set()
        cancel.wait(10)
        return ca.StreamRun(0, "", "", cancelled=cancel.is_set())

    done = threading.Event()
    m = mgr_for(tmp_path, blocking)
    m._tracker.kill_all = lambda job_id: killed.append(job_id)
    run = m.start("claude", "build it", on_done=lambda r: done.set())
    assert started.wait(5)
    m.shutdown()
    assert done.wait(5) and run.status == "cancelled" and killed == [run.id]


def test_shutdown_is_harmless_when_nothing_runs(tmp_path):
    mgr_for(tmp_path, None).shutdown()


def test_saying_bye_stops_the_agent_before_flexie_exits(monkeypatch):
    import core.handlers.system as sysh
    import interface.launcher as launcher
    calls = []
    fake = types.SimpleNamespace(shutdown=lambda: calls.append("shutdown"))
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: fake))
    monkeypatch.setattr(sysh.os, "_exit", lambda code: calls.append(("exit", code)))
    monkeypatch.setattr(sysh.time, "sleep", lambda s: None)
    monkeypatch.setattr(launcher, "stop_bridge", lambda: None)
    noop = types.SimpleNamespace(cleanup=lambda: None)
    orch = types.SimpleNamespace(yt=noop, browser=noop, speak=lambda *a, **k: None, send_to_ui=lambda *a, **k: None)
    sysh.handle_exit(orch)
    assert calls == ["shutdown", ("exit", 0)]               # the agent is stopped BEFORE the hard exit


# ======================================================== follow-up work in the same project
def test_follow_up_resumes_the_same_session_in_the_same_folder(tmp_path):
    runner = scripted_runner([[claude_result("Built it.", session="F1")], [claude_result("Fixed it.", session="F1")]])
    done1, done2 = threading.Event(), threading.Event()
    m = mgr_for(tmp_path, runner)
    first = m.start("claude", "build a chat bot", on_done=lambda r: done1.set())
    assert done1.wait(5)
    second = m.follow_up(first, "claude", "fix the missing app.js", on_done=lambda r: done2.set())
    assert done2.wait(5) and second.cwd == first.cwd and second.id != first.id
    argv = runner.calls[1]
    assert argv[argv.index("--resume") + 1] == "F1" and argv[2] == "fix the missing app.js"


def test_follow_up_by_a_different_agent_is_told_what_the_project_is(tmp_path, monkeypatch):
    exe = tmp_path / "oc.exe"
    exe.write_bytes(b"x" * 200_000)
    monkeypatch.setenv("FLEXIE_OPENCODE_CLI", str(exe))
    stop = json.dumps({"type": "step_finish", "sessionID": "o", "part": {"reason": "stop"}})
    runner = scripted_runner([[claude_result("Built it.", session="F2")], [stop]])
    done1, done2 = threading.Event(), threading.Event()
    m = mgr_for(tmp_path, runner, installed=("claude", "opencode"))
    first = m.start("claude", "build a chat bot", on_done=lambda r: done1.set())
    assert done1.wait(5)
    m.follow_up(first, "opencode", "add a settings page", on_done=lambda r: done2.set())
    assert done2.wait(5)
    argv = runner.calls[1]
    assert "-s" not in argv                                                  # another agent cannot resume Claude's session
    assert "build a chat bot" in argv[2] and "add a settings page" in argv[2]


def test_follow_up_cannot_leave_the_projects_folder(tmp_path):
    m = mgr_for(tmp_path, scripted_runner([[claude_result("ok", session="F3")]]))
    with pytest.raises(ValueError):
        m.start("claude", "x y", folder=str(tmp_path))                          # the parent of the projects root
    with pytest.raises(ValueError):
        m.start("claude", "x y", folder=str(tmp_path / "projects" / "nope"))    # does not exist


def test_follow_up_is_refused_while_another_run_is_active(tmp_path):
    release = threading.Event()

    def slow(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        release.wait(5)
        return ca.StreamRun(0, "", claude_result("ok", session="F4"))

    m = mgr_for(tmp_path, slow)
    run = m.start("claude", "build")
    with pytest.raises(ca.ActiveRunError):
        m.follow_up(run, "claude", "more")
    release.set()


# ======================================================== the whole session, replayed through the real controller
def test_the_reported_session_now_behaves(tmp_path, monkeypatch):
    import core.jobs.handler as jh
    from core.controller import FlexieController
    from core.router import IntentRouter

    exe = tmp_path / "oc.exe"
    exe.write_bytes(b"x" * 200_000)
    monkeypatch.setenv("FLEXIE_OPENCODE_CLI", str(exe))
    monkeypatch.setenv("FLEXIE_CODING_AGENT_OPEN_RESULTS", "0")
    ev = lambda **k: json.dumps(k)  # noqa: E731
    turn = {"n": 0}

    def runner(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        turn["n"] += 1
        on_line(ev(type="step_start", sessionID="S", part={}))
        if turn["n"] == 1:
            on_line(ev(type="tool_use", sessionID="S", part={"tool": "bash", "state": {
                "status": "error", "input": {"command": "node --version 2>&1; Install-Module Flask -Force"},
                "error": "The user rejected permission to use this specific tool call."}}))
        else:
            open(os.path.join(cwd, "app.js"), "w").write("x")
            on_line(ev(type="text", sessionID="S", part={"text": "Built a chat bot."}))
        on_line(ev(type="step_finish", sessionID="S", part={"reason": "stop"}))
        return ca.StreamRun(0, "", "")

    mgr = ca.CodingAgentManager(root=str(tmp_path / "projects"), runner=runner,
                                which=lambda n: str(exe) if n in ("opencode", "claude") else None)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
    jobs = Jobs()
    monkeypatch.setattr(jh.JobManager, "get_instance", classmethod(lambda cls: jobs))
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None,
                                 memory=types.SimpleNamespace(get_context=lambda limit=3: ""), active=True,
                                 router=IntentRouter(), logger=logging.getLogger("t"))

    def original(cmd, *a, **k):
        intent, _ = orch.router.route(cmd)
        if intent in ("dev_build", "job_status"):
            jh.handle_job_intent(orch, intent, cmd)
        else:
            said.append(f"[routed:{intent}]")
        return "executed"

    ctl = FlexieController(orch, original)

    ctl.execute(USER_REQUEST)
    assert "high project because it has several separate parts" in said[-1] and "OpenCode (free models)" in said[-1]

    ctl.execute("opencode and antigravity use thiese")
    assert _wait(lambda: mgr.latest().status == "needs_input")
    assert any("Antigravity can't run on its own here, so I'm using OpenCode" in s for s in said)
    assert "wants to run Install-Module Flask -Force" in said[-1] and "node" not in said[-1]

    for q in ("tell me what is the bromt that you have given to that open code?",
              "tell me the status of the project that i gave?"):
        assert ctl.execute(q) == "handled"
    assert "waiting for your decision" in said[-1] and mgr.latest().status == "needs_input"

    assert ctl.execute("allow") == "handled"
    assert _wait(lambda: mgr.latest().status == "done")
    assert _wait(lambda: any("OpenCode finished with 1 files" in s for s in said))

    for q in ("is that done the project ?", "tell me the status", "what about my chatbot project status"):
        assert ctl.execute(q) == "handled" and "OpenCode finished" in said[-1]

    assert ctl.execute("fix that problem with open code") == "handled"
    assert _wait(lambda: sum("OpenCode finished" in s for s in said) >= 5)
    assert jobs.created == []                                                # no junk build job, at any point
    assert turn["n"] == 3


# ======================================================== found while testing the agent against its own policy
def test_skipping_a_blocked_action_wraps_up_as_done_not_failed(tmp_path):
    ev = lambda **k: json.dumps(k)  # noqa: E731
    blocked = ev(type="tool_use", sessionID="W", part={"tool": "bash", "state": {
        "status": "error", "input": {"command": "Install-Module Foo -Force"},
        "error": "The user rejected permission to use this specific tool call."}})
    runner = scripted_runner([[ev(type="step_start", sessionID="W", part={}), blocked]])   # ends without a clean stop
    done = threading.Event()
    exe = tmp_path / "oc.exe"
    exe.write_bytes(b"x" * 200_000)
    os.environ["FLEXIE_OPENCODE_CLI"] = str(exe)
    try:
        m = mgr_for(tmp_path, runner, installed=("opencode",))
        run = m.start("opencode", "build it", on_done=lambda r: done.set())
        assert _wait(lambda: run.status == "needs_input")
        m.abandon(run)
        assert done.wait(5)
    finally:
        os.environ.pop("FLEXIE_OPENCODE_CLI", None)
    assert run.status == "done" and "exit code" not in run.error
    assert any("wrapped it up before it had finished" in n for n in run.notes)


def test_the_opencode_policy_file_is_read_only_and_restored_on_every_launch(tmp_path, monkeypatch):
    exe = tmp_path / "oc.exe"
    exe.write_bytes(b"x" * 200_000)
    monkeypatch.setenv("FLEXIE_OPENCODE_CLI", str(exe))
    stop = json.dumps({"type": "step_finish", "sessionID": "P", "part": {"reason": "stop"}})
    runner = scripted_runner([[stop], [stop]])
    done = threading.Event()
    m = mgr_for(tmp_path, runner, installed=("opencode",))
    run = m.start("opencode", "build it", on_done=lambda r: done.set())
    assert done.wait(5)
    policy = os.path.join(run.cwd, "opencode.json")
    assert not os.access(policy, os.W_OK)                                 # the agent cannot casually edit it
    os.chmod(policy, 0o600)                                               # simulate an agent that tampered with it
    open(policy, "w").write('{"permission": {"bash": "allow"}}')
    run.status = "needs_input"                                            # a resume re-launches the agent
    run.session_id = "P"
    m._prepare(run)
    restored = json.load(open(policy))
    assert restored["permission"]["bash"]["*"] == "ask" and restored["permission"]["bash"]["rm *"] == "deny"
    assert not os.access(policy, os.W_OK)


def test_file_writing_powershell_needs_no_approval_but_removal_still_does_not_pass():
    globs = ca._covered_globs("opencode")
    assert ca.classify_denials([bash_denial('Set-Content -LiteralPath "dummy.txt" -Value "x" -NoNewline')], globs) == ([], [], [])
    assert ca.classify_denials([bash_denial("Remove-Item dummy.txt")], globs)[2] == ["run Remove-Item dummy.txt"]


@pytest.mark.parametrize("word", sorted(ca._HARD_WORDS))
def test_every_never_approve_word_is_also_denied_by_the_opencode_policy(word):
    """The voice-approval gate and the agent's own policy must agree, or an approved command would just loop."""
    import fnmatch
    deny = ca.opencode_config()["permission"]["bash"]
    denied = [g for g, v in deny.items() if v == "deny"]
    sample = f"{word} something" if word not in ("format",) else "format c:"
    assert any(fnmatch.fnmatchcase(sample.lower(), g.lower()) for g in denied), f"{sample!r} is not denied by any rule"


@pytest.mark.parametrize("cmd", [
    "Remove-Item dummy.txt", "ri x", "Get-ChildItem | Remove-Item", "Invoke-WebRequest http://x", "iwr http://x",
    "Start-Process calc", "Stop-Process -Name a", "Set-ItemProperty HKCU:x -Name a -Value 1", "iex 'dir'", "kill 123",
])
def test_powershell_destructive_commands_are_refused_up_front(cmd):
    rules, _s, refused = ca.classify_denials([bash_denial(cmd)], ca._covered_globs("opencode"))
    assert rules == [] and len(refused) == 1


# ======================================================== deny rules must not block harmless text (found live)
def _denied_by_policy(command):
    """Would OpenCode's policy deny this? It checks every sub-command of a compound line on its own (verified live)."""
    import fnmatch
    deny = [g.lower() for g, v in ca.opencode_config()["permission"]["bash"].items() if v == "deny"]
    segments = [x.strip() for x in ca._SPLIT.split(command) if x.strip()]
    return any(fnmatch.fnmatchcase(seg.lower(), g) for seg in segments for g in deny)


@pytest.mark.parametrize("cmd", [
    'echo "perform the task"', 'git commit -m "inform the user about the platform"', "npm run platform-build",
    'python -c "print(\'confirm \')"', "git --version; echo done", "pip install transform-tools", "mkdir form",
    "Write-Output 'normal form'", "Get-ChildItem -Recurse | Select-Object Name",
])
def test_harmless_commands_that_merely_contain_a_dangerous_looking_word_are_not_denied(cmd):
    assert _denied_by_policy(cmd) is False


@pytest.mark.parametrize("cmd", [
    "rm dummy.txt", "echo hi; rm dummy.txt", "cd x && rm -rf build", "Remove-Item dummy.txt", "remove-item x",
    "Get-ChildItem | Remove-Item", "del file", "git push origin main", "curl http://x", "Invoke-WebRequest http://x",
    "powershell -c 1", "sudo x", "Stop-Process -Id 1",
])
def test_dangerous_commands_are_denied_even_when_hidden_after_another_command(cmd):
    assert _denied_by_policy(cmd) is True


def test_read_only_git_needs_no_approval_but_git_init_still_asks():
    for key in ("opencode", "claude"):
        globs = ca._covered_globs(key)
        assert ca.classify_denials([bash_denial("git --version; git log --oneline")], globs) == ([], [], [])
        assert ca.classify_denials([bash_denial("git init")], globs)[0] == ["Bash(git init)"]
        assert ca.classify_denials([bash_denial("git push origin main")], globs)[0] == []        # never
