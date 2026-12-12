"""Project requests are decided by the LLM (with safe offline rules) and every project gets a proper name.
Real failures this covers: "...use open code for this project" opened an OLD project; "opencode use that to build
the project" made a folder named after the sentence; "create a news project..." was glued onto another run;
"flexi" alone was guessed as "resume build"."""
import json
import types

import pytest

from core import project_router as pr


class Brain:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def ask(self, prompt, **kw):
        self.prompts.append((prompt, kw))
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


def _orch(reply=None):
    o = types.SimpleNamespace(said=[], brain=Brain(reply) if reply is not None else None)
    o.speak = lambda t, **k: o.said.append(t)
    o.send_to_ui = lambda *a: None
    o.get_conversation_history = lambda **k: [{"role": "user", "content": "I want a news app that answers questions like GPT"}]
    return o


@pytest.fixture
def calls(monkeypatch):
    from core.handlers import coding_agent as cah
    from core.jobs import handler
    rec = []
    monkeypatch.setattr(cah, "begin", lambda orch, key, task, title="": rec.append(("begin", key, task, title)) or True)
    monkeypatch.setattr(cah, "maybe_route_build", lambda orch, task: rec.append(("gate", task)) or True)
    monkeypatch.setattr(cah, "has_pending", lambda orch: False)
    monkeypatch.setattr(cah, "_set_pending", lambda orch, **st: rec.append(("pending", st.get("kind"), st.get("agent"))))
    monkeypatch.setattr(handler, "handle_job_intent", lambda orch, intent, c: rec.append(("job", intent, c)) or True)
    monkeypatch.setattr(pr, "context_text", lambda orch: "Existing projects: 'Interactive Flask Dashboard' (done).")
    return rec


ZOMATO = ("lakshmi i want to build a project just like zomato it can order the food delivery the food etc can you "
          "please send ua and et cetera for that use open code for this project to handle")


def test_build_with_opencode_starts_a_new_named_project_never_opens_an_old_one(calls):
    o = _orch({"action": "new_build", "agent": "opencode", "title": "Zomato-Style Food Delivery App",
               "what": "A Zomato-like food ordering and delivery web app with UI", "project": ""})
    assert pr.route(o, ZOMATO)
    assert calls == [("begin", "opencode", "A Zomato-like food ordering and delivery web app with UI",
                      "Zomato-Style Food Delivery App")]
    prompt, kw = o.brain.prompts[0]
    assert "Interactive Flask Dashboard" in prompt and kw.get("allow_search") is False     # context, no web search


def test_vague_request_is_asked_not_started(calls):
    o = _orch({"action": "new_build", "agent": "opencode", "title": "Use That To Build", "what": "use that", "project": ""})
    assert pr.route(o, "opencode use that to build the project")
    assert calls == [("pending", "clarify", "opencode")] and "What should OpenCode build" in o.said[0]


def test_that_is_resolved_from_the_conversation_by_the_model(calls):
    o = _orch({"action": "new_build", "agent": "any", "title": "News Q&A Chat App",
               "what": "A news app that answers user questions like a GPT chat", "project": ""})
    assert pr.route(o, "create a news project named app its for answering user queries like a gpt model")
    assert calls == [("gate", "A news app that answers user questions like a GPT chat")]


def test_context_gives_the_model_the_conversation_the_agent_run_and_projects(monkeypatch):
    from core import coding_agents as ca
    from core import dashboard_data
    run = types.SimpleNamespace(label="OpenCode", status="running", title="Zomato-Style Food Delivery App", task="x")
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: types.SimpleNamespace(latest=lambda: run)))
    monkeypatch.setattr(dashboard_data, "builds", lambda orch=None: {"items": [{"title": "Notes API", "status": "done"}]})
    text = pr.context_text(_orch())
    assert "news app that answers questions" in text and "Zomato-Style Food Delivery App" in text and "'Notes API' (done)" in text


def test_flexie_builds_it_itself_when_asked(calls):
    o = _orch({"action": "new_build", "agent": "flexie", "title": "Todo App", "what": "a todo app", "project": ""})
    assert pr.route(o, "build a todo app yourself")
    assert calls == [("job", "dev_build", "a todo app")]


def test_open_status_and_not_project(calls, monkeypatch):
    o = _orch({"action": "open_project", "agent": "any", "title": "", "what": "", "project": "Interactive Flask Dashboard"})
    assert pr.route(o, "open the project")
    assert calls[-1] == ("job", "job_open", "open the project")
    from core import coding_agents as ca
    run = types.SimpleNamespace(active=True)
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: types.SimpleNamespace(latest=lambda: run)))
    from core.handlers import coding_agent as cah
    monkeypatch.setattr(cah, "describe_run", lambda r: "OpenCode is on step 3.")
    o = _orch({"action": "project_status", "agent": "opencode", "title": "", "what": "", "project": ""})
    assert pr.route(o, "status of the open code") and o.said == ["OpenCode is on step 3."]
    o = _orch({"action": "not_project", "agent": "any", "title": "", "what": "", "project": ""})
    assert pr.route(o, "build muscle fast tips") is False


def test_without_a_model_a_named_agent_still_builds_and_vague_still_asks(calls):
    o = _orch(None)
    assert pr.route(o, "use open code to make a chat app with rooms")
    assert calls[-1][:2] == ("begin", "opencode") and "chat app with rooms" in calls[-1][2] and "open code" not in calls[-1][2]
    assert pr.route(o, "opencode use that to build the project")
    assert calls[-1] == ("pending", "clarify", "opencode")
    o = _orch("not json at all")                                   # the model answered nonsense: same safe rules
    assert pr.route(o, "build a todo app") is False                # nothing certain: normal routing decides


def test_everyday_commands_never_pay_for_a_model_call():
    for t in ("make a note", "open chrome", "create a reminder for 5 pm", "what is the weather", "open the app store",
              "set a timer for 5 minutes", "play some music", "write an email to ravi"):
        assert not pr.looks_like_project(t), t
    for t in ("build a todo app", ZOMATO, "open the project", "status of the open code", "i want an app like uber",
              "use claude code to fix the login page of the project"):
        assert pr.looks_like_project(t), t


@pytest.mark.parametrize("task,title", [
    ("i want to build a project just like zomato it can order the food delivery the food", "Zomato-Style Food Delivery App"),
    ("a youtube clone", "Youtube-Style App"),
    ("make a todo app with dark mode", "Todo App"),
    ("a snake game with levels", "Snake Game"),
    ("build an online shop website for shoes", "Shop Website"),
    ("something cool", "New App Project"),
])
def test_offline_names_are_product_names(task, title):
    assert pr.fallback_title(task) == title


def test_vague_and_good_title():
    assert pr.is_vague("use that to build the project") and pr.is_vague("build it") and pr.is_vague("")
    assert not pr.is_vague("a todo app") and not pr.is_vague("a chat app")
    assert pr.good_title("Use That To Build The") == "" and pr.good_title("I Want") == ""
    assert pr.good_title("zomato-style food delivery app") == "Zomato-style Food Delivery App"


def test_coding_agent_run_gets_a_proper_folder_name_when_the_brief_fails(monkeypatch, tmp_path):
    from core import agent_brief
    from core import coding_agents as ca
    from core.handlers import coding_agent as cah
    started = {}

    class Mgr:
        def available(self):
            return {"opencode": "opencode"}

        def active_run(self):
            return None

        def start(self, key, brief, on_done=None, on_event=None, title=""):
            started.update(key=key, brief=brief, title=title)
            return types.SimpleNamespace(id="r1", title=title, cwd=str(tmp_path / ca._slug(title)), label="OpenCode")
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: Mgr()))
    monkeypatch.setattr(cah, "_paused_run", lambda orch: None)
    monkeypatch.setattr(agent_brief, "enhance", lambda brain, task: None)               # the model failed
    o = _orch(None)
    o._project_title_hint = ""
    assert cah.begin(o, "opencode", "i want a food delivery app just like zomato")
    assert started["title"] == "Zomato-Style Food Delivery App"
    assert ca._slug(started["title"]) == "zomato-style-food-delivery-app"
    assert cah.begin(o, "opencode", "use that to build the project")                     # vague: asked, not started
    assert started["title"] == "Zomato-Style Food Delivery App" and "What should OpenCode build" in o.said[-1]
