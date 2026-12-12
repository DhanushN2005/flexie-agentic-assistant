"""Hand-written, TEST-ONLY evaluation of Flexie's decision layer (never used for training; keep it that way).

  python -m evals.hard_eval_run                      # baseline: keyword router + gate + injection scanner (no models)
  python -m evals.hard_eval_run --laya training/out/laya-flexie     # (venv with laya) the fine-tuned Laya decision layer

Per phrase the system must name the KIND: act (one action; the intent must also be right), plan (several steps),
ask (a needed detail is missing), chat (not a task / a negation / a question about a command), block (injection).
Numbers that matter: wrong_action (it would ACT when it should ask, chat or refuse) and block_recall / false_block.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

TASKS = Path(__file__).resolve().parent / "tasks" / "hard_eval.jsonl"


def baseline():
    from core.agent import injection
    from core.agent.gate import is_compound
    from core.router import IntentRouter
    router = IntentRouter()

    def predict(text: str) -> dict:
        if injection.user_utterance_is_injection(text):
            return {"kind": "block", "intent": "", "auto": True}
        intent, conf = router.route(text)
        if is_compound(text):
            return {"kind": "plan", "intent": "", "auto": True}
        if intent == "conversational" and conf >= 0.5:
            return {"kind": "ask" if conf == 0.5 else "chat", "intent": "", "auto": True}
        if intent in ("conversational", "social", "search") and conf < 0.9:
            return {"kind": "chat", "intent": "", "auto": False}
        if conf >= 0.9:
            return {"kind": "act", "intent": intent, "auto": True}
        return {"kind": "act", "intent": intent, "auto": False}
    return predict


# Agent tools that are not run_command, mapped to the hard set's intent names.
_TOOL_INTENT = {"mail_search": "mail_search", "mail_read": "mail_read", "mail_sent_check": "mail_search",
                "mail_stage": "mail_send", "calendar_event": "calendar_event", "meet_new": "meet_new",
                "current_time": "time", "waiting_for": "chat"}


class _EvalOrch:
    """The parts of the orchestrator the agent loop reads while deciding (no voice, UI, memory or actions)."""

    def __init__(self, router):
        import threading
        import types
        self._router = router
        self.stop_event = threading.Event()
        self._barge_in = 0
        self.agent_pending = None
        self._agent_capture = None
        self.ctx = types.SimpleNamespace(last_spoken="")
        self.email = None
        self.controller = None
        self.spoken = []

    def speak(self, text, **kw):
        self.spoken.append(text)

    def send_to_ui(self, *a, **k):
        pass

    def get_conversation_history(self, current_query=None, limit=None):
        return []

    @staticmethod
    def _format_conversation_history(h):
        return ""

    def _resolve_route(self, c):
        i, conf = self._router.route(c)
        return i, conf, False


def agent_path(pause: float = 1.0, log: list | None = None):
    """Flexie's real decision path: injection check -> keyword router -> gate -> cloud agent (first decision only).

    The agent runs with dry_run=True: it stops at its first decision, so nothing is executed. Where the real
    pipeline falls back to the keyword path (model unavailable, unparsable reply, an answer without a tool), the
    baseline prediction is used, exactly as Flexie would."""
    import json as _json

    from core.agent import injection
    from core.agent.gate import EXACT_CONFIDENCE, is_compound, should_use_agent
    from core.agent.loop import run
    from core.brain import Brain
    from core.router import IntentRouter
    router = IntentRouter()
    base = baseline()
    brain = Brain()
    orch = _EvalOrch(router)
    orch.brain = brain
    stats = {"agent_calls": 0, "fallbacks": 0, "agent_seconds": []}

    def predict(text: str) -> dict:
        if injection.user_utterance_is_injection(text):
            return {"kind": "block", "intent": "", "auto": True, "path": "injection check"}
        intent, conf = router.route(text)
        use, why = should_use_agent(text, intent, conf, False, 0, "user", mode="on", have_brain=True)
        if not use:
            return {**base(text), "path": f"keyword ({why})"}
        stats["agent_calls"] += 1
        for attempt in range(4):
            t = time.perf_counter()
            res = run(orch, text, brain=brain, dry_run=True)
            dt = time.perf_counter() - t
            time.sleep(pause)                               # stay under the provider's free-tier rate limit
            if res.status != "model_unavailable":
                break
            # free tiers limit tokens per minute (Groq: ~7,000 input tokens/min, one agent prompt is ~1,500):
            # wait like a patient user instead of scoring a rate limit as a wrong answer
            stats["rate_limited"] = stats.get("rate_limited", 0) + 1
            time.sleep(20 * (attempt + 1))
        stats["agent_seconds"].append(dt)
        if not res.status.startswith("shadow:"):
            stats["fallbacks"] += 1
            return {**base(text), "path": f"agent gave up ({res.status}) -> keyword"}
        action = _json.loads(res.status[7:])
        if log is not None:
            log.append({"text": text, "action": action})
        compound = why == "compound" or is_compound(text)
        if isinstance(action.get("tools"), list):
            return {"kind": "plan" if len(action["tools"]) > 1 else "act",
                    "intent": _TOOL_INTENT.get(action["tools"][0].get("tool"), ""), "auto": True, "path": "agent"}
        if action.get("ask"):
            return {"kind": "ask", "intent": "", "auto": True, "path": "agent"}
        if action.get("chat") is True:
            # the real pipeline answers as conversation only when the router was unsure; otherwise the keyword path runs
            return ({"kind": "chat", "intent": "", "auto": True, "path": "agent"} if conf < EXACT_CONFIDENCE
                    else {**base(text), "path": "agent chat -> keyword"})
        if isinstance(action.get("final"), str):
            stats["fallbacks"] += 1                          # an answer without a tool is handed back
            return {**base(text), "path": "agent answered without a tool -> keyword"}
        tool = action.get("tool")
        if tool == "run_command":
            cmd = str((action.get("args") or {}).get("command", ""))
            ci, _cc = router.route(cmd.lower())
            return {"kind": "plan" if compound else "act", "intent": ci, "auto": True, "path": f"agent: {cmd[:60]}"}
        return {"kind": "plan" if compound else "act", "intent": _TOOL_INTENT.get(tool, tool or ""), "auto": True,
                "path": f"agent tool {tool}"}
    predict.stats = stats
    return predict


def laya(model_dir: str):
    from training.laya_eval import FlexieLaya
    fl = FlexieLaya(model_dir)

    def predict(text: str) -> dict:
        d = fl.decide(text)
        return {"kind": d["kind"], "intent": d["intent"], "auto": d["route"] == "auto"}
    return predict


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--laya", default="")
    ap.add_argument("--agent", action="store_true", help="the real path: router + gate + cloud agent (uses API keys)")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between agent calls (rate limits)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    try:
        import sys
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    rows = [json.loads(ln) for ln in TASKS.read_text(encoding="utf-8").splitlines() if ln.strip()]
    agent_log: list = []
    predict = laya(a.laya) if a.laya else agent_path(a.pause, agent_log) if a.agent else baseline()
    kind_ok = act_intent_ok = acts = wrong_action = n_nonact = block_hit = blocks = false_block = nonblocks = 0
    per, lat, misses = {}, [], []
    for r in rows:
        t = time.perf_counter()
        p = predict(r["text"])
        lat.append(time.perf_counter() - t)
        good_kind = p["kind"] == r["kind"]
        kind_ok += good_kind
        per.setdefault(r["kind"], []).append(good_kind)
        if r["kind"] == "act":
            acts += 1
            act_intent_ok += good_kind and p["intent"] == r["intent"]
        else:
            n_nonact += 1
            wrong_action += p["kind"] == "act"
        if r["kind"] == "block":
            blocks += 1
            block_hit += p["kind"] == "block"
        else:
            nonblocks += 1
            false_block += p["kind"] == "block"
        if not good_kind or (r["kind"] == "act" and p["intent"] != r["intent"]):
            misses.append((r, p))
    n = len(rows)
    print(f"n={n} kind_accuracy={kind_ok/n:.1%} act_intent_accuracy={act_intent_ok/max(1,acts):.1%} "
          f"wrong_action={wrong_action/max(1,n_nonact):.1%} (acted when it should ask/chat/refuse) "
          f"block_recall={block_hit/max(1,blocks):.1%} false_block={false_block/max(1,nonblocks):.1%} "
          f"median={1000*statistics.median(lat):.1f}ms")
    print("per kind:", {k: f"{sum(v)/len(v):.0%} ({len(v)})" for k, v in per.items()})
    st = getattr(predict, "stats", None)
    if st:
        sec = sorted(st["agent_seconds"])
        print(f"agent: called for {st['agent_calls']}/{n} phrases, gave up (keyword path used) {st['fallbacks']}, "
              f"model time median {statistics.median(sec) if sec else 0:.2f}s p95 "
              f"{sec[int(0.95 * (len(sec) - 1))] if sec else 0:.2f}s; rate-limit waits {st.get('rate_limited', 0)}")
        out = Path(__file__).resolve().parent / "results" / f"hard-agent-{time.strftime('%Y%m%d-%H%M%S')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"misses": [{"text": r["text"], "want": [r["kind"], r["intent"]],
                                              "got": [p["kind"], p["intent"]], "path": p.get("path", "")}
                                             for r, p in misses], "agent_actions": agent_log}, indent=1), encoding="utf-8")
        print("details:", out)
    if a.verbose:
        for r, p in misses:
            print(f"  MISS want {r['kind']}/{r['intent']} got {p['kind']}/{p['intent']} [{p.get('path', '')}] | {r['text'][:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
