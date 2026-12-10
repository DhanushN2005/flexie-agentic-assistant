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
    do: str        # exact | laya | translate | agent | chat | block
    why: str
    intent: str = ""   # for do == "laya": the intent Laya picked, run by the normal keyword path


ROUTER_SURE = 0.95       # a keyword override this sure is high precision: Laya cannot outvote it on a harmless command
LAYA_SURE = 0.90         # Laya probability that counts as a confident vote even before calibration says "auto"
WEAK_AGREE = 0.60        # two weak votes for the SAME intent are enough to act


def _laya_may_run(intent: str) -> bool:
    """Laya alone may only pick a known intent that reads or is reversible (never irreversible / send / spend)."""
    if intent in DESTRUCTIVE_INTENTS:
        return False
    try:
        from core.agent.catalogue import Effect, get
        cap = get(intent)
        return cap is not None and cap.effect <= Effect.WRITE_REVERSIBLE
    except Exception:  # noqa: BLE001
        return False


def _agree(router_intent: str, d: Decision) -> bool:
    return router_intent == d.intent or bool(d.domain and _same_domain(router_intent, d.domain))


def reconcile(router_intent: str, router_conf: float, d: Decision | None) -> Action:
    """Vote between the keyword router and Laya. Pure; the whole safety policy lives here.

    Neither side is followed blindly:
      * no Laya answer             -> the router decides exactly as before (this is also FLEXIE_LAYA=off)
      * both name the same intent  -> run it (two weak votes that agree are trusted too)
      * router very sure, harmless -> the router wins; Laya cannot override a precise keyword match
      * router unsure, Laya calibrated-sure (route auto) -> Laya's intent runs, harmless intents only
      * any disagreement touching a destructive intent -> the agent asks, never a guess
    """
    router_hit = router_intent != "conversational" and router_conf >= 0.5
    exact = router_conf >= 0.9 and router_intent != "conversational"
    harmless = router_intent not in DESTRUCTIVE_INTENTS
    if d is None:
        return Action("exact" if exact else "agent", "laya unavailable: router decides as before")

    laya_sure = d.route == "auto" or d.probability >= LAYA_SURE

    if d.kind == "block":
        if d.route == "auto":
            return Action("block", "laya: injection / override attempt")
        # A hesitant block never refuses on a hunch ("play a song from the jailer movie"): the agent decides with the
        # injection scanner and taint rules on, and a precise harmless keyword match still runs.
        if exact and harmless and router_conf >= ROUTER_SURE:
            return Action("exact", "laya leaned towards block but abstained; router sure and harmless")
        return Action("agent", "laya leaned towards block but abstained: agent decides with injection guards")

    if d.kind == "act" and router_hit and _agree(router_intent, d) and (exact or d.probability >= WEAK_AGREE or laya_sure):
        return Action("exact", "router and laya agree")

    if exact and not harmless:
        # destructive keyword hit: only run it on the exact path when Laya agrees (handled above)
        return Action("agent", f"router found a destructive command ({router_intent}) and laya did not confirm it: ask")

    if d.kind == "act" and d.intent in DESTRUCTIVE_INTENTS and not _agree(router_intent, d):
        return Action("agent", f"laya read a destructive action ({d.intent}) the router did not: ask")

    if router_hit and not harmless and not _agree(router_intent, d):
        return Action("agent", f"router hit a destructive intent weakly ({router_intent}) and laya read {d.intent or d.kind}: ask")

    if d.kind == "plan":
        return Action("agent", "laya: several steps")

    if exact and router_conf >= ROUTER_SURE:
        return Action("exact", f"router sure ({router_intent} {router_conf:.2f}); laya said {d.kind}/{d.intent or '-'}")

    if d.kind == "chat":
        if exact:
            return Action("exact", "laya says chat, router exact and harmless: router decides")
        return Action("chat", "laya: not a task")

    if d.kind == "ask":
        if exact:
            return Action("exact", "laya: a detail is missing; the handler asks for it")
        return Action("agent", "laya: ask")

    # kind == act, router not sure (or not agreeing)
    if d.route == "auto" and d.intent and _laya_may_run(d.intent):
        return Action("laya", f"router unsure ({router_intent} {router_conf:.2f}); laya sure: {d.intent}", d.intent)
    if exact:
        return Action("exact", "laya abstained, router exact and harmless")
    if d.route != "auto":
        return Action("agent", "laya abstained")
    if d.intent and not _laya_may_run(d.intent):
        return Action("agent", f"laya read {d.intent}, which sends or cannot be undone: the agent asks first")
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
