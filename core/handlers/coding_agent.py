"""Voice handlers for delegating coding to an external agent (Claude Code, Antigravity) and for web chat apps.

Who does the work (the gate):

* The user NAMED an agent ("ask Claude Code to ...", "use Antigravity to ...") -> run it, no questions about
  *who*. (A request that names nothing to build is still asked about, because there is nothing to run.)
* The user did NOT name one ("build me a todo app"):
    - small, self-contained code (a function, a script, a calculator) -> Flexie's own LLM, silently;
    - a real project (medium/high complexity) and an external agent is installed -> ASK which to use;
    - no external agent installed -> Flexie's own LLM, exactly as before.
* Anything vague ("build an app") is asked about first, once.

Questions are answered through ``handle_pending_reply`` (called from the controller), which expires after
two minutes and never swallows an unrelated command.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import urllib.parse

from core import coding_agents as ca

logger = logging.getLogger("Flexie.CodingAgentHandler")

PENDING_TTL = 120.0
AGENT_INPUT_TTL = 600.0          # a paused agent is not running (no cost), so it may wait longer for the user

_AGENT = r"(?:claude\s*code|antigravity(?:\s+(?:cli|agent))?|agy|open\s*code|gemini\s*cli|codex|claude|gemini)"
_VERB = r"(?:ask|tell|have|let|get|use|make|run|launch|start)"
_LEAD = re.compile(rf"^\s*(?:please\s+)?{_VERB}\s+(?:the\s+)?{_AGENT}\b\s*(?:to\s+|and\s+|for\s+|on\s+|with\s+|[:,]\s*)?",
                   re.IGNORECASE)
_DELEGATE = re.compile(rf"^\s*(?:please\s+)?(?:delegate|hand(?:\s+over)?|send|give|pass)\s+(?:this\s+|the\s+)?"
                       rf"(?:task\s+)?(?P<task>.+?)\s+(?:over\s+)?to\s+(?:the\s+)?{_AGENT}\b", re.IGNORECASE)
_HAND_THIS = re.compile(rf"^\s*(?:please\s+)?(?:delegate|hand(?:\s+over)?|send|give|pass)\s+(?:this|that|it|the\s+task|this\s+task)"
                        rf"\s+(?:over\s+)?to\s+(?:the\s+)?{_AGENT}\b\s*[:,\-]?\s*(?P<task>.*)$", re.IGNORECASE)
_NAMED = re.compile(r"\b(claude\s*code|antigravity|agy|open\s*code|gemini\s*cli|codex|claude|gemini)\b", re.IGNORECASE)
_START_VERB = re.compile(rf"^\s*(?:please\s+)?(?:{_VERB}|delegate|hand|send|give|pass)\b", re.IGNORECASE)
_CANCEL_NOW = re.compile(r"^\s*(?:please\s+)?(?:cancel|stop|abort|kill)\b", re.IGNORECASE)
_KEYS = {"claudecode": "claude", "claude": "claude", "antigravity": "antigravity", "agy": "antigravity",
         "opencode": "opencode", "geminicli": "gemini", "gemini": "gemini", "codex": "codex"}

_YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|please do|sounds good|alright)\b", re.IGNORECASE)
_NO = re.compile(r"^(?:no|nope|nah|cancel|never ?mind|forget it|stop|don'?t|do not|abort)\b", re.IGNORECASE)
_ALLOW = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok|okay|allow(?:\s+it)?|approve|go ahead|do it|let it|permit)\b", re.IGNORECASE)
_DENY = re.compile(r"^(?:no|nope|nah|skip|deny|reject|don'?t|do not|leave it out|never ?mind)\b", re.IGNORECASE)
_WRAP_UP = re.compile(r"^(?:that'?s\s+(?:all|enough|fine|it)|that\s+is\s+(?:all|enough|fine)|no\s+thanks?|nothing|never ?mind|"
                      r"i'?m\s+done|done|finish|wrap\s+(?:it\s+)?up|skip|no|nope)\b", re.IGNORECASE)
_OWN = re.compile(r"\b(?:yourself|you do it|you build|you handle|you can do|your own|myself|locally|local|flexie|"
                  r"build it yourself|do it yourself)\b", re.IGNORECASE)

_LABEL = {"claude": "Claude Code", "antigravity": "Antigravity", "opencode": "OpenCode", "gemini": "Gemini CLI",
          "codex": "Codex"}
_LABEL_ASK = {**_LABEL, "opencode": "OpenCode (free models)"}      # what the gate question says out loud


# ------------------------------------------------------------------ helpers
def _say(orch, text: str) -> None:
    orch.speak(text)


def _ui(orch, payload: dict) -> None:
    send = getattr(orch, "send_to_ui", None)
    if callable(send):
        try:
            send("CODING_AGENT", payload)
        except Exception as e:  # noqa: BLE001
            logger.debug("ui update failed: %s", e)


def explicit_agent(text: str) -> str | None:
    m = _NAMED.search(text or "")
    return _KEYS.get(re.sub(r"\s+", "", m.group(1).lower())) if m else None


def extract_task(text: str) -> str:
    """The work to do, with the "ask X to ..." wrapper removed (original casing kept)."""
    m = _HAND_THIS.match(text or "")             # "hand this task to antigravity: <task>"
    if m:
        return m.group("task").strip(" .,:;")
    m = _DELEGATE.match(text or "")
    if m:
        return m.group("task").strip(" .,:;")
    out = _LEAD.sub("", text or "", count=1)
    if out == text:
        out = re.sub(_AGENT, "", text or "", flags=re.IGNORECASE)
    return " ".join(out.split()).strip(" .,:;")


def _set_pending(orch, **state) -> None:
    state["since"] = time.monotonic()
    orch._coding_agent_pending = state


def _clear_pending(orch) -> None:
    orch._coding_agent_pending = None


def _own_build(orch, task: str) -> bool:
    """Let Flexie's own LLM/job pipeline build it (bypassing the gate exactly once)."""
    from core.jobs.handler import handle_job_intent
    orch._skip_coding_gate = True
    try:
        return handle_job_intent(orch, "dev_build", task)
    finally:
        orch._skip_coding_gate = False


# ------------------------------------------------------------------ running an agent
def _payload(run: ca.AgentRun) -> dict:
    return {"id": run.id, "status": run.status, "folder": run.cwd, "agent": run.agent_key, "activity": run.activity,
            "steps": run.tool_calls, "files": run.files, "task": run.task, "summary": run.summary,
            "minutes": int((time.time() - run.started) // 60),
            "needs": run.needs.kind if run.needs else None}


def short_summary(text: str, limit: int = 170) -> str:
    """The first sentence(s) of an agent's summary, short enough to be spoken in full.

    Flexie cuts long speech and says "I've posted the full text to your screen"; with the useful part ("I opened
    the project") at the END of a long summary, that part was lost. The full summary still goes to the dashboard.
    """
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    out = ""
    for sentence in re.split(r"(?<=[!?])\s+|(?<=[^\d\s][.])\s+", text):
        if out and len(out) + len(sentence) + 1 > limit:
            break
        out = f"{out} {sentence}".strip()
    return out if len(out) <= limit + 60 else out[:limit].rsplit(" ", 1)[0] + "."


def _finish(orch, run: ca.AgentRun) -> None:
    """Completion callback (worker thread): say what happened and open the results."""
    _clear_if_for(orch, run)
    label = run.label
    if run.status == "cancelled":
        _say(orch, f"{label} was cancelled.")
    elif run.status == "failed":
        msg = f"{label} stopped with a problem: {run.error or 'unknown error'}."
        if run.files:
            msg += f" It had already written {run.files} file{'s' if run.files != 1 else ''}, which are in the project folder."
        _say(orch, msg)
    else:
        opened: list[str] = []
        if ca.env_bool("FLEXIE_CODING_AGENT_OPEN_RESULTS", True) and (run.status == "done" or run.files):
            opened = ca.open_results(run.cwd)
        if run.status == "timeout":
            msg = f"{label} ran out of time ({run.error}). Whatever it finished is in the project folder."
        else:
            msg = f"{label} finished with {run.files} files."
        if opened:                                   # before the summary, so a cut-off never hides it
            msg += " I opened " + " and ".join(opened) + "."
        if run.status != "timeout" and run.summary:
            msg += " " + short_summary(run.summary)
        if run.notes:
            msg += " Note: " + "; ".join(run.notes) + "."
        entry = ca.find_entry(run.cwd) if run.status == "done" else None
        if entry and entry["kind"] != "html":
            msg += " Say 'run it' to try it."
        _say(orch, msg)
    try:
        from core import ui_events
        ok = run.status == "done"
        ui_events.card(orch, "coding_agent", f"{run.label}: {ca.run_title(run)}",
                       f"{run.status} · {run.files} files" + (f" · {short_summary(run.summary)}" if ok and run.summary else ""),
                       icon="✅" if ok else "⚠",
                       actions=[{"label": "Open folder", "open": run.cwd},
                                {"label": "Continue" if not ok else "Improve it", "cmd": "continue" if not ok else "improve it"}])
    except Exception:  # noqa: BLE001
        pass
    _ui(orch, _payload(run))                     # stays the last UI message (the dashboard reads it)
    _send_queued_followup(orch, run)


def _send_queued_followup(orch, run: ca.AgentRun) -> None:
    """An update the user gave while the agent was busy: send it now that the agent has finished."""
    queued, run.queued_followup = run.queued_followup, None
    if not queued or run.status == "cancelled":
        return
    key, instruction = queued
    mgr = ca.CodingAgentManager.get_instance()
    try:
        mgr.follow_up(run, key, instruction, on_done=lambda r: _finish(orch, r),
                      on_event=lambda r, kind, **kw: _on_event(orch, r, kind, **kw))
        _say(orch, f"Sending your update to {_LABEL.get(key, key)} now: {short_title(instruction, 10)}.")
    except (OSError, ValueError, ca.ActiveRunError) as e:
        _say(orch, f"I couldn't send your queued update to {_LABEL.get(key, key)}: {ca.clean_text(e, 120)}")


def _clear_if_for(orch, run: ca.AgentRun) -> None:
    st = getattr(orch, "_coding_agent_pending", None)
    if isinstance(st, dict) and st.get("run_id") == run.id:
        _clear_pending(orch)


# ------------------------------------------------------------------ monitoring: what the agent is doing / wants
def _on_event(orch, run: ca.AgentRun, kind: str, **kw) -> None:
    """Live events from the monitored agent (worker thread): progress, silence, and 'it needs you'."""
    if kind == "progress":
        _ui(orch, _payload(run))
    elif kind == "stalled":
        mins = max(1, int(kw.get("seconds", 0) // 60))
        _say(orch, f"{run.label} hasn't produced any output for about {mins} minute{'s' if mins != 1 else ''}. "
                   "I'm still watching it. Say 'cancel the coding agent' if you want it stopped.")
        _ui(orch, {**_payload(run), "stalled": True})
    elif kind == "needs_input":
        _ask_agent_input(orch, run, kw["needs"])


def _ask_agent_input(orch, run: ca.AgentRun, needs: ca.Needs) -> None:
    """The agent is paused on a question or a blocked action: tell the user and wait for the answer."""
    if needs.kind == "permission":
        msg = (f"{run.label} wants to {needs.text}, but it isn't allowed to do that on its own. "
               "Say 'allow it' to let it, or 'skip' to leave that out.")
        if needs.refused:
            msg += " It also tried to " + "; ".join(needs.refused) + ", which I can't approve by voice."
    else:
        msg = f"{run.label} is asking: {needs.text} Tell me your answer, or say 'that's all' to wrap up."
    _set_pending(orch, kind="agent_input", run_id=run.id, input_kind=needs.kind)
    _say(orch, msg)
    _ui(orch, _payload(run))
    timer = threading.Timer(AGENT_INPUT_TTL, _expire_agent_input, args=(orch, run.id, run.pauses))
    timer.daemon = True
    timer.start()


def _expire_agent_input(orch, run_id: str, pause: int | None = None) -> None:
    """Nobody answered: wrap the paused run up with what it already produced (and open the results).

    Tied to the run and to that particular pause, NOT to the shared pending slot: a run that was answered and
    paused again must not be cut short by the first pause's timer, and a run must never be left blocking new
    ones just because something else replaced the pending question.
    """
    mgr = ca.CodingAgentManager.get_instance()
    run = mgr.get(run_id)
    if run is None or run.status != "needs_input" or (pause is not None and run.pauses != pause):
        return
    st = getattr(orch, "_coding_agent_pending", None)
    if isinstance(st, dict) and st.get("run_id") == run_id:
        _clear_pending(orch)
    _say(orch, f"I didn't hear back about {run.label}, so I'm wrapping it up with what it has so far.")
    mgr.abandon(run)


def _paused_run(orch):
    """The run that is waiting for the user's answer, if any (None otherwise)."""
    st = getattr(orch, "_coding_agent_pending", None)
    mgr = ca.CodingAgentManager.get_instance()
    run = mgr.get(st.get("run_id")) if isinstance(st, dict) and st.get("kind") == "agent_input" else None
    if run is None:
        run = mgr.active_run()
    return run if run is not None and run.status == "needs_input" and run.needs is not None else None


def _tell_waiting(orch, run: ca.AgentRun) -> bool:
    _say(orch, f"{run.label} is still waiting for your answer: {run.needs.text} "
               "Answer that first, or say 'cancel the coding agent'.")
    return True


def _handle_agent_answer(orch, st: dict, text: str):
    """The user's reply to 'the agent is asking / was blocked'. Resumes the same agent session."""
    mgr = ca.CodingAgentManager.get_instance()
    run = mgr.get(st.get("run_id"))
    if run is None or run.status != "needs_input" or run.needs is None:
        _clear_pending(orch)
        return None
    if _CANCEL_NOW.match(text):
        _clear_pending(orch)
        mgr.cancel(run.id)
        return "handled"
    permission = st.get("input_kind") == "permission"
    if permission:
        if _ALLOW.match(text):
            rules = list(run.needs.rules)
            _clear_pending(orch)
            _say(orch, f"Allowed. Telling {run.label} to continue.")
            reply = "The user approved those actions, so you may run them now. Please continue where you left off."
            return _resume(orch, mgr, run, reply, rules)
        if _DENY.match(text):
            _clear_pending(orch)
            _say(orch, "Okay, I won't allow it.")
            mgr.abandon(run)
            return "handled"
    elif _WRAP_UP.match(text):
        _clear_pending(orch)
        _say(orch, "Okay, wrapping it up.")
        mgr.abandon(run)
        return "handled"
    if _answer_meta(orch, run, text, about=True, recent=True):
        return "handled"                         # "what's the status?" / "what prompt did you give it?": still waiting
    if _is_other_command(orch, text):
        return None                              # a different command: leave the agent waiting
    if permission:
        _say(orch, f"{run.label} is waiting. Say 'allow it' or 'skip'.")
        return "handled"
    _clear_pending(orch)
    _say(orch, f"Passing that to {run.label}.")
    return _resume(orch, mgr, run, text, [])


def _resume(orch, mgr, run: ca.AgentRun, reply: str, rules: list[str]):
    try:
        mgr.resume(run, reply, approve=rules)
    except (OSError, ca.ActiveRunError) as e:
        _say(orch, f"I couldn't continue {run.label}: {ca.clean_text(e, 120)}")
        mgr.abandon(run)
    return "handled"


def _not_installed(orch, key: str, task: str, avail: dict[str, str]) -> bool:
    label = _LABEL.get(key, key)
    if key == "antigravity" and ca.ide_command():
        mgr = ca.CodingAgentManager.get_instance()
        folder = mgr.new_project_dir(task)
        if ca.assist_in_ide(folder, task):
            _say(orch, "Antigravity's command line tool, agy, isn't installed, so I can't run it on my own. "
                       "I opened a fresh project folder in the IDE and copied the prompt to your clipboard. "
                       "Paste it into the agent panel to start.")
            return True
    broken = ca.CodingAgentManager.get_instance().diagnose(key)
    if broken:
        _say(orch, broken)
        return True
    others = [_LABEL[k] for k in avail]
    hint = f" {others[0]} is installed; say 'use {others[0]}' if you want that instead." if others else ""
    _say(orch, f"{label} isn't set up for me to run yet.{hint}")
    return True


def begin(orch, key: str, task: str, title: str = "") -> bool:
    """Start ``key`` on ``task`` (the user chose this agent, explicitly or by answering the gate).
    ``title``: the project's name when the project router already found one (used if the brief writer fails)."""
    title_hint = title or getattr(orch, "_project_title_hint", "") or ""
    try:
        orch._project_title_hint = ""
    except Exception:  # noqa: BLE001
        pass
    mgr = ca.CodingAgentManager.get_instance()
    if key not in ca.SPECS:
        _say(orch, f"I can drive {', '.join(_LABEL[k] for k in ca.SPECS)} so far, not {_LABEL.get(key, key)}.")
        return True
    avail = mgr.available()
    if key not in avail:
        return _not_installed(orch, key, task, avail)
    paused = _paused_run(orch)
    if paused is not None:                     # never replace the question an agent is waiting on
        return _tell_waiting(orch, paused)
    active = mgr.active_run()
    if active is not None:
        _say(orch, f"{active.label} is still working on '{ca.run_title(active)}'. "
                   "Say 'cancel the coding agent' to stop it.")
        return True
    from core.project_router import good_title, is_vague
    if ca.needs_clarification(task) or is_vague(task):
        _say(orch, f"What should {_LABEL[key]} build? Give me a sentence or two.")
        _set_pending(orch, kind="clarify", task="", agent=key, asked=1)
        return True
    title, brief, briefed = "", task, False
    try:
        from core import agent_brief
        try:
            orch.send_to_ui("STATE", "THINKING")        # ~2-6 s while the brief is written
        except Exception:  # noqa: BLE001
            pass
        made = agent_brief.enhance(getattr(orch, "brain", None), task)
        briefed = bool(made)
        if made:
            title, brief = made
            logger.info("[CODING AGENT] brief for %s: %r (%d chars)", key, title, len(brief))
        else:
            logger.info("[CODING AGENT] no brief from the model; sending the request as said")
    except Exception as e:  # noqa: BLE001   the brief is an improvement, never a reason not to start
        logger.warning("[CODING AGENT] brief failed: %s", e)
    # A project always gets a proper name (and so a proper folder name), even when the brief writer failed.
    try:
        from core.project_router import fallback_title
        title = good_title(title) or good_title(title_hint) or fallback_title(task)
    except Exception as e:  # noqa: BLE001
        logger.warning("[CODING AGENT] naming failed: %s", e)
    try:
        run = mgr.start(key, brief, on_done=lambda r: _finish(orch, r),
                        on_event=lambda r, kind, **kw: _on_event(orch, r, kind, **kw), title=title)
    except (OSError, ca.ActiveRunError) as e:
        _say(orch, f"I couldn't start {_LABEL[key]}: {ca.clean_text(e, 120)}")
        return True
    level = "full autonomy" if ca.autonomy() == ca.AUTONOMY_FULL else "limited to its own project folder"
    what = (f"{run.title} (with a full brief)" if briefed else run.title) if run.title else "this"
    _say(orch, f"Handing {what} to {_LABEL[key]}. It works on its own, {level}, and I'll tell you when it's done.")
    _ui(orch, {"id": run.id, "status": "running", "folder": run.cwd, "agent": key, "task": brief, "title": ca.run_title(run)})
    return True


# ------------------------------------------------------------------ voice entry points
def handle_coding_agent(orch, c: str) -> bool:
    """"ask Claude Code to ...", "use Antigravity to ...", "coding agent status", "cancel Claude Code"."""
    if not ca.enabled():
        _say(orch, "Coding-agent delegation is turned off.")
        return True
    mgr = ca.CodingAgentManager.get_instance()
    if _CANCEL_NOW.match(c or ""):
        if mgr.cancel():
            _clear_pending(orch)
            _say(orch, "Cancelling the coding agent.")
        else:
            _say(orch, "No coding agent is running right now.")
        return True
    if not _START_VERB.match(c or ""):
        run = mgr.latest()
        _say(orch, "I haven't handed anything to a coding agent yet." if run is None else describe_run(run))
        return True
    key = explicit_agent(c) or (mgr.preferred() or ["claude"])[0]
    return begin(orch, key, extract_task(c))


short_title = ca.short_title


def describe_run(run: ca.AgentRun) -> str:
    """One spoken answer to "what is it doing / is it done?" for a running or finished run."""
    task = ca.run_title(run)
    if run.status == "needs_input" and run.needs:
        if run.needs.kind == "permission":
            return (f"{run.label} is waiting for your decision: it wants to {run.needs.text}. "
                    "Say 'allow it' or 'skip'.")
        return f"{run.label} is waiting for your answer: {run.needs.text}"
    if run.active:
        mins = int((time.time() - run.started) // 60)
        return (f"{run.label} is {run.activity}, step {run.tool_calls}, about {mins} minutes in, "
                f"{run.files} files so far, working on '{task}'.")
    where = " You can find it in your agent projects folder."
    if run.status == "interrupted":
        waiting = f" It was waiting for you: {run.needs.text}" if run.needs else ""
        if not run.needs and run.files and run.cwd and os.path.isfile(os.path.join(run.cwd, "README.md")):
            # The agent often finishes and writes its README just before Flexie was closed: say so.
            return (f"{run.label} was building '{task}' when Flexie was closed, before it reported back, but it looks "
                    f"finished: the folder has {run.files} files and a README. Say 'open it' to see it, or 'continue' "
                    "to send it back to work on the same project.")
        return (f"{run.label} was working on '{task}' when Flexie was closed. It had written {run.files} files, saved in your agent "
                f"projects folder.{waiting} Say 'continue' and I'll send it back to work on the same project.")
    if run.status == "done":
        notes = (" Note: " + "; ".join(run.notes) + ".") if run.notes else ""
        return f"{run.label} finished '{task}' with {run.files} files. {run.summary[:240]}{notes}{where}"
    if run.status == "cancelled":
        return f"{run.label} was cancelled on '{task}'.{where}"
    why = run.error or "no reason given"
    return (f"{run.label} {'ran out of time' if run.status == 'timeout' else 'stopped with a problem'} on '{task}': "
            f"{why}. It wrote {run.files} files.{where} Say 'fix that' or 'continue' to send it back to work.")


# ------------------------------------------------------------------ talking ABOUT the agent that is working / worked
RECENT_SHORT = 300.0        # seconds: a bare "status?" right after a run still means that run
RECENT_LONG = 1800.0        # seconds: "the project" / "it" / the agent's name keeps meaning that run for half an hour

_Q_SHAPE = re.compile(r"^(?:please\s+)?(?:tell me|what|how|is|are|has|have|did|do you|can you tell|any|where|why|status|"
                      r"progress|give me|show me|check)\b|\?\s*$", re.IGNORECASE)   # NOT "update": "update the agent to…" is an instruction
_STATUS_WORD = re.compile(r"\b(status|progress|updates?|going|doing|done|finished|ready|completed?|working|stuck|"
                          r"how far|news|what\s+(?:about|abt)|how\s+about|how'?s|what'?s\s+up\s+with)\b", re.IGNORECASE)
_PROMPT_WORD = re.compile(r"\b(prompt|promt|bromt|instructions?|brief|what (?:did|have) you (?:give|given|tell|told|send|"
                          r"sent|ask)|what (?:was|is) the task)\b", re.IGNORECASE)
_ABOUT_RUN = re.compile(r"\b(project|app|chat\s?bot|build|agent|task|it|that|open\s*code|opencode|claude(?:\s*code)?|"
                        r"antigravity|agy|coding agent)\b", re.IGNORECASE)
_UNRELATED = re.compile(r"\b(battery|cpu|ram|memory|disk|wifi|internet|network|system|weather|stocks?|orders?|packages?|"
                        r"flights?|delivery|trains?|e-?mails?|mails?|downloads?|print(?:er)?)\b", re.IGNORECASE)
_FOLLOW = re.compile(r"^\s*(?:please\s+|can you\s+|could you\s+|go ahead and\s+)?(?:complete|finish|continue|resume|fix|"
                     r"redo|retry|improve|keep going|carry on|try again|go on)\b", re.IGNORECASE)
# Changing the work ("update the open code to add levels", "make the game faster"). Broader verbs, so they are only
# taken when the sentence names the agent or something that was built ("make that louder" is not about the agent).
_EDIT = re.compile(r"^\s*(?:please\s+|can you\s+|could you\s+|go ahead and\s+)?(?:update|change|modify|add|make|adjust|"
                   r"tweak|extend|rewrite|replace|remove|include|put|set)\b", re.IGNORECASE)
_BUILT_NOUN = re.compile(r"\b(project|app|application|game|program|code|ui|website|site|page|feature|levels?|screen|menu|"
                         r"button|bug|error|bot|dashboard)\b", re.IGNORECASE)
_NOTIFY_WHEN_DONE = re.compile(
    r"\b(?:once|when|after|as soon as)\b.*\b(?:done|finished|complete[d]?|ready)\b.*\b(?:let me know|tell me|notify|"
    r"inform|ping|update me)\b|\b(?:let me know|tell me|notify me|inform me|ping me)\b.*\b(?:once|when|after|as soon as)\b"
    r".*\b(?:done|finished|complete[d]?|ready)\b", re.IGNORECASE)
_RUN_VERB = re.compile(r"\b(?:run|start|launch|play|execute|try)\b|\bshow me (?:the )?(?:ui|game|app|website|result|screen)\b",
                       re.IGNORECASE)
_RUN_THING = re.compile(r"\b(game|app|application|program|website|site|ui|bot|tool|dashboard|page)\b", re.IGNORECASE)
_BUILT_WORDS = re.compile(r"\b(project|built|build|made|created|compiled|generated|coding agent)\b", re.IGNORECASE)
_WITH_AGENT = re.compile(rf"\s*\b(?:with|using|by|via|through)\s+(?:the\s+)?{_AGENT}\b", re.IGNORECASE)
_LEAD_AGENT = re.compile(rf"^\s*(?:please\s+)?(?:(?:update|change|modify|tell|ask|have|let)\s+)?(?:(?:the|teh)\s+)?{_AGENT}\b"
                         r"\s*(?:to\s+|and\s+|that\s+)?", re.IGNORECASE)


def _clean_instruction(text: str) -> str:
    """The work itself, without the "update the open code to ..." / "... with open code" wrapper."""
    out = _LEAD_AGENT.sub("", _WITH_AGENT.sub("", text or ""), count=1).strip(" .,?!")
    return out or (text or "").strip()


def _is_delegation(text: str) -> bool:
    """"ask Claude Code to ..." / "hand this to antigravity": a NEW task (the router handles it), unlike
    "tell me what prompt you gave open code", which merely starts with a delegation verb."""
    return bool(_LEAD.match(text) or _DELEGATE.match(text) or _HAND_THIS.match(text))


def _all_named(text: str) -> list[str]:
    seen: list[str] = []
    for m in _NAMED.finditer(text or ""):
        key = _KEYS.get(re.sub(r"\s+", "", m.group(1).lower()))
        if key and key not in seen:
            seen.append(key)
    return seen


def handle_contextual_query(orch, command: str):
    """Questions and follow-ups about the coding agent that is working (or just worked).

    The router knows nothing about a running agent, so "tell me the status", "is it done?", "what prompt did you
    give open code?" and "fix that problem" used to reach web search, the LLM (which invented a tool call), or
    Flexie's own build jobs. With a recent agent run they are answered here. Returns a status string if handled,
    or None to let normal routing continue.
    """
    if not ca.enabled():
        return None
    text = (command or "").strip()
    if not text or _is_delegation(text) or _UNRELATED.search(text):
        return None
    mgr = ca.CodingAgentManager.get_instance()
    run = mgr.latest()
    if run is None:
        return None
    age = 0.0 if run.active else time.time() - (run.finished or run.started)
    named = _all_named(text)
    if age > RECENT_LONG:
        # After half an hour (or a restart) a bare "it" is no longer clearly the agent, but its NAME or the words of the task still are
        generic = {"project", "build", "make", "create", "with", "that", "this", "like", "into", "from", "your", "please", "simple",
                   "need", "want", "have", "write", "code", "file", "files", "page", "using", "about", "status", "progress"}
        said = ca.run_title(run) + " " + run.task.rsplit("own words", 1)[-1]      # the title and what the user actually said
        words = {w for w in re.findall(r"[a-z]{4,}", said.lower())} - generic
        mentions_task = bool(words & set(re.findall(r"[a-z]{4,}", text.lower())))
        if age > 7 * 86400 or not (named or mentions_task):
            return None
    named = named or _all_named(text)
    about = bool(named) or bool(_ABOUT_RUN.search(text))
    if _NOTIFY_WHEN_DONE.search(text):
        # "once done let me know" is not a reminder (it was set for 5 minutes): Flexie already announces completion
        if run.active:
            _say(orch, f"Okay, I'll tell you the moment {run.label} is done.")
            return "handled"
        if age <= RECENT_SHORT:
            _say(orch, "It's already done. " + describe_run(run))
            return "handled"
        return None
    if _RUN_VERB.search(text) and not run.active and _refers_to_run(text, run, named, age):
        return _offer_run(orch, run)
    # a follow-up: finishing/fixing verbs need "about" (it/that/project/agent); editing verbs ("update", "make", "add")
    # need the agent's name or something that was built, so "make that louder" is left alone
    followup = (_FOLLOW.match(text) and about) or (_EDIT.match(text) and (named or _BUILT_NOUN.search(text)))
    if followup:
        if run.status == "needs_input":
            _say(orch, describe_run(run))
            return "handled"
        if run.active:
            return _queue_followup(orch, run, text, named)
        return _follow_up(orch, mgr, run, text, named)
    if _answer_meta(orch, run, text, about=about, recent=run.active or age <= RECENT_SHORT):
        return "handled"
    return None


def _refers_to_run(text: str, run: ca.AgentRun, named: list[str], age: float) -> bool:
    """Is "run the game" about the thing the agent built? (not "launch the app" meant for another app)"""
    if named or _BUILT_WORDS.search(text):
        return True
    haystack = f"{run.task} {run.summary}".lower()
    if any(n.lower() in haystack for n in _RUN_THING.findall(text)):
        return True
    return bool(re.search(r"\b(it|that|this)\b", text, re.IGNORECASE)) and age <= RECENT_SHORT


def _queue_followup(orch, run: ca.AgentRun, text: str, named: list[str]):
    """The agent is busy: remember the update and send it the moment it finishes."""
    key = named[0] if named and named[0] in ca.SPECS else run.agent_key
    instruction = _clean_instruction(text)
    run.queued_followup = (key, instruction)
    _say(orch, f"{run.label} is still working. I'll send that to {_LABEL.get(key, key)} as soon as it finishes: "
               f"{short_title(instruction, 10)}.")
    return "handled"


def _offer_run(orch, run: ca.AgentRun):
    """"run the game": open a web page directly, but ASK before running code an AI agent wrote."""
    entry = ca.find_entry(run.cwd)
    if entry is None:
        _say(orch, f"I couldn't tell how to run what {run.label} built. Its README in the project folder should say how.")
        return "handled"
    if entry["kind"] == "html":
        from utils.helpers import open_url_in_chrome
        open_url_in_chrome("file:///" + os.path.join(run.cwd, entry["file"]).replace("\\", "/"))
        _say(orch, f"I opened {entry['file']} in your browser.")
        return "handled"
    if entry["kind"] == "npm":
        _say(orch, "That project starts with npm. Open its folder and run npm install, then npm start; "
                   "I don't run that for you.")
        return "handled"
    _set_pending(orch, kind="run_project", run_id=run.id, file=entry["file"])
    _say(orch, f"That would run {entry['file']} with Python from {run.label}'s project folder. It was written by an AI "
               "agent, so only say yes if you're happy to run it. Say yes to run it.")
    return "handled"


def _run_confirmed(orch, st: dict):
    run = ca.CodingAgentManager.get_instance().get(st.get("run_id"))
    if run is None:
        _say(orch, "I lost track of that project, so I didn't run anything.")
        return "handled"
    status, detail = ca.launch_python(run.cwd, st["file"])
    if status == "running":
        _say(orch, f"{st['file']} is running. Close its window when you're done.")
    elif status == "exited":
        _say(orch, f"{st['file']} ran and finished without any error.")
    else:
        missing = ca._MISSING_MODULE.search(detail or "")
        if missing:
            _say(orch, f"It stopped right away because the Python package {missing.group(1)} isn't installed. "
                       f"Install it with pip install {missing.group(1)}, then ask me to run it again.")
        else:
            _say(orch, f"It stopped right away with an error: {detail}")
    return "handled"


def _answer_meta(orch, run: ca.AgentRun, text: str, *, about: bool, recent: bool) -> bool:
    """Answer "what prompt did you give it?" / "what is the status?" about ``run``. True if it was one of those."""
    if _PROMPT_WORD.search(text) and about:
        gave = f"a brief for {run.title}" if run.title else "this task"
        _say(orch, f"I gave {run.label} {gave}: {ca.clean_text(run.task, 400)} I also told it to "
                   "work only inside its own project folder, to ask me if something essential was unclear, and to finish "
                   "with a README and a short summary.")
        try:
            orch.send_to_ui("SAY", f"Brief sent to {run.label} ({ca.run_title(run)}):\n\n{run.task}")   # the full brief, on screen
        except Exception:  # noqa: BLE001
            pass
        return True
    if _STATUS_WORD.search(text) and _Q_SHAPE.search(text) and (about or recent):
        _say(orch, describe_run(run))
        return True
    return False


def _follow_up(orch, mgr, run: ca.AgentRun, text: str, named: list[str]):
    """"fix that problem with open code" / "complete the project": more work in the SAME project folder."""
    key = named[0] if named else run.agent_key
    if key not in ca.SPECS or key not in mgr.available():
        _not_installed(orch, key, run.task, mgr.available())
        return "handled"
    instruction = _clean_instruction(text)
    last = run.error or run.summary
    if last and run.status in ("failed", "timeout"):
        instruction += f" (What happened last time: {ca.clean_text(last, 300)})"
    try:
        mgr.follow_up(run, key, instruction, on_done=lambda r: _finish(orch, r),
                      on_event=lambda r, kind, **kw: _on_event(orch, r, kind, **kw))
    except (OSError, ValueError, ca.ActiveRunError) as e:
        _say(orch, f"I couldn't send that to {_LABEL[key]}: {ca.clean_text(e, 120)}")
        return "handled"
    resumed = key == run.agent_key and bool(run.session_id)
    _say(orch, f"Sending that back to {_LABEL[key]} in the same project folder"
               f"{', continuing where it left off' if resumed else ''}. I'll tell you when it's done.")
    return "handled"


def maybe_route_build(orch, command: str) -> bool:
    """Gate for build requests that did NOT name an agent. True = handled here (asked, or delegated)."""
    if not ca.enabled():
        return False
    if getattr(orch, "_skip_coding_gate", False):
        return False
    task = extract_task(command) if explicit_agent(command) else (command or "").strip()
    mgr = ca.CodingAgentManager.get_instance()
    avail = mgr.available()
    if not avail:
        return False                           # nothing external to offer: Flexie builds it, as before
    key = explicit_agent(command)
    if key:
        return begin(orch, key, task)
    if ca.needs_clarification(task):
        paused = _paused_run(orch)
        if paused is not None:
            return _tell_waiting(orch, paused)
        _say(orch, "What should I build? Tell me what it should do, in a sentence or two.")
        _set_pending(orch, kind="clarify", task="", agent=None, asked=1)
        return True
    cx = ca.classify_complexity(task)
    if not cx.external_worthy:
        return False                           # small enough: Flexie's own LLM
    options = mgr.preferred(avail)
    if not options:
        return False
    paused = _paused_run(orch)
    if paused is not None:                     # an agent is waiting on the user: do not overwrite its question
        return _tell_waiting(orch, paused)
    names = [_LABEL_ASK[k] for k in options]
    choices = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    _say(orch, f"That sounds like a {cx.level} project because {cx.reasons[0]}. I can hand it to {choices}, "
               f"or build it myself. Say {' or '.join(_LABEL[k] for k in options)}, or say yourself.")
    _set_pending(orch, kind="choice", task=task, options=options)
    return True


def _ttl(st: dict) -> float:
    return AGENT_INPUT_TTL if st.get("kind") == "agent_input" else PENDING_TTL


def has_pending(orch) -> bool:
    st = getattr(orch, "_coding_agent_pending", None)
    return isinstance(st, dict) and time.monotonic() - st.get("since", 0.0) <= _ttl(st)


def _is_other_command(orch, command: str) -> bool:
    """True when the reply is clearly a different, confident command (so it is not swallowed as an answer)."""
    router = getattr(orch, "router", None)
    if router is None:
        return False
    try:
        intent, conf = router.route(command)[:2]
    except Exception:  # noqa: BLE001
        return False
    return conf >= 0.9 and intent not in ("conversational", "dev_build", "build_project", "code_gen", "coding_agent")


def handle_pending_reply(orch, command: str):
    """Answer to a gate question. Returns a status string if consumed, or None to let normal routing continue."""
    st = getattr(orch, "_coding_agent_pending", None)
    if not isinstance(st, dict):          # nothing pending (or an orchestrator test double)
        return None
    if time.monotonic() - st.get("since", 0.0) > _ttl(st):
        _clear_pending(orch)
        return None
    text = (command or "").strip()
    if not text:
        return None

    if st["kind"] == "agent_input":
        return _handle_agent_answer(orch, st, text)

    if st["kind"] == "run_project":
        _clear_pending(orch)
        if _YES.match(text):
            return _run_confirmed(orch, st)
        if _NO.match(text):
            _say(orch, "Okay, I won't run it.")
            return "cancelled"
        return None                                 # something else: treat it as a fresh command

    if st["kind"] == "clarify":
        if _NO.match(text):
            _clear_pending(orch)
            _say(orch, "Okay, I dropped it.")
            return "cancelled"
        if _is_other_command(orch, text):
            _clear_pending(orch)
            return None
        _clear_pending(orch)
        task = f"{st.get('task', '')}. {text}".strip(". ") if st.get("task") else text
        if ca.needs_clarification(task):
            _say(orch, "I still don't know what to build, so I haven't started anything.")
            return "cancelled"
        if st.get("agent"):
            begin(orch, st["agent"], task)
        elif not maybe_route_build(orch, task):
            _own_build(orch, task)
        return "handled"

    options: list[str] = st.get("options", [])
    pick: str | None = None
    low = text.lower()
    if _NO.match(text):
        _clear_pending(orch)
        _say(orch, "Okay, I won't build it.")
        return "cancelled"
    note = ""
    if _OWN.search(low):
        pick = "own"
    else:
        named = _all_named(text)
        chosen = next((k for k in named if k in options), None)
        if chosen:
            pick = chosen
            missing = [k for k in named if k not in options]
            if missing:                          # "opencode and antigravity": say which one cannot be used
                note = f"{_LABEL[missing[0]]} can't run on its own here, so I'm using {_LABEL[chosen]}. "
        elif named:                              # asked only for an agent that is not available: explain, don't guess
            task = st["task"]
            _clear_pending(orch)
            begin(orch, named[0], task)
            return "handled"
        elif _YES.match(text):
            pick = options[0] if options else "own"
    if pick is None:
        _clear_pending(orch)               # not an answer: treat it as a fresh command
        return None
    task = st["task"]
    _clear_pending(orch)
    if pick == "own":
        _say(orch, "Okay, I'll build it myself.")
        _own_build(orch, task)
    else:
        if note:
            _say(orch, note.strip())
        begin(orch, pick, task)
    return "handled"


# ------------------------------------------------------------------ web chat apps
CHAT_APPS = {
    "chatgpt": ("ChatGPT", "https://chatgpt.com/", "q"),       # ?q= pre-fills the box (sending can vary)
    "claude": ("Claude", "https://claude.ai/new", None),        # the web ?q= was reported broken since Oct 2025
    "gemini": ("Gemini", "https://gemini.google.com/app", None),  # no documented prefill parameter
}
_CHAT_NAME = re.compile(r"\b(chat\s?gpt|openai|claude|gemini)\b", re.IGNORECASE)
_CHAT_PROMPT = re.compile(r"\b(?:and\s+)?(?:ask|say|type|write|tell)\s+(?:it\s+|him\s+)?(?:to\s+|that\s+)?(?P<q>.+)$",
                          re.IGNORECASE)


def handle_chat_app(orch, c: str) -> bool:
    """"open ChatGPT", "open claude", "open gemini and ask what is rust" - opens the web app in your browser."""
    m = _CHAT_NAME.search(c or "")
    name = m.group(1).lower() if m else "chatgpt"
    key = "chatgpt" if name in ("openai",) or name.startswith("chat") else name
    label, url, param = CHAT_APPS.get(key, CHAT_APPS["chatgpt"])
    q = _CHAT_PROMPT.search(c or "")
    question = q.group("q").strip(" .") if q else ""
    prefilled = bool(question and param)
    if prefilled:
        url = f"{url}?{param}={urllib.parse.quote(question)}"
    from utils.helpers import open_url_in_chrome
    open_url_in_chrome(url)
    if prefilled:
        _say(orch, f"Opened {label} with your question filled in. Press Enter to send it.")
    elif question:
        _say(orch, f"Opened {label}. It can't be pre-filled reliably, so I put your question in the clipboard.")
        try:
            import pyperclip
            pyperclip.copy(question)
        except Exception as e:  # noqa: BLE001
            logger.debug("clipboard unavailable: %s", e)
    else:
        _say(orch, f"Opened {label} in your browser.")
    return True
