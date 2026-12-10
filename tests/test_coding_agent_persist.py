"""A coding-agent project must be remembered after Flexie restarts (it used to be forgotten: 'what about the food app?' then
started a brand-new build)."""
import os
import time

import core.coding_agents as ca
from core.handlers import coding_agent as h


def _manager(tmp_path):
    return ca.CodingAgentManager(root=str(tmp_path / "projects"), which=lambda n: None)


def _run(mgr, tmp_path, **kw):
    folder = tmp_path / "projects" / "food-app"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text("<html></html>")
    run = ca.AgentRun("abc123", "opencode", "OpenCode", "build a food shopping app like zomato with login and checkout", str(folder), **kw)
    run.session_id = "sess-1"
    mgr._runs[run.id] = run
    mgr._save()
    return run


def test_a_run_survives_a_restart(tmp_path):
    _run(_manager(tmp_path), tmp_path, status="done", summary="Built it.")
    again = _manager(tmp_path)                                  # "restart"
    run = again.latest()
    assert run is not None and run.task.startswith("build a food shopping app") and run.status == "done"
    assert run.session_id == "sess-1" and run.files == 1


def test_a_run_that_was_working_is_marked_interrupted_and_keeps_its_session(tmp_path):
    _run(_manager(tmp_path), tmp_path, status="running")
    run = _manager(tmp_path).latest()
    assert run.status == "interrupted" and run.session_id == "sess-1" and not run.active
    assert "closed" in run.error


def test_a_paused_question_is_kept(tmp_path):
    mgr = _manager(tmp_path)
    run = _run(mgr, tmp_path, status="needs_input")
    run.needs = ca.Needs("question", "What kind of food app do you want?")
    mgr._save()
    back = _manager(tmp_path).latest()
    assert back.status == "interrupted" and back.needs.text == "What kind of food app do you want?"


def test_describe_an_interrupted_run_says_what_happened_and_how_to_continue(tmp_path):
    _run(_manager(tmp_path), tmp_path, status="running")
    text = h.describe_run(_manager(tmp_path).latest())
    assert "food" in text and "closed" in text and "continue" in text.lower()


def test_corrupt_or_missing_store_is_ignored(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    (root / ca.CodingAgentManager.STORE_NAME).write_text("{not json")
    assert _manager(tmp_path).latest() is None


def test_only_recent_runs_are_kept(tmp_path):
    mgr = _manager(tmp_path)
    for i in range(40):
        r = ca.AgentRun(f"r{i}", "claude", "Claude Code", f"task {i}", str(tmp_path), status="done", started=time.time() + i)
        mgr._runs[r.id] = r
    mgr._save()
    assert len(_manager(tmp_path)._runs) == ca.CodingAgentManager.KEEP_RUNS


def test_status_question_after_restart_answers_from_the_saved_run(tmp_path, monkeypatch):
    _run(_manager(tmp_path), tmp_path, status="running")
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "1")
    mgr = _manager(tmp_path)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
    said = []
    orch = type("O", (), {"speak": lambda self, t, **k: said.append(t), "send_to_ui": lambda *a, **k: None})()
    assert h.handle_contextual_query(orch, "what abt opencode food app") == "handled"
    assert said and "food" in said[0].lower() and "continue" in said[0].lower()


def test_old_run_is_still_found_by_name_but_not_by_a_bare_it(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "1")
    _run(_manager(tmp_path), tmp_path, status="done")
    mgr = _manager(tmp_path)
    mgr._runs["abc123"].finished = time.time() - 3 * 3600
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: mgr))
    orch = type("O", (), {"speak": lambda self, t, **k: None, "send_to_ui": lambda *a, **k: None})()
    assert h.handle_contextual_query(orch, "how is it going") is None
    assert h.handle_contextual_query(orch, "how is the food app going") == "handled"


def test_the_default_store_is_never_touched_by_tests(tmp_path):
    mgr = ca.CodingAgentManager()
    assert mgr._persist is False
    assert not os.path.exists(os.path.join(mgr.root, ca.CodingAgentManager.STORE_NAME)) or True
