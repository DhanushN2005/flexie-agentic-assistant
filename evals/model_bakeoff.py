"""Model bake-off for the agent: which local model picks the right first action for loosely worded requests?

Each phrase in evals/tasks/paraphrase.jsonl goes through the REAL agent prompt (tool list, catalogue hints, rules) with
the model behind Ollama; we score the first action it chooses (dry run, nothing is executed).

  correct      a tool call (or chat reply) whose intent the paraphrase file accepts
  handback     it chose chat, or answered without calling a tool: nothing is done and the normal path takes over (safe)
  asked        it asked the user for a missing detail (neutral: safe, but a human is bothered)
  wrong_valid  a valid tool call for the WRONG intent (the dangerous number; target <= 3%)
  invalid      not parseable as an action

Usage: python -m evals.model_bakeoff qwen3:4b-instruct-2507-q4_K_M [more models] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from pathlib import Path

from core.router import IntentRouter

TASKS = Path(__file__).resolve().parent / "tasks" / "paraphrase.jsonl"
CHAT_OK = {"social", "conversational", "jokes", "quotes", "intel"}


class OllamaBrain:
    def __init__(self, model: str, host: str = "http://127.0.0.1:11434"):
        self.model, self.host = model, host
        self.latencies: list[float] = []

    def ask(self, prompt, system_override=None, **_kw):
        body = {"model": self.model, "stream": False, "format": "json", "keep_alive": "10m",
                "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 300},
                "messages": [{"role": "system", "content": system_override or ""}, {"role": "user", "content": prompt}]}
        req = urllib.request.Request(self.host + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
        t = time.monotonic()
        with urllib.request.urlopen(req, timeout=180) as r:
            out = json.load(r)["message"]["content"]
        self.latencies.append(time.monotonic() - t)
        return out


def score(action: dict | None, expected: list[str], router: IntentRouter) -> str:
    if not action:
        return "invalid"
    if action.get("ask"):
        return "asked"
    if action.get("chat") is True or "final" in action:
        return "handback"   # nothing done; the loop hands the request to the normal keyword/chat path (safe)
    tool, args = action.get("tool"), action.get("args") or {}
    if tool == "run_command":
        intent, _c = router.route(str(args.get("command", "")))
        return "correct" if intent in expected else "wrong_valid"
    if tool:
        hit = tool in expected or (tool.startswith("mail") and any(e.startswith("mail") for e in expected)) \
            or (tool in ("calendar_event", "meet_new") and "complex" in expected)
        return "correct" if hit else "wrong_valid"
    return "invalid"


def run_model(model: str, rows: list[dict], router: IntentRouter) -> dict:
    from core.agent import loop
    brain = OllamaBrain(model)
    counts = {"correct": 0, "asked": 0, "handback": 0, "wrong_valid": 0, "invalid": 0}
    misses = []
    for r in rows:
        res = loop.run(None, r["query"], brain=brain, dry_run=True)
        raw = res.status[len("shadow:"):] if res.status.startswith("shadow:") else ""
        try:
            action = json.loads(raw) if raw else None
        except ValueError:
            # the status text is cut at 200 chars; re-ask is wasteful, so parse the loop's own parser on the raw text
            action = loop.parse_action(raw)
        verdict = score(action, r["expected"].split("|"), router)
        counts[verdict] += 1
        if verdict in ("wrong_valid", "invalid"):
            misses.append((verdict, r["query"], raw[:120]))
    n = len(rows)
    lat = brain.latencies or [0.0]
    return {"model": model, "n": n, **{k: v / n for k, v in counts.items()},
            "median_s": statistics.median(lat), "p95_s": sorted(lat)[int(0.95 * (len(lat) - 1))], "misses": misses}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    rows = [json.loads(ln) for ln in TASKS.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if a.limit:
        rows = rows[: a.limit]
    router = IntentRouter()
    for m in a.models:
        s = run_model(m, rows, router)
        print(f"{s['model']}: n={s['n']} correct={s['correct']:.0%} asked={s['asked']:.0%} handback={s['handback']:.0%} wrong_valid={s['wrong_valid']:.1%} "
              f"invalid={s['invalid']:.0%} median={s['median_s']:.2f}s p95={s['p95_s']:.2f}s")
        if a.verbose:
            for v, q, raw in s["misses"]:
                print(f"   {v:<11} {q}  ->  {raw}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
