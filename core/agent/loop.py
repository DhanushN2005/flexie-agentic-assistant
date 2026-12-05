"""The agent loop: understand the request, call tools, look at the results, repeat, then answer.

One JSON object per model turn:

    {"tool": "<name>", "args": {...}}        call a tool
    {"final": "<what to say>"}               finish; this is spoken to the user
    {"ask": "<one short question>"}          a required detail is missing; wait for the user's answer
    {"chat": true}                           not a task (small talk / a question): hand back to Flexie's normal chat

Guarantees:
* bounded: at most ``MAX_STEPS`` model calls and ``BUDGET_SECONDS`` of wall time;
* the same tool call three times in a row (or an A-B-A-B ping-pong) is stopped, not retried forever;
* a stop request (``orch.stop_event`` / barge-in) ends it at the next step, and speech from it is dropped;
* if the model is unreachable or answers with junk BEFORE anything was done, nothing happened and the caller falls back
  to the keyword path; after something was done it never falls back (that would repeat the action).
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import time
from typing import NamedTuple

from core.agent.tools import MAX_OBSERVATION, Tool, ToolResult, build_tools, catalog_text, validate_args

logger = logging.getLogger("Flexie.Agent")

MAX_STEPS = 6
BUDGET_SECONDS = 75.0
PENDING_TTL_SECONDS = 180.0
MAX_TRANSCRIPT_CHARS = 6000

SYSTEM_PROMPT = (
    "You are the planning brain of Flexie, a Windows desktop assistant. You decide what to do for the user's request "
    "by calling tools, one step at a time, and you reply with ONE JSON object per turn and nothing else.\n"
    "Formats: {\"tool\": name, \"args\": {...}} | {\"final\": \"short spoken answer\"} | {\"ask\": \"one short question\"} | "
    "{\"chat\": true}\n"
    "Rules:\n"
    "1. Work out what the user MEANS even when they use none of the usual words. A request to start a video call is "
    "meet_new; a request to put something in the calendar is calendar_event; 'have I mailed X' is mail_sent_check.\n"
    "2. If the request is plain conversation, a general-knowledge question, or something no tool is needed for, reply "
    "{\"chat\": true} on the first turn. Do not answer it yourself. But anything the user WANTS made, built, opened, "
    "sent, scheduled, found, played or changed is a task, never chat, even when phrased as 'I want...' or 'I need...'.\n"
    "3. If a required detail is missing (who to email, what time), reply {\"ask\": ...}. NEVER invent an email address, "
    "a person, a time, a file name or any detail the user did not give or a tool did not return.\n"
    "4. Sending, deleting, paying and inviting people are never done silently: use mail_stage (the user approves) or "
    "run_command (Flexie asks for confirmation itself).\n"
    "5. If the request is already one clear command, run it unchanged with run_command. Split a multi-part request "
    "into separate tool calls, in order, and keep going until every part is done.\n"
    "6. Output from run_command was already shown to the user; do not repeat it. Output from the other tools was NOT "
    "shown: put what the user needs to know into {\"final\": ...}.\n"
    "7. {\"final\"} is spoken aloud: at most two short sentences, plain words, no markdown, no lists.\n"
    "8. If a tool reports an error, fix the cause once; if it still fails, say so plainly in {\"final\"}.\n"
    "9. To build an app, website or dashboard: first make sure you know what it should contain and roughly how it should "
    "look. If the user gave neither, reply {\"ask\": ...} with ONE short question that offers examples. Never put private "
    "details about the user into a project unless they said what to include. Once known, call run_command with "
    "\"build a <complete description with every detail they gave>\"; Flexie then creates the project folder, writes it, "
    "opens it in VS Code and shows it in the browser."
)


# A first-turn "chat" verdict on a sentence that sounds like a request gets ONE second look (models vary run to run).
_REQUESTY = re.compile(r"\b(?:i\s+want|i\s+need|i'd\s+like|i\s+would\s+like|can\s+you|could\s+you|would\s+you|help\s+me|"
                       r"make|build|create|set\s+up|schedule|arrange|send|email|mail|find|open|play|show\s+me|remind)\b", re.I)


class AgentResult(NamedTuple):
    handled: bool       # False: nothing was done, let the keyword path handle the command
    status: str


def parse_action(text: str) -> dict | None:
    """First JSON object in the model's reply (tolerates code fences and chatter). None if there is no usable action."""
    if not isinstance(text, str) or not text.strip():
        return None
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[i:])
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("tool"), str) or isinstance(obj.get("final"), str) or isinstance(obj.get("ask"), str) \
                or obj.get("chat") is True:
            return obj
    return None


def _now_text() -> str:
    return _dt.datetime.now().strftime("%A %Y-%m-%d %H:%M")


def _history_text(orch, query: str) -> str:
    try:
        history = orch.get_conversation_history(current_query=query, limit=4)
        return orch._format_conversation_history(history)[-1500:]
    except Exception:  # noqa: BLE001
        return ""


def _context_text(orch) -> str:
    """Small, factual hints so 'that mail' / 'the first one' can be resolved."""
    bits = []
    eng = getattr(orch, "email", None)
    last = getattr(eng, "_last_inbox", None) if eng is not None else None
    if isinstance(last, list) and last:
        bits.append("Recently listed mail: " + "; ".join(
            f"{i}) {m.get('from', '?')[:40]} - {m.get('subject', '')[:60]}" for i, m in enumerate(last[:5], 1) if isinstance(m, dict)))
    spoken = getattr(getattr(orch, "ctx", None), "last_spoken", "")
    if spoken:
        bits.append("Flexie last said: " + str(spoken)[:200])
    return "\n".join(bits)


def _build_prompt(orch, tools: dict[str, Tool], transcript: list[str], query: str) -> str:
    body = "\n".join(transcript)
    if len(body) > MAX_TRANSCRIPT_CHARS:
        body = "...\n" + body[-MAX_TRANSCRIPT_CHARS:]
    parts = [f"Current date and time: {_now_text()}", "Tools:\n" + catalog_text(tools)]
    hist = _history_text(orch, query)
    if hist:
        parts.append("Recent conversation:\n" + hist)
    ctx = _context_text(orch)
    if ctx:
        parts.append(ctx)
    parts.append("Conversation so far (newest last):\n" + body)
    parts.append("Reply with the next JSON object.")
    return "\n\n".join(parts)


def _stopped(orch, epoch: int) -> bool:
    ev = getattr(orch, "stop_event", None)
    return bool((ev is not None and ev.is_set()) or getattr(orch, "_barge_in", 0) != epoch)


def _say(orch, text: str):
    try:
        orch.speak(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("speak failed: %s", e)


def _ask_model(orch, brain, prompt: str) -> str | None:
    try:
        reply = brain.ask(prompt, system_override=SYSTEM_PROMPT, use_rag=False, max_tokens=500,
                          expect_json=True, validate=lambda t: parse_action(t) is not None)
    except TypeError:                       # a brain without the newer keyword arguments
        reply = brain.ask(prompt, system_override=SYSTEM_PROMPT, use_rag=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("agent model call failed: %s: %s", type(e).__name__, e)
        return None
    return reply if isinstance(reply, str) else None


def run(orch, text: str, tools: dict[str, Tool] | None = None, brain=None, transcript: list[str] | None = None,
        max_steps: int = MAX_STEPS, budget_seconds: float = BUDGET_SECONDS, dry_run: bool = False) -> AgentResult:
    """Run the loop for one user request (or resume it with ``transcript`` after the user answered a question)."""
    brain = brain or getattr(orch, "brain", None)
    if brain is None:
        return AgentResult(False, "no_brain")
    tools = tools or build_tools()
    transcript = list(transcript or [])
    if not transcript:
        transcript.append(f"USER: {text}")
    else:
        transcript.append(f"USER_REPLY: {text}")
    epoch = getattr(orch, "_barge_in", 0)
    started = time.monotonic()
    did_something = False
    recent: list[str] = []
    bad_json = 0
    rechecked = False

    for step in range(max_steps):
        if _stopped(orch, epoch):
            return AgentResult(True, "stopped")
        if time.monotonic() - started > budget_seconds:
            _say(orch, "That is taking too long, so I stopped. Tell me which part you want me to retry.")
            return AgentResult(True, "timeout")
        try:
            orch.send_to_ui("AGENT_STEP", {"step": step + 1, "of": max_steps})
        except Exception:  # noqa: BLE001
            pass

        raw = _ask_model(orch, brain, _build_prompt(orch, tools, transcript, text))
        action = parse_action(raw) if raw else None
        if action is None:
            bad_json += 1
            if raw and bad_json < 2:
                transcript.append("SYSTEM: your last reply was not valid JSON. Reply with exactly one JSON object.")
                continue
            if not did_something:
                return AgentResult(False, "model_unavailable" if not raw else "unparsable")
            _say(orch, "I lost track of that request partway through. Please ask again for the part that is left.")
            return AgentResult(True, "unparsable")

        if dry_run:
            logger.info("[AGENT SHADOW] first action: %s", json.dumps(action)[:300])
            return AgentResult(False, "shadow:" + json.dumps(action)[:200])

        if action.get("chat") is True:
            if not did_something:
                if not rechecked and _REQUESTY.search(text or ""):
                    rechecked = True
                    transcript.append("SYSTEM: this may be a task the user wants done, not small talk. If any tool fits, "
                                      "call it; if a detail is missing, ask for it. Reply chat only if it is purely conversation.")
                    continue
                return AgentResult(False, "chat")
            return AgentResult(True, "done")
        if isinstance(action.get("final"), str):
            if _stopped(orch, epoch):
                return AgentResult(True, "stopped")
            final = action["final"].strip()
            if final:
                _say(orch, final)
            return AgentResult(True, "final")
        if isinstance(action.get("ask"), str):
            question = action["ask"].strip() or "Could you tell me a bit more?"
            transcript.append("ASSISTANT_ASKED: " + question)
            orch.agent_pending = {"transcript": transcript, "since": time.monotonic(), "query": text}
            _say(orch, question)
            return AgentResult(True, "ask")

        name = action.get("tool")
        tool = tools.get(name)
        transcript.append("ASSISTANT: " + json.dumps({"tool": name, "args": action.get("args", {})})[:600])
        if tool is None:
            transcript.append(f"OBSERVATION: error - unknown tool '{name}'. Tools: {', '.join(tools)}")
            continue

        ok, args, err = validate_args(tool, action.get("args"))
        if not ok:
            transcript.append(f"OBSERVATION: error - {err}")
            continue

        sig = name + json.dumps(args, sort_keys=True)
        recent.append(sig)
        if recent.count(sig) >= 3 or (len(recent) >= 4 and recent[-1] == recent[-3] and recent[-2] == recent[-4]):
            _say(orch, "I keep getting the same result, so I stopped instead of looping. Can you say it a different way?")
            return AgentResult(True, "loop")
        if recent.count(sig) == 2:
            transcript.append("SYSTEM: you already made this exact call. Do not repeat it; use the result or finish.")

        try:
            result = tool.fn(orch, args)
        except Exception as e:  # noqa: BLE001
            logger.warning("tool %s crashed: %s: %s", name, type(e).__name__, e)
            result = ToolResult(False, f"the tool crashed: {type(e).__name__}: {e}")
        if not isinstance(result, ToolResult):
            result = ToolResult(True, str(result))
        if result.ok or (tool.risk != "read" and not result.no_effect):
            did_something = True
        transcript.append(f"OBSERVATION: {'ok' if result.ok else 'error'} - {result.text[:MAX_OBSERVATION]}")
        if result.stop:
            return AgentResult(True, "waiting_for_user")

    _say(orch, "I could not finish that within the step limit. Tell me what is still missing and I will continue.")
    return AgentResult(True, "max_steps")
