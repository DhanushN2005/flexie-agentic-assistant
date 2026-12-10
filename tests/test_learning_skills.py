
from learning_helpers import make_orch

from core.learning import policy, skills

PLAN = ["open chrome", "open youtube", "play lofi music"]


def test_offer_only_after_a_clean_multi_step_success(tmp_path):
    assert skills.eligible(PLAN, tainted=False, ok=True)
    assert not skills.eligible(PLAN, tainted=True, ok=True)
    assert not skills.eligible(PLAN, tainted=False, ok=False)
    assert not skills.eligible(["open chrome"], tainted=False, ok=True)
    assert not skills.eligible(["open chrome", "my password is hunter22"], tainted=False, ok=True)


def test_full_flow_ask_yes_name_saved(tmp_path):
    o = make_orch(tmp_path)
    lr = o.learning
    lr.offer_skill(PLAN, "set up my evening", True)
    assert "save this as a skill" in o.said[-1]
    assert lr.intercept("yes") is True and "call it" in o.said[-1]
    assert lr.intercept("call it evening setup") is True
    saved = lr.store.skills()
    assert saved[0]["name"] == "evening setup" and saved[0]["steps"] == PLAN


def test_yes_with_name_in_one_breath(tmp_path):
    o = make_orch(tmp_path)
    o.learning.offer_skill(PLAN, "x", True)
    o.learning.intercept("yes, call it focus time")
    assert o.learning.store.skills()[0]["name"] == "focus time"


def test_no_saves_nothing_and_unrelated_command_runs_normally(tmp_path):
    o = make_orch(tmp_path)
    o.learning.offer_skill(PLAN, "x", True)
    assert o.learning.intercept("no thanks") is True
    assert o.learning.store.skills() == []
    o.learning.offer_skill(["open chrome", "open youtube", "open gmail"], "y", True)
    assert o.learning.intercept("what's the weather") is None            # not an answer: carries on as a normal command
    assert o.learning.store.skills() == []


def test_the_offer_is_made_once_per_plan(tmp_path):
    o = make_orch(tmp_path)
    o.learning.offer_skill(PLAN, "x", True)
    o.learning.intercept("no")
    n = len(o.said)
    o.learning.offer_skill(PLAN, "x", True)
    assert len(o.said) == n


def test_approvals_never_enter_a_skill_and_personal_values_are_generalised(tmp_path):
    steps = ["open gmail", "mail bob@example.com hello", "yes", "confirm"]
    out = skills.clean_steps(steps)
    assert "yes" not in out and "confirm" not in out
    assert out == ["open gmail", "mail <email> hello"]


def test_secret_steps_are_not_saved(tmp_path):
    assert skills.clean_steps(["open gmail", "login with password hunter22"]) == ["open gmail"]


def test_replay_goes_through_handle_command_as_a_subcommand(tmp_path):
    o = make_orch(tmp_path)
    calls = []
    o.handle_command = lambda cmd, **kw: calls.append((cmd, kw)) or True
    sid = o.learning.store.add_skill("evening setup", ["set up my evening"], PLAN)
    assert o.learning.intercept("run evening setup") is True
    assert [c for c, _ in calls] == PLAN
    assert all(kw["is_subcommand"] and kw["source"] == "skill" for _, kw in calls)
    assert o.learning.store.skills()[0]["uses"] == 1 and sid


def test_replay_stops_at_a_step_that_needs_confirmation(tmp_path):
    o = make_orch(tmp_path)
    ran = []
    state = {"pending": False}

    def handle(cmd, **kw):
        ran.append(cmd)
        if cmd.startswith("delete"):
            state["pending"] = True                  # the controller is now holding it for confirmation
        return True
    o.handle_command = handle
    o._controller_pending = lambda: state["pending"]
    o.learning.store.add_skill("cleanup", [], ["open downloads", "delete old installers", "open recycle bin"])
    o.learning.intercept("run cleanup")
    assert ran == ["open downloads", "delete old installers"]               # the delete waits for the user; nothing after it ran
    assert "needs your confirmation" in o.said[-1]


def test_replay_stops_on_failure(tmp_path):
    o = make_orch(tmp_path)
    ran = []
    o.handle_command = lambda cmd, **kw: ran.append(cmd) or (cmd != "open youtube")
    o.learning.store.add_skill("evening setup", [], PLAN)
    o.learning.intercept("run evening setup")
    assert ran == ["open chrome", "open youtube"]


def test_a_trigger_phrase_runs_the_skill(tmp_path):
    o = make_orch(tmp_path)
    calls = []
    o.handle_command = lambda cmd, **kw: calls.append(cmd) or True
    o.learning.store.add_skill("evening setup", ["set up my evening"], PLAN)
    assert o.learning.intercept("set up my evening") is True and calls == PLAN


def test_list_skills(tmp_path):
    o = make_orch(tmp_path)
    o.learning.store.add_skill("a skill", [], PLAN)
    assert o.learning.intercept("what skills do you have") is True and "a skill" in o.said[-1]


def test_skill_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "MAX_SKILLS", 3)
    s = make_orch(tmp_path).learning.store
    for i in range(6):
        s.add_skill(f"skill {i}", [], PLAN)
    assert s.counts()["skills"] == 3


def test_name_must_be_sensible(tmp_path):
    assert skills.clean_name("call it evening setup") == "evening setup"
    assert skills.clean_name("yes") is None and skills.clean_name("password hunter22 please") is None and skills.clean_name("x") is None
