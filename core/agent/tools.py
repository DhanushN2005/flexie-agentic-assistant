"""Tools the agent can call.

Two kinds:

* ``run_command`` is the bridge to EVERYTHING Flexie already does. The model rewrites a fuzzy request into one
  canonical command ("open chrome", "play X on youtube", "check my mail"), and that command goes through the normal
  safety check, danger gate and keyword router. Nothing that worked before is removed or bypassed.
* Native tools for things the keyword router could not do: searching inbox AND sent mail, reading a cleaned mail,
  "have I sent X a mail", staging an email for the user's approval, calendar events and Google Meet.

Every tool validates its arguments, never raises, and returns a ``ToolResult``. Tools that change something outside
Flexie either stage it for confirmation (mail) or only open a page for the user to confirm (calendar).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("Flexie.Agent.Tools")

MAX_OBSERVATION = 1800            # characters of tool output fed back to the model


@dataclass
class ToolResult:
    ok: bool
    text: str
    stop: bool = False            # True: the user must act next (confirmation / approval), end the agent turn
    no_effect: bool = False       # True: rejected before doing anything (safe to fall back to the keyword path)
    data: Any = None


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, dict]       # name -> {"type": string|integer|boolean|list, "required": bool, "description": str}
    fn: Callable[[Any, dict], ToolResult]
    risk: str = "read"            # read | stage | open | command


def validate_args(tool: Tool, args: Any) -> tuple[bool, dict, str]:
    """Check ``args`` against the tool's parameter spec. Returns (ok, cleaned, error)."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return False, {}, "args must be a JSON object"
    cleaned: dict = {}
    for name, spec in tool.params.items():
        present = name in args and args[name] not in (None, "")
        if not present:
            if spec.get("required"):
                return False, {}, f"missing required argument '{name}'"
            continue
        val, kind = args[name], spec.get("type", "string")
        try:
            if kind == "string":
                if not isinstance(val, (str, int, float)):
                    raise ValueError
                val = str(val).strip()
            elif kind == "integer":
                val = int(float(val))
            elif kind == "boolean":
                val = val if isinstance(val, bool) else str(val).strip().lower() in ("true", "yes", "1")
            elif kind == "list":
                val = val if isinstance(val, list) else re.split(r"[,;]\s*", str(val))
                val = [str(v).strip() for v in val if str(v).strip()]
        except (TypeError, ValueError):
            return False, {}, f"argument '{name}' must be {kind}"
        cleaned[name] = val
    return True, cleaned, ""


def catalog_text(tools: dict[str, Tool]) -> str:
    """One line per tool for the model's prompt."""
    lines = []
    for t in tools.values():
        args = ", ".join(f"{n}{'*' if s.get('required') else ''}: {s.get('type', 'string')}" for n, s in t.params.items())
        lines.append(f"- {t.name}({args}): {t.description}")
    return "\n".join(lines)


def _shorten(text: str, limit: int = MAX_OBSERVATION) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


# ───────────────────────────── run_command: the bridge to every existing Flexie function ─────────────────────────────
# Phrases the keyword router is known to handle. The model is shown these so it writes commands Flexie understands.
CANONICAL_EXAMPLES = (
    "open chrome", "close chrome", "play despacito on youtube", "search the web for solar panel prices",
    "volume up", "set volume to 40", "mute", "increase brightness", "take a screenshot", "check my mail",
    "read my latest email", "summarize my latest mail", "weather tomorrow", "set a reminder to call mom at 5 pm",
    "take a note buy milk", "delete the file report.txt", "system status", "build a todo web app", "lock the screen",
)
_FAIL_STATUSES = {"blocked", "failed"}


def ctl_ref(orch):
    ctl = getattr(orch, "controller", None)
    return ctl if ctl is not None and hasattr(ctl, "execute") else None


def _run_command(orch, args: dict) -> ToolResult:
    cmd = args["command"].strip()
    if len(cmd) > 300:
        return ToolResult(False, "command too long; write one short canonical command", no_effect=True)
    try:
        intent, conf, _auth = orch._resolve_route(cmd.lower())
    except Exception as e:  # noqa: BLE001
        return ToolResult(False, f"could not route that command: {e}", no_effect=True)
    if intent == "conversational" and conf < 0.5:
        return ToolResult(False, "Flexie does not recognise that as a command. Use one of the example phrases, or answer the "
                                 "user yourself with {\"final\": ...}.", no_effect=True)
    from core.agent.catalogue import needs_confirmation
    force = needs_confirmation(intent)             # irreversible or sends words to someone: the user must say confirm
    if force:
        from core.agent.injection import TAINT_REFUSAL, refuse_when_tainted
        if refuse_when_tainted(orch):               # untrusted content tried to steer this run: no send/delete/spend
            return ToolResult(False, TAINT_REFUSAL, no_effect=True)
    captured: list[str] = []
    orch._agent_capture = captured
    # The command was written by the model: any URL it makes Flexie open gets the SSRF guard (core/security/ssrf.py),
    # except a private host the user named in their own words ("open my dev server on localhost 3000").
    from core.security.ssrf import model_origin
    origin = model_origin(str(getattr(orch, "last_command_name", "") or ""))
    origin.__enter__()
    try:
        ctl = getattr(orch, "controller", None)
        if ctl is not None and hasattr(ctl, "execute"):
            if force:
                ctl._force_confirm_next = True
            status = ctl.execute(cmd, is_subcommand=True, silent=False, source="agent", depth=1)
        else:
            if force:
                return ToolResult(False, "this action needs the user's confirmation and no confirmation gate is available",
                                  no_effect=True)
            status = orch.handle_command(cmd, is_subcommand=True, silent=False, source="agent", depth=1)
    except Exception as e:  # noqa: BLE001
        logger.warning("run_command(%r) failed: %s", cmd, e)
        return ToolResult(False, f"the command raised an error: {type(e).__name__}: {e}")
    finally:
        origin.__exit__(None, None, None)
        orch._agent_capture = None
        if force and ctl_ref(orch) is not None:
            ctl_ref(orch)._force_confirm_next = False     # never leaks into the next, unrelated command
    said = _shorten(" ".join(captured), 1200)
    if status == "awaiting_confirmation":
        return ToolResult(True, "Flexie asked the user to confirm this action; wait for their answer.", stop=True)
    if status == "delegated":
        return ToolResult(True, "queued; it will run next", stop=False)
    if status in _FAIL_STATUSES or status is False:
        return ToolResult(False, said or f"the command did not run ({status})")
    note = "The user has already seen/heard this output; do not repeat it. " if said else ""
    return ToolResult(True, f"{note}output: {said}" if said else "done (no spoken output)")


# ───────────────────────────── mail ─────────────────────────────
def _engine(orch):
    eng = getattr(orch, "email", None)
    return eng if eng is not None and hasattr(eng, "search_mail") else None


def _format_hits(hits: list[dict], per: int = 450) -> str:
    from engines.mail_clean import email_text
    lines = []
    for i, m in enumerate(hits, 1):
        text = email_text(m, per).replace("\n", " ")
        lines.append(f"{i}. [{m.get('folder', 'inbox')}] from {m.get('from', '?')} to {m.get('to', '?')} on {m.get('date', '?')} | "
                     f"subject: {m.get('subject', '(none)')} | {text}")
    return "\n".join(lines)


def _mail_search(orch, args: dict) -> ToolResult:
    eng = _engine(orch)
    if eng is None:
        return ToolResult(False, "email is not set up")
    folder = args.get("folder", "inbox")
    if folder not in ("inbox", "sent", "all"):
        folder = "inbox"
    hits = eng.search_mail(query=args.get("query", ""), sender=args.get("sender", ""), to=args.get("to", ""),
                           folder=folder, days=args.get("days"), count=min(int(args.get("count", 5) or 5), 10))
    if hits and "error" in hits[0]:
        return ToolResult(False, hits[0]["error"])
    if not hits:
        return ToolResult(True, "no matching mail found")
    return ToolResult(True, _shorten(_format_hits(hits)), data=hits)


def _mail_read(orch, args: dict) -> ToolResult:
    eng = _engine(orch)
    if eng is None:
        return ToolResult(False, "email is not set up")
    msg = eng.get_email_by_index(int(args["index"]))
    if not msg:
        return ToolResult(False, "no mail with that number; run mail_search first")
    from engines.mail_clean import email_text
    return ToolResult(True, _shorten(f"from {msg.get('from')} | subject: {msg.get('subject')} | date: {msg.get('date')}\n"
                                     f"{email_text(msg, 3500)}", 3800))


def _mail_sent_check(orch, args: dict) -> ToolResult:
    eng = _engine(orch)
    if eng is None:
        return ToolResult(False, "email is not set up")
    res = eng.find_sent_to(args["to"], days=args.get("days"))
    if "error" in res:
        return ToolResult(False, res["error"])
    if not res["sent"]:
        return ToolResult(True, f"No. Nothing in the sent folder is addressed to {args['to']}.")
    last = res["last"]
    return ToolResult(True, f"Yes. {res['count']} mail(s) sent to {args['to']}; the latest was '{last['subject']}' on {last['date']}.")


def _mail_stage(orch, args: dict) -> ToolResult:
    from core.agent.injection import TAINT_REFUSAL, refuse_when_tainted
    if refuse_when_tainted(orch):
        return ToolResult(False, TAINT_REFUSAL, no_effect=True)
    from core.handlers.mail import _stage_draft
    from engines.email_engine import validate_address
    to = validate_address(args["to"])
    if not to:
        return ToolResult(False, "that is not a valid single email address; ask the user for it, never guess one")
    body = args["body"].strip()
    if not body:
        return ToolResult(False, "the body is empty")
    _stage_draft(orch, "send", to, args.get("subject", "").strip(), body)
    return ToolResult(True, "Draft staged. The user must say 'send it', 'cancel' or edit it; nothing was sent.", stop=True)


# ───────────────────────────── calendar / meet ─────────────────────────────
def _open_url(url: str) -> bool:
    import webbrowser

    from core.security.ssrf import is_safe_url
    # the agent's own tools only open public http(s) pages (hosts are Flexie's own constants: no DNS lookup needed)
    ok, why = is_safe_url(url, resolve=False)
    if not ok:
        logger.warning("refused to open %r: %s", (url or "")[:200], why)
        return False
    try:
        return bool(webbrowser.open(url))
    except Exception as e:  # noqa: BLE001
        logger.warning("could not open browser: %s", e)
        return False


def _calendar_event(orch, args: dict) -> ToolResult:
    from engines.calendar_tools import clean_guests, event_url
    guests_in = args.get("guests") or []
    guests = clean_guests(guests_in)
    dropped = [g for g in (guests_in if isinstance(guests_in, list) else []) if g not in guests]
    try:
        url = event_url(args["title"], args["start"], args.get("end"), guests, args.get("details", ""))
    except ValueError as e:
        return ToolResult(False, str(e))
    opened = _open_url(url)
    extra = " Click 'Add Google Meet video conferencing' on that page to attach a Meet link." if args.get("with_meet") else ""
    warn = f" Ignored invalid guest address(es): {', '.join(dropped)}." if dropped else ""
    if not opened:
        return ToolResult(False, "could not open the browser")
    return ToolResult(True, "Opened a pre-filled Google Calendar event for the user to review and save; nothing was created yet."
                            + extra + warn)


def _meet_new(orch, args: dict) -> ToolResult:
    from engines.calendar_tools import MEET_NEW_URL
    if not _open_url(MEET_NEW_URL):
        return ToolResult(False, "could not open the browser")
    return ToolResult(True, "Opened Google Meet (meet.new) to start an instant meeting; the user shares the link themselves.")


def _now(orch, args: dict) -> ToolResult:
    import datetime as dt
    n = dt.datetime.now()
    return ToolResult(True, n.strftime("%A %Y-%m-%d %H:%M"))


def _waiting_for(orch, args: dict) -> ToolResult:
    from core import pending
    found = pending.active(orch)
    if not found:
        return ToolResult(True, "Flexie is not waiting for any answer from the user.")
    return ToolResult(True, "; ".join(f"{p.kind}: {p.asked} ({int(p.expires_in)} s left)" for p in found))


def build_tools() -> dict[str, Tool]:
    """The tool catalogue. A function so tests (and later plugins) can extend or replace it."""
    S, I, B, L = "string", "integer", "boolean", "list"  # noqa: E741
    tools = [
        Tool("run_command",
             "Run ONE canonical Flexie command (apps, files, music, volume, brightness, screenshot, web search, weather, "
             "reminders, building a project...). Examples: " + "; ".join(f'"{e}"' for e in CANONICAL_EXAMPLES) + ". "
             "Rewrite the user's wish into this plain form. Output is spoken to the user by Flexie itself.",
             {"command": {"type": S, "required": True, "description": "one short canonical command"}}, _run_command, "command"),
        Tool("mail_search",
             "Search the user's mail. folder: inbox, sent or all. Use sender for who it is from, to for who it was sent to, "
             "query for words, days for recency. Returns cleaned content, newest first.",
             {"query": {"type": S}, "sender": {"type": S}, "to": {"type": S}, "folder": {"type": S}, "days": {"type": I},
              "count": {"type": I}}, _mail_search, "read"),
        Tool("mail_read", "Read the cleaned full text of mail number N from the last mail_search.",
             {"index": {"type": I, "required": True}}, _mail_read, "read"),
        Tool("mail_sent_check", "Answer 'have I sent a mail to <address>?' from the sent folder (yes/no, latest subject and date).",
             {"to": {"type": S, "required": True}, "days": {"type": I}}, _mail_sent_check, "read"),
        Tool("mail_stage",
             "Prepare an email for the user's approval. NEVER sends. Needs a real address the user gave or you found in their mail; "
             "if you do not have one, ask the user instead of guessing.",
             {"to": {"type": S, "required": True}, "subject": {"type": S}, "body": {"type": S, "required": True}},
             _mail_stage, "stage"),
        Tool("calendar_event",
             "Open a pre-filled Google Calendar event for the user to review and save. start/end are local ISO times like "
             "2026-12-08T17:00 (work them out from the current date and time). guests: valid emails only, never invent.",
             {"title": {"type": S, "required": True}, "start": {"type": S, "required": True}, "end": {"type": S},
              "guests": {"type": L}, "details": {"type": S}, "with_meet": {"type": B}}, _calendar_event, "open"),
        Tool("meet_new", "Open Google Meet to start an instant meeting right now.", {}, _meet_new, "open"),
        Tool("current_time", "Today's date, weekday and local time.", {}, _now, "read"),
        Tool("waiting_for", "What Flexie is currently waiting for the user to answer (a confirmation, a draft to send, a question).",
             {}, _waiting_for, "read"),
    ]
    return {t.name: t for t in tools}
