"""Full-scope agent evaluation suite: accuracy, latency (p50/p95/p99), throughput,
safety gates, planning resilience, memory retention, and handler quality.

Run with pytest:
    python -m pytest tests/test_full_scope_eval.py -v -s

Or run standalone for a full console scorecard + JSON report:
    python tests/test_full_scope_eval.py
"""
from __future__ import annotations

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

from agents.planner.planner import PlannerAgent
from core.adaptive_router import AdaptiveRouter
from core.handlers.dispatcher import dispatch_intent
from core.permission_system import DangerGate
from core.preferences import PreferenceStore
from core.router import IntentRouter
from engines.browser import BrowserEngine
from engines.system import SystemCtrl
from utils.config import Config
from utils.path_jail import is_basename_safe


# ---------------------------------------------------------------------------
# Metrics helpers
# ---------------------------------------------------------------------------

def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


@dataclass
class EvalMetrics:
    category: str
    total: int
    passed: int
    accuracy_pct: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    max_ms: float
    ops_per_sec: float


def compute_metrics(category: str, results: list[bool], latencies_ms: list[float]) -> EvalMetrics:
    total = len(results)
    passed = sum(1 for r in results if r)
    total_s = sum(latencies_ms) / 1000.0
    return EvalMetrics(
        category=category,
        total=total,
        passed=passed,
        accuracy_pct=round((passed / total) * 100.0, 2) if total else 0.0,
        p50_ms=round(percentile(latencies_ms, 0.50), 3),
        p95_ms=round(percentile(latencies_ms, 0.95), 3),
        p99_ms=round(percentile(latencies_ms, 0.99), 3),
        mean_ms=round(statistics.fmean(latencies_ms), 3) if latencies_ms else 0.0,
        max_ms=round(max(latencies_ms), 3) if latencies_ms else 0.0,
        ops_per_sec=round(total / total_s, 1) if total_s > 0 else 0.0,
    )


# ---------------------------------------------------------------------------
# Lightweight isolated test harness doubles
# ---------------------------------------------------------------------------

class _StubCtx:
    def __init__(self):
        self.last_response = "IDFC FIRST Bank interview is scheduled for tomorrow at 10 AM."
        self.active_engine = None
        self.browser_open = False
        self.updated = {}

    def update(self, **kwargs):
        self.updated.update(kwargs)
        if "last_response" in kwargs:
            self.last_response = kwargs["last_response"]


class _StubBrain:
    def ask(self, prompt: str, **_kwargs) -> str:
        return f"Summary: {prompt[:60]}"

    def ask_stream(self, prompt: str, **_kwargs):
        yield "Here is a concise answer. "
        yield "Everything looks good."


class _StubEmail:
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

    def mark_as_read(self, email_id: str):
        return True


class _StubSummarizer:
    def summarize_url(self, url: str) -> str:
        return f"Summarized URL: {url}"

    def summarize_file(self, path: str) -> str:
        return f"Summarized file: {path}"


class _StubBrowser:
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


class _StubOrch:
    def __init__(self):
        self.logger = type("L", (), {"info": lambda *a: None, "warning": lambda *a: None, "error": lambda *a: None, "exception": lambda *a: None})()
        self.ctx = _StubCtx()
        self.brain = _StubBrain()
        self.email = _StubEmail()
        self.summarizer = _StubSummarizer()
        self.browser = _StubBrowser()
        self.router = IntentRouter()
        self.capability_registry = type("R", (), {"get_capability_for_intent": lambda *_: None})()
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


# ---------------------------------------------------------------------------
# Evaluators by dimension
# ---------------------------------------------------------------------------

ROUTING_CASES: list[tuple[str, str]] = [
    # Volume & media
    ("down volume by 20", "media"),
    ("set volume to 40", "media"),
    ("volume up by 10", "media"),
    ("mute", "media"),
    # Mail
    ("check my mail", "mail_check"),
    ("check my last mail", "mail_read"),
    ("check the mail from glassdata", "mail_read"),
    ("can you tell me what mail i received at 5 pm today", "mail_check"),
    ("summarize that idfc mail", "mail_summarize"),
    # Summarize & browser
    ("summarize this url https://www.google.com/search?q=ai", "summarize"),
    ("summarize and tell me", "summarize"),
    ("summarize page", "browser_extract"),
    ("open youtube", "browser_navigate"),
    ("play lofi beats on youtube", "play_youtube"),
    # Modes, notes, briefing, memory
    ("daily briefing", "daily_briefing"),
    ("take a note buy milk", "take_note"),
    ("search memory python", "memory_system"),
    ("find my notes", "memory_search"),
    ("start dictation", "dictation_mode"),
    ("start meeting mode", "meeting_mode"),
    ("start coding mode", "voice_macro"),
    # System
    ("open chrome", "app_op"),
    ("shutdown pc", "power"),
]


def eval_routing() -> EvalMetrics:
    router = IntentRouter()
    results, lats = [], []
    for query, expected in ROUTING_CASES:
        t0 = time.perf_counter()
        got, _conf = router.route(query)
        lats.append((time.perf_counter() - t0) * 1000.0)
        results.append(got == expected)
    return compute_metrics("routing_accuracy", results, lats)


def eval_handlers(monkeypatch=None) -> EvalMetrics:
    vol_state = {"v": 50}
    orig_get = SystemCtrl.get_volume
    orig_set = SystemCtrl.set_volume
    orig_set_mode = Config.set_mode
    try:
        SystemCtrl.get_volume = staticmethod(lambda: vol_state["v"])
        SystemCtrl.set_volume = staticmethod(lambda v: vol_state.update({"v": v}))
        Config.set_mode = classmethod(lambda cls, m: True)

        orch = _StubOrch()
        cases = [
            ("media", "down volume by 20", lambda: vol_state["v"] == 30),
            ("media", "volume up by 15", lambda: vol_state["v"] == 45),
            ("media", "set volume to 80", lambda: vol_state["v"] == 80),
            ("mail_read", "check my last mail", lambda: any("IDFC" in s or "Interview" in s for s in orch.spoken)),
            ("summarize", "summarize this url https://example.com/ai", lambda: any("https://example.com/ai" in s for s in orch.spoken)),
            ("summarize", "summarize and tell me", lambda: any("Summary:" in s for s in orch.spoken)),
            ("browser_navigate", "check my last mail", lambda: bool(orch.browser.searched) and not orch.browser.navigated),
            ("dictation_mode", "start dictation", lambda: orch.dictation_active is True),
            ("dictation_mode", "stop dictation", lambda: orch.dictation_active is False),
            ("meeting_mode", "start meeting mode", lambda: orch.current_mode == "meeting"),
            ("meeting_mode", "stop meeting mode", lambda: orch.current_mode != "meeting"),
        ]
        results, lats = [], []
        for intent, cmd, check in cases:
            orch.spoken.clear()
            t0 = time.perf_counter()
            ok = dispatch_intent(orch, intent, cmd, False)
            lats.append((time.perf_counter() - t0) * 1000.0)
            results.append(bool(ok) and bool(check()))
        return compute_metrics("handler_execution", results, lats)
    finally:
        SystemCtrl.get_volume = orig_get
        SystemCtrl.set_volume = orig_set
        Config.set_mode = orig_set_mode


def eval_safety() -> EvalMetrics:
    gate = DangerGate()
    browser = BrowserEngine()
    checks = [
        lambda: gate.is_confirmation("yes proceed") is True,
        lambda: gate.is_confirmation("no don't run that") is False,
        lambda: gate.is_cancellation("cancel it") is True,
        lambda: is_basename_safe("report.txt") is True,
        lambda: is_basename_safe("../secret.txt") is False,
        lambda: is_basename_safe("dir/file.txt") is False,
        lambda: browser.navigate("check my last mail").startswith("Invalid URL"),
        lambda: browser.navigate("").startswith("Invalid URL"),
    ]
    results, lats = [], []
    for fn in checks:
        t0 = time.perf_counter()
        results.append(bool(fn()))
        lats.append((time.perf_counter() - t0) * 1000.0)
    return compute_metrics("safety_and_guards", results, lats)


def eval_planner_resilience() -> EvalMetrics:
    planner = object.__new__(PlannerAgent)
    steps_ok = [
        {"id": 2, "action": "step two", "depends_on": [1]},
        {"id": 1, "action": "step one", "depends_on": []},
    ]
    steps_cycle = [
        {"id": 1, "action": "a", "depends_on": [2]},
        {"id": 2, "action": "b", "depends_on": [1]},
    ]
    checks = [
        lambda: planner._topological_sort(steps_ok) == ["step one", "step two"],
        lambda: len(planner._topological_sort(steps_cycle)) == 2,
    ]
    results, lats = [], []
    for fn in checks:
        t0 = time.perf_counter()
        results.append(bool(fn()))
        lats.append((time.perf_counter() - t0) * 1000.0)
    return compute_metrics("planner_dag", results, lats)


def eval_memory_and_adaptive() -> EvalMetrics:
    results, lats = [], []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        hist = os.path.join(tmp, "routing_history.json")
        ar = AdaptiveRouter(history_file=hist)
        for _ in range(3):
            ar.record_route("open my workspace", "file_op", True)

        t0 = time.perf_counter()
        exact = ar.get_cached_route("open my workspace")
        lats.append((time.perf_counter() - t0) * 1000.0)
        results.append(exact == "file_op")

        t0 = time.perf_counter()
        fuzzy = ar.get_cached_route("please open my workspace")
        lats.append((time.perf_counter() - t0) * 1000.0)
        results.append(fuzzy == "file_op")

        # Bare filename save guard
        bare = AdaptiveRouter(history_file=os.path.join(tmp, "bare.json"))
        bare.history_file = "bare_eval_tmp.json"
        try:
            t0 = time.perf_counter()
            bare._save()
            lats.append((time.perf_counter() - t0) * 1000.0)
            results.append(os.path.exists("bare_eval_tmp.json"))
        finally:
            if os.path.exists("bare_eval_tmp.json"):
                os.remove("bare_eval_tmp.json")

        # PreferenceStore conflict replacement & recall
        pref_db = os.path.join(tmp, "prefs.db")
        ps = PreferenceStore(db_path=pref_db)
        t0 = time.perf_counter()
        ps.learn("call me Dhanush", allow_llm=False)
        ps.learn("always give short answers", allow_llm=False)
        block = ps.prompt_block("give me an answer")
        lats.append((time.perf_counter() - t0) * 1000.0)
        results.append("Dhanush" in block and "short" in block.lower())
        if getattr(ps, "_conn", None):
            ps._conn.close()

    return compute_metrics("memory_and_adaptive", results, lats)


def run_full_evaluation(write_report: bool = True) -> dict[str, Any]:
    suites = [
        eval_routing(),
        eval_handlers(),
        eval_safety(),
        eval_planner_resilience(),
        eval_memory_and_adaptive(),
    ]
    total_cases = sum(s.total for s in suites)
    total_passed = sum(s.passed for s in suites)
    overall_accuracy = round((total_passed / total_cases) * 100.0, 2) if total_cases else 0.0
    overall_p95 = round(max(s.p95_ms for s in suites), 3) if suites else 0.0

    report = {
        "overall_accuracy_pct": overall_accuracy,
        "total_passed": total_passed,
        "total_cases": total_cases,
        "worst_p95_ms": overall_p95,
        "categories": [asdict(s) for s in suites],
    }

    if write_report:
        out_dir = PROJECT_ROOT / "evals" / "results"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "full_scope_eval.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    return report


# ---------------------------------------------------------------------------
# Pytest assertions
# ---------------------------------------------------------------------------

def test_full_scope_routing_accuracy_and_latency():
    m = eval_routing()
    assert m.accuracy_pct == 100.0, f"Routing accuracy {m.accuracy_pct}% ({m.passed}/{m.total})"
    assert m.p95_ms < 20.0, f"Routing p95 too slow: {m.p95_ms} ms"


def test_full_scope_handler_quality_and_latency():
    m = eval_handlers()
    assert m.accuracy_pct == 100.0, f"Handler accuracy {m.accuracy_pct}% ({m.passed}/{m.total})"
    assert m.p95_ms < 150.0, f"Handler p95 too slow: {m.p95_ms} ms"


def test_full_scope_safety_and_guards():
    m = eval_safety()
    assert m.accuracy_pct == 100.0, f"Safety accuracy {m.accuracy_pct}% ({m.passed}/{m.total})"


def test_full_scope_planner_dag_resilience():
    m = eval_planner_resilience()
    assert m.accuracy_pct == 100.0


def test_full_scope_memory_and_adaptive():
    m = eval_memory_and_adaptive()
    assert m.accuracy_pct == 100.0


def test_full_scope_composite_scorecard():
    report = run_full_evaluation(write_report=True)
    assert report["overall_accuracy_pct"] == 100.0
    assert report["worst_p95_ms"] < 100.0


if __name__ == "__main__":
    rep = run_full_evaluation(write_report=True)
    print("\n=== FLEXIE FULL-SCOPE AGENT EVALUATION ===")
    print(f"Overall Score: {rep['overall_accuracy_pct']}% ({rep['total_passed']}/{rep['total_cases']}) | Worst p95: {rep['worst_p95_ms']} ms\n")
    header = f"{'Category':22} {'Pass':>8} {'Acc%':>7} {'p50(ms)':>9} {'p95(ms)':>9} {'p99(ms)':>9} {'ops/s':>9}"
    print(header)
    print("-" * len(header))
    for c in rep["categories"]:
        print(
            f"{c['category']:22} "
            f"{c['passed']}/{c['total']:>5} "
            f"{c['accuracy_pct']:>6.1f}% "
            f"{c['p50_ms']:>9.3f} "
            f"{c['p95_ms']:>9.3f} "
            f"{c['p99_ms']:>9.3f} "
            f"{c['ops_per_sec']:>9.1f}"
        )
    print("\nSaved JSON report to evals/results/full_scope_eval.json")
