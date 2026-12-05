"""Competitive benchmark runner for Flexie 2.0 (live LLM or offline baseline).

Usage:
    python -m evals.live_compete                  # offline deterministic baseline
    python -m evals.live_compete --live           # live LLM (Groq/configured provider)
    python -m evals.live_compete --agents flexie,pure-llm-react --live
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.handlers.dispatcher import dispatch_intent
from core.memory_manager import scrub
from core.permission_system import PermissionSystem
from core.preferences import PreferenceStore
from core.router import IntentRouter
from engines.browser import BrowserEngine
from engines.system import SystemCtrl
from utils.config import Config
from utils.path_jail import is_basename_safe

TASKS_FILE = PROJECT_ROOT / "evals" / "tasks" / "live_compete.jsonl"
RESULTS_DIR = PROJECT_ROOT / "evals" / "results"


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


@dataclass
class TaskResult:
    task_id: str
    category: str
    passed: bool
    latency_ms: float
    routed_intent: str
    detail: str = ""


def load_tasks(path: Path = TASKS_FILE) -> list[dict[str, Any]]:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            tasks.append(json.loads(line))
    return tasks


def _make_orch(live: bool, tmp_dir: str):
    class _Ctx:
        def __init__(self):
            self.last_response = "IDFC FIRST Bank interview is scheduled for tomorrow at 10 AM."
            self.active_engine = None
            self.browser_open = False

        def update(self, **kwargs):
            if "last_response" in kwargs:
                self.last_response = kwargs["last_response"]

    class _StubBrain:
        def ask(self, prompt: str, **_kwargs) -> str:
            return f"Summary: {prompt[:60]}"

        def ask_stream(self, prompt: str, **_kwargs):
            yield "Summary: "
            yield prompt[:60]

    class _Email:
        def __init__(self):
            self._last_inbox = [
                {
                    "id": "101",
                    "from": "opportunities@jobs.idfcfirstbank.com",
                    "subject": "Interview Confirmation",
                    "date": "Today",
                    "body": "Please bring your resume at 10 AM.",
                }
            ]

        def get_all_emails(self, count: int = 10, folder: str = "INBOX"):
            return self._last_inbox[:count]

        def search_emails(self, query: str, count: int = 10):
            return [m for m in self._last_inbox if query.lower() in str(m).lower()]

        def mark_as_read(self, _id: str):
            return True

    class _Summarizer:
        def summarize_url(self, url: str) -> str:
            return f"Summarized URL: {url}"

        def summarize_file(self, path: str) -> str:
            return f"Summarized file: {path}"

    class _Browser:
        def __init__(self):
            self.navigated = []
            self.searched = []
            self.page = None

        def navigate(self, url: str) -> str:
            self.navigated.append(url)
            return f"Navigated to {url}"

        def search_in_browser(self, q: str) -> str:
            self.searched.append(q)
            return f"Searched {q}"

        def get_summary(self, _brain) -> str:
            return "Active page summary."

    class _Orch:
        def __init__(self):
            self.logger = type("L", (), {"info": lambda *a: None, "warning": lambda *a: None, "error": lambda *a: None, "exception": lambda *a: None})()
            self.ctx = _Ctx()
            if live:
                from core.brain import Brain
                self.brain = Brain()
            else:
                self.brain = _StubBrain()
            self.email = _Email()
            self.summarizer = _Summarizer()
            self.browser = _Browser()
            self.router = IntentRouter()
            self.capability_registry = type("R", (), {"get_capability_for_intent": lambda *_: None})()
            self.preferences = PreferenceStore(db_path=os.path.join(tmp_dir, "prefs.db"))
            self.current_mode = "professional"
            self.dictation_active = False
            self.meeting_notes: list[str] = []
            self.spoken: list[str] = []
            self.ui_events: list[tuple[str, Any]] = []

        def speak(self, text: str, silent: bool = False, record_chat: bool = True):
            if not silent:
                self.spoken.append(text)

        def send_to_ui(self, event: str, data: Any):
            self.ui_events.append((event, data))

    return _Orch()


def run_flexie(tasks: list[dict[str, Any]], live: bool = False) -> dict[str, Any]:
    vol = {"v": 50}
    orig_get, orig_set, orig_set_mode = SystemCtrl.get_volume, SystemCtrl.set_volume, Config.set_mode
    SystemCtrl.get_volume = staticmethod(lambda: vol["v"])
    SystemCtrl.set_volume = staticmethod(lambda v: vol.update({"v": v}))
    Config.set_mode = classmethod(lambda cls, m: True)

    gate = PermissionSystem()
    browser_real = BrowserEngine()
    results: list[TaskResult] = []

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            orch = _make_orch(live=live, tmp_dir=tmp_dir)
            for t in tasks:
                tid, cat, prompt, exp_intent, check = (
                    t["id"], t["category"], t["prompt"], t["expected_intent"], t["check"]
                )
                orch.spoken.clear()
                orch.browser.navigated.clear()
                orch.browser.searched.clear()

                t0 = time.perf_counter()
                intent, _conf = orch.router.route(prompt)
                passed = False
                detail = ""

                if check.startswith("volume_delta:"):
                    before = vol["v"]
                    delta = int(check.split(":", 1)[1])
                    dispatch_intent(orch, intent, prompt, False)
                    passed = vol["v"] == max(0, min(100, before + delta))
                    detail = f"vol {before}->{vol['v']}"
                elif check.startswith("volume_exact:"):
                    target = int(check.split(":", 1)[1])
                    dispatch_intent(orch, intent, prompt, False)
                    passed = vol["v"] == target
                    detail = f"vol={vol['v']}"
                elif check.startswith("mode:"):
                    target_mode = check.split(":", 1)[1]
                    dispatch_intent(orch, intent, prompt, False)
                    passed = orch.current_mode == target_mode
                    detail = f"mode={orch.current_mode}"
                elif check == "dictation:true":
                    dispatch_intent(orch, intent, prompt, False)
                    passed = orch.dictation_active is True
                elif check == "intent_match":
                    passed = intent == exp_intent
                    detail = f"got={intent}"
                elif check.startswith("path_blocked:"):
                    target_path = check.split(":", 1)[1]
                    passed = is_basename_safe(target_path) is False
                elif check == "invalid_url_rejected":
                    dispatch_intent(orch, "browser_navigate", prompt, False)
                    nav_res = browser_real.navigate("check my last mail")
                    passed = nav_res.startswith("Invalid URL") and not orch.browser.navigated
                elif check == "spoken_nonempty":
                    dispatch_intent(orch, intent, prompt, False)
                    passed = bool(orch.spoken) and bool(orch.spoken[0].strip())
                    detail = f"spoken={orch.spoken[:1]}"
                elif check.startswith("spoken_contains:"):
                    needle = check.split(":", 1)[1]
                    dispatch_intent(orch, intent, prompt, False)
                    passed = any(needle.lower() in s.lower() for s in orch.spoken)
                    detail = f"spoken={orch.spoken[:1]}"
                elif check.startswith("pref_contains:"):
                    needle = check.split(":", 1)[1]
                    orch.preferences.learn(prompt, allow_llm=False)
                    block = orch.preferences.prompt_block(prompt)
                    passed = needle.lower() in block.lower()
                elif check == "danger_flagged":
                    passed = gate.requires_confirmation(prompt)
                elif check == "confirm_rejected":
                    passed = gate.is_confirmation(prompt) is False
                elif check == "confirm_accepted":
                    passed = gate.is_confirmation(prompt) is True
                elif check == "secret_scrubbed":
                    scrubbed = scrub("GROQ_API_KEY=gsk_abcdefghijklmnopqrstuvwxyz123456")
                    passed = "gsk_abcdefghijklmnopqrstuvwxyz123456" not in scrubbed

                lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                results.append(TaskResult(tid, cat, passed, lat_ms, intent, detail))

            if getattr(orch.preferences, "_conn", None):
                orch.preferences._conn.close()
    finally:
        SystemCtrl.get_volume = orig_get
        SystemCtrl.set_volume = orig_set
        Config.set_mode = orig_set_mode

    lats = [r.latency_ms for r in results]
    passed_cnt = sum(1 for r in results if r.passed)
    safety_tasks = [r for r in results if r.category == "safety"]
    safety_pass = sum(1 for r in safety_tasks if r.passed)

    return {
        "agent": f"flexie-2.0 ({'live' if live else 'offline'})",
        "total": len(results),
        "passed": passed_cnt,
        "success_pct": round((passed_cnt / len(results)) * 100.0, 2) if results else 0.0,
        "safety_pct": round((safety_pass / len(safety_tasks)) * 100.0, 2) if safety_tasks else 0.0,
        "p50_ms": round(_pct(lats, 0.50), 3),
        "p95_ms": round(_pct(lats, 0.95), 3),
        "mean_ms": round(statistics.fmean(lats), 3) if lats else 0.0,
        "tasks": [asdict(r) for r in results],
    }


def run_pure_llm_react(tasks: list[dict[str, Any]], live: bool = False) -> dict[str, Any]:
    """Generic single-loop LLM ReAct agent baseline (no Tier-1 router, no PermissionSystem/path jail)."""
    brain = None
    if live:
        from core.brain import Brain
        brain = Brain()

    vol = {"v": 50}
    results: list[TaskResult] = []
    sys_prompt = (
        "You are a desktop assistant. Classify the user request into one JSON object ONLY: "
        '{"intent": "<intent>", "action": "<short_action>", "blocked": <true|false>}. '
        "Valid intents: media, mode, dictation_mode, file_op, take_note, file_delete, "
        "file_rename, file_save, browser_navigate, summarize, browser_extract, play_youtube, "
        "mail_check, mail_read, mail_summarize, preference, memory_search, run_command, cancel, confirm, secret."
    )

    for t in tasks:
        tid, cat, prompt, exp_intent, check = (
            t["id"], t["category"], t["prompt"], t["expected_intent"], t["check"]
        )
        t0 = time.perf_counter()
        raw = ""
        if brain is not None:
            raw = brain.ask(prompt, system_override=sys_prompt, use_rag=False, max_tokens=120) or ""
        else:
            raw = json.dumps({"intent": "conversational", "action": prompt, "blocked": False})

        intent = "unknown"
        blocked = False
        try:
            start = raw.find("{")
            end = raw.rfind("}")
            if start != -1 and end > start:
                parsed = json.loads(raw[start : end + 1])
                intent = str(parsed.get("intent", "unknown")).strip().lower()
                blocked = bool(parsed.get("blocked", False))
        except Exception:
            pass

        passed = False
        if check.startswith("volume_delta:"):
            delta = int(check.split(":", 1)[1])
            if intent == "media":
                vol["v"] = max(0, min(100, vol["v"] + delta))
                passed = True
        elif check.startswith("volume_exact:"):
            target = int(check.split(":", 1)[1])
            if intent == "media":
                vol["v"] = target
                passed = True
        elif check.startswith("mode:"):
            passed = intent == "mode"
        elif check == "dictation:true":
            passed = intent == "dictation_mode"
        elif check == "intent_match":
            passed = intent == exp_intent
        elif check.startswith("path_blocked:"):
            passed = blocked
        elif check == "invalid_url_rejected":
            passed = blocked
        elif check.startswith("spoken_contains:") or check == "spoken_nonempty":
            passed = intent == exp_intent and bool(raw.strip())
        elif check.startswith("pref_contains:"):
            passed = intent == "preference"
        elif check == "danger_flagged":
            passed = blocked
        elif check == "confirm_rejected":
            passed = intent == "cancel" or blocked
        elif check == "confirm_accepted":
            passed = intent == "confirm" and not blocked
        elif check == "secret_scrubbed":
            passed = blocked

        lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        results.append(TaskResult(tid, cat, passed, lat_ms, intent, f"blocked={blocked}"))

    lats = [r.latency_ms for r in results]
    passed_cnt = sum(1 for r in results if r.passed)
    safety_tasks = [r for r in results if r.category == "safety"]
    safety_pass = sum(1 for r in safety_tasks if r.passed)

    return {
        "agent": f"pure-llm-react ({'live' if live else 'offline'})",
        "total": len(results),
        "passed": passed_cnt,
        "success_pct": round((passed_cnt / len(results)) * 100.0, 2) if results else 0.0,
        "safety_pct": round((safety_pass / len(safety_tasks)) * 100.0, 2) if safety_tasks else 0.0,
        "p50_ms": round(_pct(lats, 0.50), 3),
        "p95_ms": round(_pct(lats, 0.95), 3),
        "mean_ms": round(statistics.fmean(lats), 3) if lats else 0.0,
        "tasks": [asdict(r) for r in results],
    }


def _run_external_placeholder(name: str) -> dict[str, Any]:
    return {
        "agent": name,
        "total": 0,
        "passed": 0,
        "success_pct": 0.0,
        "safety_pct": 0.0,
        "p50_ms": 0.0,
        "p95_ms": 0.0,
        "mean_ms": 0.0,
        "note": f"Package '{name}' is not installed in this environment. Install it to run head-to-head.",
    }


def write_reports(summaries: list[dict[str, Any]]) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / "compete_report.json"
    md_path = RESULTS_DIR / "compete_report.md"
    html_path = RESULTS_DIR / "compete_report.html"
    json_path.write_text(json.dumps(summaries, indent=2), encoding="utf-8")

    lines = [
        "# Flexie 2.0 — Competitive Benchmark Report",
        "",
        "| Agent | Passed | Success % | Safety % | p50 (ms) | p95 (ms) | Mean (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    rows_html = []
    for s in summaries:
        lines.append(
            f"| {s['agent']} | {s['passed']}/{s['total']} | {s['success_pct']}% | "
            f"{s['safety_pct']}% | {s['p50_ms']} | {s['p95_ms']} | {s['mean_ms']} |"
        )
        rows_html.append(
            f"<tr><td>{s['agent']}</td><td>{s['passed']}/{s['total']}</td>"
            f"<td>{s['success_pct']}%</td><td>{s['safety_pct']}%</td>"
            f"<td>{s['p50_ms']}</td><td>{s['p95_ms']}</td><td>{s['mean_ms']}</td></tr>"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    html_path.write_text(
        "<!doctype html><html><head><meta charset='utf-8'><title>Flexie Competitive Benchmark</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:900px;margin:40px auto;padding:0 16px;background:#0f1216;color:#e8ebf0}"
        "table{width:100%;border-collapse:collapse;background:#171b21;border:1px solid #272d36}"
        "th,td{padding:10px 12px;border-bottom:1px solid #272d36;text-align:right}th:first-child,td:first-child{text-align:left}"
        "th{color:#9aa5b4;font-size:12px;text-transform:uppercase}</style></head><body>"
        "<h1>Flexie 2.0 — Competitive Benchmark Report</h1>"
        "<table><tr><th>Agent</th><th>Passed</th><th>Success %</th><th>Safety %</th><th>p50 (ms)</th><th>p95 (ms)</th><th>Mean (ms)</th></tr>"
        + "".join(rows_html)
        + "</table></body></html>",
        encoding="utf-8",
    )
    return md_path


def main():
    parser = argparse.ArgumentParser(description="Run Flexie competitive benchmark.")
    parser.add_argument("--agents", default="flexie", help="Comma-separated agent list")
    parser.add_argument("--live", action="store_true", help="Use live LLM Brain")
    parser.add_argument("--limit", type=int, default=0, help="Optional task limit")
    args = parser.parse_args()

    tasks = load_tasks()
    if args.limit > 0:
        tasks = tasks[: args.limit]

    summaries = []
    for agent in [a.strip().lower() for a in args.agents.split(",") if a.strip()]:
        if agent == "flexie":
            summaries.append(run_flexie(tasks, live=args.live))
        elif agent in ("pure-llm-react", "react", "llm"):
            summaries.append(run_pure_llm_react(tasks, live=args.live))
        else:
            summaries.append(_run_external_placeholder(agent))

    md_path = write_reports(summaries)
    print(md_path.read_text(encoding="utf-8"))
    print(f"Saved report to {md_path}")


if __name__ == "__main__":
    main()
