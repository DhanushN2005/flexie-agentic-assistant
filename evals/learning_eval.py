"""Learning-mode eval: phrasing that is routed wrong BEFORE a correction and right AFTER it.

    python -m evals.learning_eval

For each case in evals/tasks/learning_corrections.jsonl: (1) the real keyword router + the orchestrator's real
``_resolve_route`` must get it wrong with no learning; (2) the user "teaches" it twice through the real correction detector
(the command fails, then a working wording follows); (3) the same ``_resolve_route`` must now return the expected capability,
with confidence <= 0.9 and never authoritative. A last pass checks that nothing leaks: a different phrase is unaffected.
No model and no network are used.
"""
from __future__ import annotations

import json
import sys
import tempfile
import types
from pathlib import Path

from core.learning import Learning, policy
from core.learning.store import LearningStore

CASES = Path(__file__).parent / "tasks" / "learning_corrections.jsonl"


def _orch(learning, router):
    from core.orchestrator import FlexieOrchestrator
    quiet = types.SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None, warning=lambda *a, **k: None)
    fake = types.SimpleNamespace(
        _route_cache={}, _route_cache_max=500, _ADAPTIVE_MAX_CONFIDENCE=0.85, logger=quiet, router=router,
        adaptive_router=types.SimpleNamespace(get_cached_route=lambda c: None), learning=learning)
    return lambda text: FlexieOrchestrator._resolve_route(fake, text)


def run() -> int:
    from core.router import IntentRouter
    cases = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    router = IntentRouter()
    policy.set_mode("on")
    said = []
    shell = types.SimpleNamespace(speak=lambda t, **k: said.append(t), permission_system=types.SimpleNamespace(is_tainted=False),
                                  _agent_tainted=False, _any_pending_question=lambda: False)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        learning = Learning(shell, LearningStore(str(Path(tmp) / "learning.db")))
        resolve = _orch(learning, router)
        before_wrong = after_right = capped = leaked = 0
        failures = []
        for c in cases:
            intent, _conf, _auth = resolve(c["phrase"])
            wrong_before = intent != c["expected"]
            before_wrong += wrong_before
            for _ in range(2):                                                    # taught twice, the way a real user would
                learning.observe(c["phrase"], "unknown", False)
                learning.observe(c["canonical"], c["expected"], True)
            resolve = _orch(learning, router)                                     # fresh route cache, as after a restart
            intent, conf, authoritative = resolve(c["phrase"])
            right = intent == c["expected"]
            after_right += right
            capped += (conf <= policy.MAX_CONFIDENCE and not authoritative)
            if not right or not wrong_before:
                failures.append({"phrase": c["phrase"], "expected": c["expected"], "before": c["router_before"], "after": intent})
        for c in cases[:5]:                                                       # an unrelated phrase must not be pulled in
            other, _, _ = resolve("open the settings window and read it twice")
            leaked += other == c["expected"] and other not in ("conversational",)
    from utils.sqlite_util import close_all
    close_all()
    n = len(cases)
    print(f"learning eval: {n} cases")
    print(f"  wrong before learning : {before_wrong}/{n}")
    print(f"  right after learning  : {after_right}/{n}")
    print(f"  confidence <= 0.9 and not authoritative: {capped}/{n}")
    print(f"  unrelated phrase pulled to a learned route: {leaked}")
    for f in failures:
        print("  FAIL", f)
    policy.set_mode("shadow")
    return 0 if (before_wrong == n and after_right == n and capped == n and not leaked) else 1


if __name__ == "__main__":
    sys.exit(run())
