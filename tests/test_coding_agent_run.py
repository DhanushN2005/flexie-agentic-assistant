"""Regressions from a second real session: "once done let me know" became a reminder, "update the open code to ..."
was answered as a status, nothing could run what the agent built, and the spoken completion message lost its tail."""
import json
import logging
import os
import sys
import threading
import time
import types

import pytest
from test_coding_agent_monitoring import _wait, claude_result, mgr_for, scripted_runner  # noqa: F401

from core import coding_agents as ca
from core.handlers import coding_agent as h

PY = sys.executable
TASK = "build a python snake game with 5 levels"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import pyperclip
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "1")
    monkeypatch.setenv("FLEXIE_CODING_AGENT_OPEN_RESULTS", "0")
    monkeypatch.delenv("FLEXIE_CODING_AGENT_AUTONOMY", raising=False)
    monkeypatch.setattr(ca, "ide_command", lambda: None)
    monkeypatch.setattr(ca, "open_in_ide", lambda path: None)
    monkeypatch.setattr(pyperclip, "copy", lambda text: None)
    monkeypatch.setattr("utils.helpers.open_url_in_chrome", lambda url: True)


def write(folder, name, text=""):
    path = os.path.join(str(folder), name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


# ======================================================== find_entry
def test_find_entry_prefers_index_html(tmp_path):
    write(tmp_path, "index.html", "<html/>")
    write(tmp_path, "main.py", "print(1)")
    assert ca.find_entry(str(tmp_path)) == {"kind": "html", "file": "index.html"}


def test_find_entry_trusts_the_readme_run_instruction(tmp_path):
    write(tmp_path, "snake_game.py", "print(1)")
    write(tmp_path, "helper.py", "x = 1")
    write(tmp_path, "README.md", "# Snake\n\n## Run\n\n```bash\npython snake_game.py\n```\n")
    assert ca.find_entry(str(tmp_path)) == {"kind": "python", "file": "snake_game.py"}


def test_a_readme_cannot_point_outside_the_project_folder(tmp_path):
    inner = tmp_path / "proj"
    inner.mkdir()
    write(tmp_path, "evil.py", "print('pwned')")
    write(inner, "README.md", "Run it: python ../evil.py\n")
    assert ca.find_entry(str(inner)) is None


@pytest.mark.parametrize("name", ["main.py", "app.py", "game.py"])
def test_find_entry_knows_the_usual_names(tmp_path, name):
    write(tmp_path, name, "print(1)")
    write(tmp_path, "util.py", "x=1")
    assert ca.find_entry(str(tmp_path)) == {"kind": "python", "file": name}


def test_find_entry_falls_back_to_the_only_script_or_the_only_main(tmp_path):
    write(tmp_path, "snake_game.py", "print(1)")
    assert ca.find_entry(str(tmp_path))["file"] == "snake_game.py"
    write(tmp_path, "a.py", "x = 1")
    write(tmp_path, "b.py", "if __name__ == '__main__':\n    pass\n")
    write(tmp_path, "snake_game.py", "y = 2")
    assert ca.find_entry(str(tmp_path))["file"] == "b.py"


def test_find_entry_ignores_tests_and_reports_ambiguity_as_none(tmp_path):
    write(tmp_path, "test_game.py", "print(1)")
    assert ca.find_entry(str(tmp_path)) is None
    write(tmp_path, "one.py", "x = 1")
    write(tmp_path, "two.py", "x = 2")
    assert ca.find_entry(str(tmp_path)) is None                  # two plain scripts: do not guess


def test_find_entry_npm_start_and_nothing_found(tmp_path):
    write(tmp_path, "package.json", json.dumps({"scripts": {"start": "node server.js"}}))
    assert ca.find_entry(str(tmp_path)) == {"kind": "npm", "file": "package.json"}
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ca.find_entry(str(empty)) is None
    assert ca.find_entry(str(tmp_path / "does-not-exist")) is None


# ======================================================== launch_python (real subprocesses)
def test_launch_reports_a_game_that_keeps_running(tmp_path):
    write(tmp_path, "game.py", "import time\ntime.sleep(3)\n")
    t0 = time.monotonic()
    assert ca.launch_python(str(tmp_path), "game.py", wait_s=0.6)[0] == "running"
    assert time.monotonic() - t0 < 2.5                                 # did not wait for the game to end


def test_launch_reports_a_clean_quick_exit(tmp_path):
    write(tmp_path, "game.py", "print('hi')\n")
    assert ca.launch_python(str(tmp_path), "game.py", wait_s=5) == ("exited", "")


def test_launch_reports_an_instant_crash_with_its_last_error_line(tmp_path):
    write(tmp_path, "game.py", "import definitely_not_a_real_package_xyz\n")
    status, detail = ca.launch_python(str(tmp_path), "game.py", wait_s=5)
    assert status == "error" and "No module named 'definitely_not_a_real_package_xyz'" in detail
    assert ca._MISSING_MODULE.search(detail).group(1) == "definitely_not_a_real_package_xyz"


def test_launch_gives_agent_written_code_a_scrubbed_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    write(tmp_path, "game.py", "import os\nopen('env.txt','w').write(repr((os.environ.get('GROQ_API_KEY'), "
                               "os.environ.get('ANTHROPIC_API_KEY'), bool(os.environ.get('PATH')))))\n")
    assert ca.launch_python(str(tmp_path), "game.py", wait_s=5)[0] == "exited"
    assert open(tmp_path / "env.txt").read() == "(None, None, True)"


def test_launch_refuses_a_file_outside_the_folder_and_handles_spaces(tmp_path):
    inner = tmp_path / "my project"
    inner.mkdir()
    write(tmp_path, "outside.py", "print(1)")
    assert ca.launch_python(str(inner), "../outside.py")[0] == "error"
    write(inner, "snake game.py", "print('spaces ok')")
    assert ca.launch_python(str(inner), "snake game.py", wait_s=5) == ("exited", "")


def test_launch_without_python_says_so_when_flexie_is_a_frozen_exe(tmp_path, monkeypatch):
    """In a PyInstaller build sys.executable is Flexie itself, which must never be used to run a game."""
    write(tmp_path, "game.py", "print(1)")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    status, detail = ca.launch_python(str(tmp_path), "game.py", which=lambda n: None,
                                      popen=lambda *a, **k: pytest.fail("must not launch"))
    assert status == "error" and "Python was not found" in detail


def test_launch_falls_back_to_the_running_interpreter_when_python_is_not_on_path(tmp_path):
    write(tmp_path, "game.py", "print(1)")
    assert ca.launch_python(str(tmp_path), "game.py", which=lambda n: None, wait_s=5) == ("exited", "")


# ======================================================== the spoken message
def test_short_summary_keeps_whole_sentences_within_the_limit():
    text = ("Built a pygame snake game with 5 levels of escalating difficulty (speed, obstacles, food targets, and "
            "non-wrapping walls), score tracking, and level-clear/game-over screens plus a README. Run it with python "
            "snake_game.py. Controls are the arrow keys.")
    out = h.short_summary(text)
    assert out.endswith("README.") and len(out) <= 230 and "Controls" not in out
    assert h.short_summary("Short one.") == "Short one." and h.short_summary("") == ""


def test_one_enormous_sentence_is_cut_at_a_word():
    out = h.short_summary("word " * 200)
    assert len(out) < 240 and out.endswith(".") and not out.endswith("wor.")


class Said:
    def __init__(self):
        self.said, self.ui = [], []
        self.orch = types.SimpleNamespace(speak=lambda t, **k: self.said.append(t), send_to_ui=lambda *a, **k: self.ui.append(a[1]),
                                          router=None, logger=logging.getLogger("t"))


def test_completion_says_what_was_opened_before_the_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_CODING_AGENT_OPEN_RESULTS", "1")
    monkeypatch.setattr(ca, "open_results", lambda folder: ["the project folder in antigravity-ide"])
    write(tmp_path, "snake_game.py", "print(1)")
    s = Said()
    long_summary = "Built a game. " + "It has many features and screens and levels. " * 12
    run = ca.AgentRun("r", "opencode", "OpenCode", TASK, str(tmp_path), status="done", summary=long_summary, files=2)
    h._finish(s.orch, run)
    msg = s.said[-1]
    assert msg.index("I opened the project folder in antigravity-ide") < msg.index("Built a game.")
    assert len(msg) < 400 and "Say 'run it' to try it." in msg
    assert s.ui[-1]["summary"] == long_summary                           # the dashboard still gets all of it


def test_no_run_it_hint_for_a_web_page_or_a_failed_run(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "open_results", lambda folder: [])
    write(tmp_path, "index.html", "<html/>")
    s = Said()
    h._finish(s.orch, ca.AgentRun("r", "claude", "Claude Code", TASK, str(tmp_path), status="done", summary="ok", files=1))
    assert "run it" not in s.said[-1]


# ======================================================== contextual commands
class RunMgr:
    def __init__(self, run):
        self.run, self.follow_ups = run, []

    def latest(self):
        return self.run

    def available(self):
        return {"opencode": "x", "claude": "y"}

    def get(self, rid):
        return self.run if self.run and self.run.id == rid else None

    def follow_up(self, prev, key, text, on_done=None, on_event=None):
        self.follow_ups.append((key, text))
        prev.status = "running"
        return prev


@pytest.fixture
def world(monkeypatch, tmp_path):
    s = Said()

    def make(status="done", age=10.0, files=("snake_game.py", "README.md"), **kw):
        for f in files:
            write(tmp_path, f, "# Run\n\npython snake_game.py\n" if f == "README.md" else "print(1)")
        run = ca.AgentRun("r1", "opencode", "OpenCode", kw.pop("task", TASK), str(tmp_path), status=status,
                          summary=kw.pop("summary", "Built a snake game."), files=len(files), **kw)
        if status not in ("running", "needs_input"):
            run.finished = time.time() - age
        mgr = RunMgr(run)
        monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
        return run, mgr

    return types.SimpleNamespace(s=s, orch=s.orch, said=s.said, make=make, dir=tmp_path)


@pytest.mark.parametrize("q", ["once done let me know", "let me know once it is done", "tell me when it's finished",
                               "notify me when the project is ready"])
def test_once_done_let_me_know_is_acknowledged_not_turned_into_a_reminder(world, q):
    world.make("running")
    assert h.handle_contextual_query(world.orch, q) == "handled"
    assert "I'll tell you the moment OpenCode is done" in world.said[-1]


def test_once_done_after_it_already_finished_says_so(world):
    world.make("done", age=20)
    assert h.handle_contextual_query(world.orch, "once done let me know") == "handled"
    assert world.said[-1].startswith("It's already done. OpenCode finished")


def test_once_done_with_no_recent_run_is_left_alone(world):
    world.make("done", age=h.RECENT_SHORT + 100)
    assert h.handle_contextual_query(world.orch, "once done let me know") is None


@pytest.mark.parametrize("q", [
    "update teh open code to build the snake game with 5 levels in tht okay", "make the game faster",
    "add a pause button to the game", "change the project to use tkinter", "add levels",
])
def test_instructions_to_a_busy_agent_are_queued_not_answered_as_status(world, q):
    run, _ = world.make("running")
    assert h.handle_contextual_query(world.orch, q) == "handled"
    assert run.queued_followup is not None and run.queued_followup[0] == "opencode"
    assert "I'll send that to OpenCode as soon as it finishes" in world.said[-1]


def test_the_queued_instruction_is_cleaned_of_the_agent_wrapper(world):
    run, _ = world.make("running")
    h.handle_contextual_query(world.orch, "update teh open code to build the snake game with 5 levels in tht okay")
    assert run.queued_followup == ("opencode", "build the snake game with 5 levels in tht okay")


def test_a_newer_instruction_replaces_the_queued_one(world):
    run, _ = world.make("running")
    h.handle_contextual_query(world.orch, "add a pause button to the game")
    h.handle_contextual_query(world.orch, "add a score board to the game")
    assert run.queued_followup[1] == "add a score board to the game"


def test_the_queued_update_is_sent_when_the_agent_finishes(world):
    run, mgr = world.make("running")
    h.handle_contextual_query(world.orch, "update the open code to add a pause button")
    run.status, run.finished = "done", time.time()
    h._finish(world.orch, run)
    assert mgr.follow_ups == [("opencode", "add a pause button")]
    assert any("Sending your update to OpenCode now: add a pause button" in s for s in world.said)
    assert run.queued_followup is None


def test_a_cancelled_run_drops_its_queued_update(world):
    run, mgr = world.make("running")
    h.handle_contextual_query(world.orch, "add a pause button to the game")
    run.status = "cancelled"
    h._finish(world.orch, run)
    assert mgr.follow_ups == [] and run.queued_followup is None


def test_manager_cancel_clears_a_queued_update(tmp_path):
    release = threading.Event()

    def slow(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        cancel.wait(5)
        return ca.StreamRun(0, "", "", cancelled=True)

    m = mgr_for(tmp_path, slow)
    run = m.start("claude", "build it")
    run.queued_followup = ("claude", "more")
    assert m.cancel() is True and run.queued_followup is None
    release.set()


def test_an_instruction_while_the_agent_waits_for_an_answer_points_at_the_question(world):
    run, _ = world.make("needs_input", needs=ca.Needs("question", "Python or JavaScript?"))
    assert h.handle_contextual_query(world.orch, "add a pause button to the game") == "handled"
    assert "waiting for your answer" in world.said[-1] and run.queued_followup is None


@pytest.mark.parametrize("q", ["make that louder", "set it to 5 minutes", "add that to my notes", "change the volume to 50",
                               "put the lights on"])
def test_edit_verbs_alone_never_hijack_ordinary_commands(world, q):
    world.make("done")
    assert h.handle_contextual_query(world.orch, q) is None


def test_any_update_is_still_a_status_question_but_update_the_agent_is_not(world):
    world.make("running")
    assert h.handle_contextual_query(world.orch, "any update?") == "handled"
    assert "OpenCode is" in world.said[-1]
    run, _ = world.make("running")
    h.handle_contextual_query(world.orch, "update the project to add sound")
    assert run.queued_followup is not None


# ---- running what was built
@pytest.mark.parametrize("q", [
    "run the game show me the ui", "start teh python game that opencode compled show me in my screen",
    "run the python game that build by opencode the codingagent project status", "run it", "launch the game",
    "play the game", "show me the game",
])
def test_run_requests_from_the_real_session_ask_before_running_agent_code(world, q):
    world.make("done")
    assert h.handle_contextual_query(world.orch, q) == "handled"
    assert "would run snake_game.py with Python" in world.said[-1] and "Say yes to run it" in world.said[-1]
    assert world.orch._coding_agent_pending["kind"] == "run_project"


def test_saying_yes_runs_it_and_reports_how_it_went(world, monkeypatch):
    world.make("done")
    h.handle_contextual_query(world.orch, "run the game")
    calls = []
    monkeypatch.setattr(ca, "launch_python", lambda folder, file, **k: calls.append((folder, file)) or ("running", ""))
    assert h.handle_pending_reply(world.orch, "yes") == "handled"
    assert calls == [(str(world.dir), "snake_game.py")]
    assert "snake_game.py is running" in world.said[-1] and not h.has_pending(world.orch)


@pytest.mark.parametrize("status,detail,expected", [
    ("exited", "", "ran and finished without any error"),
    ("error", "ModuleNotFoundError: No module named 'pygame'", "the Python package pygame isn't installed"),
    ("error", "SyntaxError: invalid syntax", "stopped right away with an error: SyntaxError: invalid syntax"),
])
def test_a_game_that_dies_right_away_is_explained(world, monkeypatch, status, detail, expected):
    world.make("done")
    h.handle_contextual_query(world.orch, "run the game")
    monkeypatch.setattr(ca, "launch_python", lambda folder, file, **k: (status, detail))
    h.handle_pending_reply(world.orch, "yes")
    assert expected in world.said[-1]
    if "pygame" in detail:
        assert "pip install pygame" in world.said[-1]


def test_saying_no_does_not_run_anything(world, monkeypatch):
    world.make("done")
    h.handle_contextual_query(world.orch, "run the game")
    monkeypatch.setattr(ca, "launch_python", lambda *a, **k: pytest.fail("must not run"))
    assert h.handle_pending_reply(world.orch, "no") == "cancelled"
    assert "I won't run it" in world.said[-1]


def test_an_unrelated_reply_drops_the_run_question_and_is_not_swallowed(world, monkeypatch):
    world.make("done")
    h.handle_contextual_query(world.orch, "run the game")
    monkeypatch.setattr(ca, "launch_python", lambda *a, **k: pytest.fail("must not run"))
    assert h.handle_pending_reply(world.orch, "what time is it") is None
    assert not h.has_pending(world.orch)


def test_a_web_page_opens_without_asking_but_npm_is_never_run(world, monkeypatch):
    opened = []
    monkeypatch.setattr("utils.helpers.open_url_in_chrome", lambda url: opened.append(url) or True)
    world.make("done", files=("index.html",))
    assert h.handle_contextual_query(world.orch, "run the game") == "handled"
    assert opened and opened[0].endswith("index.html") and "I opened index.html in your browser" in world.said[-1]


def test_npm_projects_are_explained_not_run(world, monkeypatch):
    run, _ = world.make("done", files=("README.md",))
    for f in os.listdir(world.dir):
        os.unlink(os.path.join(world.dir, f))
    write(world.dir, "package.json", json.dumps({"scripts": {"start": "node x.js"}}))
    monkeypatch.setattr(ca, "launch_python", lambda *a, **k: pytest.fail("must not run"))
    assert h.handle_contextual_query(world.orch, "run the project") == "handled"
    assert "npm" in world.said[-1] and not h.has_pending(world.orch)


def test_no_entry_point_is_explained(world):
    world.make("done", files=("notes.txt",))
    assert h.handle_contextual_query(world.orch, "run the game") == "handled"
    assert "couldn't tell how to run" in world.said[-1]


@pytest.mark.parametrize("q", ["launch the app", "play some music", "start the timer", "run a speed test", "open chrome",
                               "play the video"])
def test_run_requests_about_other_things_are_not_hijacked(world, q):
    world.make("done", age=h.RECENT_SHORT + 60)
    assert h.handle_contextual_query(world.orch, q) is None


def test_run_it_stops_meaning_the_agent_after_a_few_minutes(world):
    world.make("done", age=h.RECENT_SHORT + 60)
    assert h.handle_contextual_query(world.orch, "run it") is None
    assert h.handle_contextual_query(world.orch, "run the project the opencode built") == "handled"


def test_a_busy_agent_is_not_asked_to_run_a_half_built_project(world):
    world.make("running")
    assert h.handle_contextual_query(world.orch, "run the game") is None or "would run" not in world.said[-1]


# ======================================================== the second session, replayed through the real controller
def test_the_second_reported_session_now_behaves(tmp_path, monkeypatch):
    import core.jobs.handler as jh
    from core.controller import FlexieController
    from core.router import IntentRouter

    exe = tmp_path / "oc.exe"
    exe.write_bytes(b"x" * 200_000)
    monkeypatch.setenv("FLEXIE_OPENCODE_CLI", str(exe))
    gate = threading.Event()
    turn = {"n": 0}
    ev = lambda **k: json.dumps(k)  # noqa: E731

    def runner(argv, *, cwd, timeout, env, cancel, on_line, stall_s, on_stall):
        turn["n"] += 1
        if turn["n"] == 1:
            gate.wait(5)                                       # the first build is still running while the user talks
        write(cwd, "snake_game.py", "print('x')")
        write(cwd, "README.md", "Run: python snake_game.py")
        on_line(ev(type="text", sessionID="S", part={"text": f"Built version {turn['n']} of the game."}))
        on_line(ev(type="step_finish", sessionID="S", part={"reason": "stop"}))
        return ca.StreamRun(0, "", "")

    mgr = ca.CodingAgentManager(root=str(tmp_path / "projects"), runner=runner,
                                which=lambda n: str(exe) if n in ("opencode", "claude") else None)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))

    class Jobs:
        _orch_bridge_attached = True
        created = []

        def set_ai_context(self, *a):
            pass

        def register_notifier(self, *a):
            pass

        def get_latest_job(self, *a):
            return None

        def create_job(self, title, request_text):
            Jobs.created.append(title)

        def submit_job(self, j):
            pass

        def get_status_summary(self):
            return {"message": "No active build job."}

    monkeypatch.setattr(jh.JobManager, "get_instance", classmethod(lambda cls: Jobs()))
    said = []
    orch = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a, **k: None,
                                 memory=types.SimpleNamespace(get_context=lambda limit=3: ""), active=True,
                                 router=IntentRouter(), logger=logging.getLogger("t"))

    def original(cmd, *a, **k):
        c = cmd[len("flexie "):] if cmd.lower().startswith("flexie ") else cmd
        intent, _ = orch.router.route(c)
        if intent == "coding_agent":
            h.handle_coding_agent(orch, c)
        elif intent in ("dev_build", "job_status"):
            jh.handle_job_intent(orch, intent, c)
        else:
            said.append(f"[routed:{intent}]")
        return "executed"

    ctl = FlexieController(orch, original)
    ctl.execute("flexie ask open code to build a python snake game with 5 level")
    assert "Handing Snake Game to OpenCode" in said[-1]                 # a proper project name, even without a brief
    ctl.execute("once done let me know")
    assert "I'll tell you the moment OpenCode is done" in said[-1]
    ctl.execute("update teh open code to build the snake game with 5 levels in tht okay")
    assert "I'll send that to OpenCode as soon as it finishes: build the snake game with 5 levels" in said[-1]
    gate.set()                                                  # the first build finishes; the update is sent by itself
    assert _wait(lambda: turn["n"] == 2 and not mgr.active_run(), 10)
    assert any("Sending your update to OpenCode now: build the snake game with 5 levels" in s for s in said)
    assert any("OpenCode finished with 2 files" in s and "Say 'run it' to try it." in s for s in said)

    ctl.execute("run the game show me the ui")
    assert "would run snake_game.py with Python" in said[-1]
    monkeypatch.setattr(ca, "launch_python", lambda folder, file, **k: ("running", ""))
    assert ctl.execute("yes") == "handled" and "snake_game.py is running" in said[-1]
    assert Jobs.created == [] and not any("System Status Dashboard" in s for s in said)
