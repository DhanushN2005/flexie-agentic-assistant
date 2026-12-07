"""The user's coding style from earlier projects reaches every coding path."""
import pytest

from core import coding_agents as ca
from core import coding_profile as cp
from core.agent import loop
from core.preferences import PreferenceStore, extract_rules, is_candidate


@pytest.fixture
def store(tmp_path):
    s = PreferenceStore(str(tmp_path / "p.db"))
    for t in ["I prefer TypeScript over JavaScript", "Coding preference: use tabs and type hints", "Name is Dhanush",
              "Prefers short answers", "Likes jazz music", "Dislikes jQuery", "Lives in Chennai"]:
        s.apply(t)
    cp.set_store(s)
    yield s
    cp.set_store(None)


def test_only_coding_facts_are_selected(store):
    got = cp.preferences("build a todo app")
    assert any("TypeScript" in g for g in got) and any("tabs" in g for g in got) and any("jQuery" in g for g in got)
    joined = " ".join(got)
    assert "Dhanush" not in joined and "Chennai" not in joined and "jazz" not in joined and "short answers" not in joined


def test_block_tells_the_model_the_request_wins_and_no_personal_details(store):
    b = cp.block("build a todo app")
    assert "TypeScript" in b and "request always wins" in b and "never put personal details" in b


def test_no_preferences_means_no_block(tmp_path):
    cp.set_store(PreferenceStore(str(tmp_path / "empty.db")))
    try:
        assert cp.block("build x") == "" and cp.plain_block("build x") == ""
        assert loop._system_prompt("build a website") == loop.SYSTEM_PROMPT
    finally:
        cp.set_store(None)


def test_agent_loop_prompt_gets_preferences_only_for_coding_requests(store):
    assert "TypeScript" in loop._system_prompt("build me a landing page") and loop.CODING_RULES in loop._system_prompt("fix this python bug")
    assert loop._system_prompt("what's the weather in paris") == loop.SYSTEM_PROMPT


def test_agent_loop_sends_the_style_to_the_model(store):
    seen = {}

    class Brain:
        def ask(self, prompt, system_override=None, **kw):
            seen["system"] = system_override
            return '{"final": "ok"}'

    loop._ask_model(None, Brain(), "p", "create a flask api")
    assert "TypeScript" in seen["system"] and "tabs" in seen["system"]


def test_delegated_cli_prompt_carries_the_style_on_one_line(store):
    argv = ca.build_argv("claude", "claude", "build a todo app", "limited", 300, 1.0)
    prompt = argv[argv.index("-p") + 1]
    assert "build a todo app" in prompt and "TypeScript" in prompt and "run it. The user's coding" in prompt


def test_resume_does_not_repeat_the_style(store):
    argv = ca.build_argv("claude", "claude", "build a todo app", "limited", 300, 1.0, resume_id="s1", reply="add dark mode")
    assert "TypeScript" not in argv[argv.index("-p") + 1]


def test_planner_and_generator_prompts(store):
    from core.jobs.planner import _coding_prefs
    assert "TypeScript" in _coding_prefs("build a todo app")


def test_coding_preferences_are_learned_from_natural_phrasing():
    for text, expect in [("for all my projects use tabs and type hints", "use tabs and type hints"),
                         ("my code should use snake_case", "use snake_case")]:
        assert is_candidate(text)
        assert any(expect in r["text"] for r in extract_rules(text))


def test_store_failure_never_breaks_coding():
    class Broken:
        def all(self):
            raise RuntimeError("db locked")
    assert cp.preferences("x", store=Broken()) == [] and cp.block("x", store=Broken()) == ""
