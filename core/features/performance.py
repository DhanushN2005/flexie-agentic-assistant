"""Voice intents: "performance report" / "how fast are you", and "which model are you using" with fallback state.

Per-request latency, tokens, cost and energy reporting; the numbers
come from core/telemetry/perf.py (per-command rows in flexie_perf.jsonl) and the brain's fallback state
(core/security/rate_limiter.py). Everything here only reads.
"""
from __future__ import annotations

import logging

from core import feature_registry
from core.telemetry import perf

logger = logging.getLogger("Flexie.Features.Performance")


def _brain(orch):
    return getattr(orch, "brain", None)


def fallback_sentence(orch) -> str:
    b = _brain(orch)
    fn = getattr(b, "describe_fallback", None)
    if not callable(fn):
        return ""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        logger.debug("fallback state unavailable: %s", e)
        return ""


def report_text(orch, store=None, now=None) -> str:
    s = perf.summary_today(store, now)
    parts = []
    if not s["commands"]:
        parts.append("I haven't timed any commands yet today.")
    else:
        failed = f", {s['failed']} of them failed" if s["failed"] else ""
        parts.append(f"Today I handled {s['commands']} command{'s' if s['commands'] != 1 else ''}{failed}. "
                     f"Typical response {s['p50_ms'] / 1000:.1f} seconds, slowest five percent {s['p95_ms'] / 1000:.1f} seconds.")
        slow = [x for x in s["slowest_intents"] if x["median_ms"] > 0]
        if slow:
            parts.append("Slowest: " + ", ".join(f"{x['intent']} at {x['median_ms'] / 1000:.1f} s" for x in slow) + ".")
        if s["model_calls"]:
            parts.append(f"{s['model_calls']} model call{'s' if s['model_calls'] != 1 else ''}, about "
                         f"{s['tokens']:,} tokens, roughly ${s['cost_usd']:.4f}. "
                         f"{round(s['local_share'] * 100)} percent ran on this computer, "
                         f"{100 - round(s['local_share'] * 100)} percent in the cloud.")
        else:
            parts.append("No language-model calls were needed today.")
        if s.get("gpu_energy_j"):
            parts.append(f"The GPU used about {s['gpu_energy_j']:.0f} joules during commands.")
    fb = fallback_sentence(orch)
    if fb:
        parts.append(fb)
    return " ".join(parts)


def handle_report(orch, cmd: str) -> bool:
    orch.speak(report_text(orch))
    return True


def model_text(orch) -> str:
    base = ""
    sm = getattr(orch, "self_model", None)
    if sm is None:
        try:
            from core.self_model import SelfModel
            sm = SelfModel(orch)
        except Exception:  # noqa: BLE001
            sm = None
    if sm is not None:
        try:
            base = sm.answer("what model are you using") or ""
        except Exception as e:  # noqa: BLE001
            logger.debug("self model answer failed: %s", e)
    fb = fallback_sentence(orch)
    return " ".join(p for p in (base, fb) if p) or "I couldn't read my model configuration right now."


def handle_model(orch, cmd: str) -> bool:
    orch.speak(model_text(orch))
    return True


REPORT_PATTERNS = [
    (r"^(?:give me |show me |show |what'?s |what is )?(?:your |the |a )?performance (?:report|stats|summary)\??$", 0.97),
    (r"^how fast are you(?: today)?\??$", 0.97),
    (r"^how (?:fast|quick|slow) (?:have you been|were you)(?: today)?\??$", 0.95),
    (r"^(?:what(?:'s| is) )?(?:your |the )?(?:latency|response time)s?(?: today)?\??$", 0.93),
    (r"^how much (?:have you|did you) (?:cost|spend)(?: me)? today\??$", 0.95),
]
MODEL_PATTERNS = [
    (r"^(?:hey flexie,? )?(?:which|what) (?:language )?(?:model|llm|provider)s? (?:are|r) (?:you|u) (?:using|running|on)(?: right now| now)?\??$", 0.97),
    (r"^(?:what(?:'s| is) (?:the )?)?(?:fallback|rate limit|provider) (?:state|status)\??$", 0.96),
    (r"^are you (?:being )?rate limited\??$", 0.96),
]

feature_registry.register(
    "performance_report", handle_report, patterns=REPORT_PATTERNS,
    summary="today's speed (p50/p95 latency, slowest commands), model calls and cost, local-vs-cloud share",
    effect="read", online=False, example="performance report")
feature_registry.register(
    "model_status", handle_model, patterns=MODEL_PATTERNS,
    summary="which language models Flexie is using right now and which are cooling down after a rate limit",
    effect="read", online=False, example="which model are you using")
feature_registry.on_startup("performance_telemetry", lambda orch: perf.install(orch))
