"""Laya decision layer: a fine-tuned, calibrated model that decides what a request MEANS before any keyword is consulted.

Laya never writes text. For each request it answers typed questions in one forward pass (see training/laya_*.py):
    kind    act | plan | ask | chat | block      (one action / several steps / a needed detail is missing / not a task / injection)
    domain  a group of about ten (apps, media, files, web, mail, ...)           } two-level, because Laya is weak above ~20 options
    intent  the handler inside that domain                                      }
and says how sure it is: ``route`` is "auto" (calibrated, safe to act on) or "review" (it abstains: ask the agent).

Switch ``FLEXIE_LAYA``:
    off      the decision layer is skipped (keyword router + agent exactly as before)           default until a checkpoint exists
    shadow   Laya decides in the background and the result is only logged next to the router's, nothing changes
    on       Laya decides; the router is a cross-check and the fallback if Laya is unavailable

Laya runs as a tiny localhost sidecar (training/laya_server.py) in its own virtual environment so its packages never touch
the app's. Any failure (sidecar down, slow, malformed answer) yields ``None`` and Flexie carries on without it.

``reconcile`` is a pure function: given the router's answer and Laya's, it returns what to do. The rules are conservative:
    * Laya is the primary reader of meaning, but a destructive intent is never run on the exact path unless BOTH agree;
    * a disagreement or an abstention goes to the agent (which asks), never to a guess;
    * ``block`` refuses when Laya is sure (route auto); a hesitant block goes to the agent, never to a refusal on a hunch.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from typing import NamedTuple

logger = logging.getLogger("Flexie.Laya")

TIMEOUT_SECONDS = 0.6
DESTRUCTIVE_INTENTS = frozenset({"exit", "power", "file_delete", "mail_delete", "run_command", "comm", "chat_app"})
SHADOW_LOG = ".flexie_laya_shadow.jsonl"
KINDS = ("act", "plan", "ask", "chat", "block")


class Decision(NamedTuple):
    kind: str            # act | plan | ask | chat | block
    domain: str = ""
    intent: str = ""
    route: str = "review"        # auto: calibrated and safe to act on; review: abstained, send to the agent
    probability: float = 0.0
    seconds: float = 0.0


def mode() -> str:
    v = os.environ.get("FLEXIE_LAYA", "off").strip().lower()
    return v if v in ("off", "shadow", "on") else "off"


def _timeout() -> float:
    try:
        return max(0.1, float(os.environ.get("FLEXIE_LAYA_TIMEOUT", TIMEOUT_SECONDS)))
    except ValueError:
        return TIMEOUT_SECONDS


def _url() -> str:
    return os.environ.get("FLEXIE_LAYA_URL", "http://127.0.0.1:8765").rstrip("/")


def _token() -> str:
    return os.environ.get("FLEXIE_LAYA_TOKEN", "")


def _call(text: str) -> dict:
    req = urllib.request.Request(_url() + "/decide", json.dumps({"text": text}).encode(),
                                 {"Content-Type": "application/json", "X-Flexie-Token": _token()})
    with urllib.request.urlopen(req, timeout=_timeout()) as r:
        return json.load(r)


def decide(text: str, call=None) -> Decision | None:
    """Ask the sidecar. Never raises; None means 'no opinion' and the caller proceeds without Laya."""
    t0 = time.monotonic()
    call = call or _call
    try:
        out = call(text)
        kind = str(out.get("kind", ""))
        if kind not in KINDS:
            return None
        return Decision(kind, str(out.get("domain", "")), str(out.get("intent", "")), "auto" if out.get("route") == "auto" else "review",
                        float(out.get("probability", 0.0) or 0.0), time.monotonic() - t0)
    except Exception as e:  # noqa: BLE001
        logger.debug("laya unavailable: %s: %s", type(e).__name__, e)
        return None


class Action(NamedTuple):
    do: str        # exact | translate | agent | chat | block
    why: str


def reconcile(router_intent: str, router_conf: float, d: Decision | None) -> Action:
    """What to do given the keyword router's answer and Laya's. Pure; the whole safety policy lives here."""
    exact = router_conf >= 0.9 and router_intent != "conversational"
    if d is None:
        return Action("exact" if exact else "agent", "laya unavailable: router decides as before")
    if d.kind == "block":
        if d.route == "auto":
            return Action("block", "laya: injection / override attempt")
        # Laya leaned towards block but did not reach its calibrated threshold: refusing on a hunch would reject real requests
        # ("play a song from the jailer movie"). The agent decides instead, with the injection scanner and the taint rules on.
        return Action("agent", "laya leaned towards block but abstained: agent decides with injection guards")
    if d.route != "auto":
        # Laya abstained. A harmless exact command may proceed; anything destructive or unclear goes to the agent.
        if exact and router_intent not in DESTRUCTIVE_INTENTS:
            return Action("exact", "laya abstained, router exact and harmless")
        return Action("agent", "laya abstained")
    if d.kind == "chat":
        if exact and router_intent in DESTRUCTIVE_INTENTS:
            return Action("agent", "laya says chat but router found a destructive command: ask")
        return Action("chat", "laya: not a task")
    if d.kind in ("plan", "ask"):
        return Action("agent", f"laya: {d.kind}")
    # kind == act: one action
    router_hit = router_intent != "conversational" and router_conf >= 0.5
    if router_hit and router_intent in DESTRUCTIVE_INTENTS and not exact and router_intent != d.intent:
        return Action("agent", f"router hit a destructive intent weakly ({router_intent}) and laya read {d.intent}: ask")
    if exact:
        if router_intent == d.intent or (d.domain and _same_domain(router_intent, d.domain)):
            return Action("exact", "router and laya agree")
        if router_intent in DESTRUCTIVE_INTENTS or d.intent in DESTRUCTIVE_INTENTS:
            return Action("agent", f"disagree on a destructive action ({router_intent} vs {d.intent}): ask")
        return Action("translate", f"disagree ({router_intent} vs {d.intent}): rewrite then verify")
    return Action("translate", "laya: one action the router could not read")


_DOMAINS: dict[str, frozenset[str]] = {}


def set_domains(mapping: dict[str, list[str]]) -> None:
    """domain name -> intents in it (loaded from the checkpoint's label file by the caller)."""
    _DOMAINS.clear()
    _DOMAINS.update({k: frozenset(v) for k, v in mapping.items()})


def _load_domains() -> None:
    """domain -> intents, from laya_domains.json next to this file (kept in step with training/laya_schema.py by a test)."""
    try:
        from pathlib import Path
        set_domains(json.loads((Path(__file__).with_name("laya_domains.json")).read_text(encoding="utf-8")))
    except Exception as e:  # noqa: BLE001
        logger.debug("laya domains not loaded: %s", e)


def _same_domain(intent: str, domain: str) -> bool:
    return intent in _DOMAINS.get(domain, frozenset())


_load_domains()


def log_shadow(text: str, router_intent: str, router_conf: float, d: Decision | None, action: Action) -> None:
    try:
        entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text, "router": [router_intent, round(router_conf, 2)],
                 "laya": None if d is None else {"kind": d.kind, "domain": d.domain, "intent": d.intent, "route": d.route,
                                                 "p": round(d.probability, 3), "ms": round(d.seconds * 1000)},
                 "would": action.do, "why": action.why}
        with open(SHADOW_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        logger.debug("laya shadow log failed: %s", e)
