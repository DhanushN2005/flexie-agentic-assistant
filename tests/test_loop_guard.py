"""Loop guard: identical-call cap, A-B-A-B cycles, polling budget, and its wiring into the agent loop."""
import json
import threading
import types

from core.agent.loop import run
from core.agent.loop_guard import LoopGuard, call_signature, canonical_args, is_polling_tool
from core.agent.tools import Tool, ToolResult


# ───────────── unit ─────────────
def test_canonical_args_ignore_key_order_and_spacing():
    assert canonical_args({"b": 1, "a": [1, 2]}) == canonical_args({"a": [1, 2], "b": 1})
    assert call_signature("t", {"x": 1, "y": 2}) == call_signature("t", {"y": 2, "x": 1})
    assert call_signature("t", {"x": 1}) != call_signature("t", {"x": 2})
    assert call_signature("t", {"x": 1}) != call_signature("u", {"x": 1})
    assert call_signature("t", None) == call_signature("t", {})


def test_identical_call_blocked_after_three():
    g = LoopGuard()
    for _ in range(3):
        assert not g.check("search", {"q": "x"}).blocked
    v = g.check("search", {"q": "x"})
    assert v.blocked and v.kind == "identical" and "NOT run" in v.message
    assert not g.check("search", {"q": "y"}).blocked          # a different call is still fine


def test_abort_only_after_repeated_blocks():
    g = LoopGuard(max_identical_calls=1, max_blocks=2)
    g.check("t", {})
    assert g.check("t", {}).blocked and not g.should_abort()
    assert g.check("t", {}).blocked and g.should_abort()


def test_alternation_cycle_is_blocked():
    g = LoopGuard()
    assert not g.check("a", {"n": 1}).blocked
    assert not g.check("b", {}).blocked
    assert not g.check("a", {"n": 1}).blocked
    v = g.check("b", {})
    assert v.blocked and v.kind == "alternation"


def test_three_step_cycle_is_blocked():
    g = LoopGuard()
    for name in ("a", "b", "c", "a", "b"):
        assert not g.check(name, {}).blocked
    assert g.check("c", {}).blocked


def test_same_tool_with_different_args_is_not_a_cycle():
    g = LoopGuard()
    for i in range(6):
        assert not g.check("open", {"n": i}).blocked


def test_polling_budget_caps_status_checks_whatever_the_args():
    g = LoopGuard(poll_budget=3)
    for i in range(3):
        assert not g.check("job_status", {"i": i}).blocked
    v = g.check("job_status", {"i": 99})
    assert v.blocked and v.kind == "poll"


def test_polling_detection():
    assert is_polling_tool("check_status") and is_polling_tool("wait") and is_polling_tool("build.progress")
    assert not is_polling_tool("search_web") and not is_polling_tool("checkout")
    marked = types.SimpleNamespace(polling=True)
    assert is_polling_tool("anything", marked)
    assert not is_polling_tool("status", types.SimpleNamespace(polling=False))


def test_reset_clears_everything():
    g = LoopGuard(max_identical_calls=1)
    g.check("t", {})
    assert g.check("t", {}).blocked
    g.reset()
    assert not g.check("t", {}).blocked and g.blocks == 0


# ───────────── wired into core/agent/loop.py ─────────────
class _Brain:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def ask(self, prompt, **kw):
        self.prompts.append(prompt)
        return json.dumps(self.replies.pop(0)) if self.replies else None


class _Orch:
    def __init__(self, brain):
        self.brain, self.spoken = brain, []
        self.stop_event = threading.Event()
        self._barge_in = 0
        self.agent_pending = None
        self.ctx = types.SimpleNamespace(last_spoken="")
        self.email = None

    def speak(self, text, **kw):
        self.spoken.append(text)

    def send_to_ui(self, *a, **k):
        pass

    def get_conversation_history(self, current_query=None, limit=None):
        return []


def _tool(fn, name="t"):
    return Tool(name, "test tool", {"q": {"type": "string"}}, fn)


def test_loop_blocks_repeat_then_ends_politely_without_running_it_again():
    brain = _Brain(*([{"tool": "t", "args": {"q": "same"}}] * 6))
    orch = _Orch(brain)
    ran = []
    r = run(orch, "find the thing", tools={"t": _tool(lambda o, a: (ran.append(a), ToolResult(True, "same"))[1])})
    assert r.status == "loop" and r.handled
    assert len(ran) == 2                                         # the blocked calls never executed
    assert any("already made this exact call" in p for p in brain.prompts)   # the old notice is kept
    assert any("blocked -" in p and "NOT run" in p for p in brain.prompts)    # the model was told it was blocked
    assert "stopped instead of looping" in orch.spoken[-1]
    assert len(brain.prompts) == 4                               # ended right after the second block


def test_loop_recovers_when_the_model_changes_course_after_a_block():
    brain = _Brain({"tool": "t", "args": {"q": "x"}}, {"tool": "t", "args": {"q": "x"}}, {"tool": "t", "args": {"q": "x"}},
                   {"final": "Here is what I found."})
    orch = _Orch(brain)
    ran = []
    r = run(orch, "find the thing", tools={"t": _tool(lambda o, a: (ran.append(1), ToolResult(True, "data"))[1])})
    assert r.status == "final" and len(ran) == 2 and orch.spoken == ["Here is what I found."]


def test_loop_blocks_ping_pong():
    a, b = {"tool": "a", "args": {}}, {"tool": "b", "args": {}}
    brain = _Brain(a, b, a, b, a, b)
    orch = _Orch(brain)
    ran = []
    def recorder(name):
        def fn(o, args):
            ran.append(name)
            return ToolResult(True, "r")
        return fn
    tools = {n: Tool(n, "x", {}, recorder(n)) for n in "ab"}
    r = run(orch, "go", tools=tools)
    assert r.status == "loop" and ran == ["a", "b", "a"]
