"""Hand coding work to an external coding agent (Claude Code, Antigravity CLI), monitor it, and open the results.

Design rules (why this looks the way it does):

* **No shell, ever.** Agents run through ``core.jobs.process`` primitives: argv list, scrubbed environment
  (Flexie's own API keys are not passed on), output to temp files, hard timeout, the whole process TREE is killed
  on timeout/cancel. The timeout matters: ``agy -p`` has documented hangs on Windows.
* **Bounded blast radius.** Every task gets its own new folder under the agent-projects root and the agent is
  started inside it. The default autonomy ("workspace") lets the agent edit files and run ordinary dev commands
  but denies deletes, pushes and network tools. Full autonomy (``--dangerously-skip-permissions``) is operator
  policy: only ``FLEXIE_CODING_AGENT_AUTONOMY=full`` in the environment enables it, never a voice command.
* **Monitored, not fire-and-forget.** The agent's event stream is read live (what it is doing, how many steps,
  whether it went quiet). A question it asks, or an action it was blocked from, is detected and the user is asked;
  the answer resumes the SAME agent session (``--resume``). Nothing the agent wants is silently dropped. Actions
  that are dangerous by nature can never be approved by voice.
* **Untrusted output.** What an agent prints is data: stripped, truncated, spoken, never routed back into the
  command pipeline.
* **Complexity gate.** Small snippets stay with Flexie's own LLM; real projects go to an external agent, and Flexie
  asks first when the user did not name one (see ``core/handlers/coding_agent.py``).
"""
from __future__ import annotations

import atexit
import contextlib
import fnmatch
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from core.jobs.process import (
    ProcessTracker,
    job_context,
    kill_process_tree,
    release_tracked,
    scrubbed_env,
    spawn_tracked,
)
from utils.paths import data_file

logger = logging.getLogger("Flexie.CodingAgents")

AUTONOMY_WORKSPACE = "workspace"
AUTONOMY_FULL = "full"
MAX_RESUMES = 5                      # rounds of "agent asks, user answers" before the run is wrapped up

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_CMD_META = re.compile(r'[&|<>^%"!\r\n]')


def env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    return default if val is None else str(val).strip().lower() in ("1", "true", "yes", "on")


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    """Master switch (FLEXIE_CODING_AGENT_ENABLED, default on). Read per call so tests/operators can flip it."""
    return env_bool("FLEXIE_CODING_AGENT_ENABLED", True)


def autonomy() -> str:
    """Operator policy only. Anything other than the literal word ``full`` means the safe default."""
    return AUTONOMY_FULL if os.getenv("FLEXIE_CODING_AGENT_AUTONOMY", "").strip().lower() == AUTONOMY_FULL else AUTONOMY_WORKSPACE


def clean_text(text: object, limit: int = 600) -> str:
    """Make agent output safe to show/speak: no control characters, collapsed whitespace, bounded length."""
    out = " ".join(_CTRL.sub(" ", str(text or "")).split())
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


# ====================================================================== complexity
_HIGH = re.compile(
    r"\b(full[- ]?stack|back[- ]?end|front[- ]?end|database|postgres(?:ql)?|mysql|mongo(?:db)?|sqlite|"
    r"auth(?:entication|orization)?|log-?in system|oauth|jwt|microservices?|docker(?:ize)?|kubernetes|"
    r"deploy(?:ment)?|ci/?cd|refactor(?:ing)?|migrat(?:e|ion)|rewrite|existing (?:project|repo|codebase)|"
    r"code ?base|repository|unit tests?|test suite|rest(?:ful)? api|graphql|websockets?|"
    r"multi[- ]?(?:page|file|user|tenant|module)|react|next\.?js|angular|vue|svelte|django|flask|fastapi|"
    r"express|spring|laravel|rails|payments?|stripe|admin panel|e-?commerce)\b", re.IGNORECASE)
_MEDIUM = re.compile(
    r"\b(app|application|web ?site|web ?app|game|tool|cli|bot|scraper|crawler|api(?!\s+keys?)|server|dashboard|plugin|"
    r"extension|portfolio|landing page|chat ?bot|tracker|manager|system|platform|library|package)\b", re.IGNORECASE)
_SIMPLE = re.compile(
    r"\b(function|snippet|one[- ]liner|regex|script|class|method|algorithm|query|explain|convert|rename|"
    r"format|comment|docstring|type hints?|hello world|calculator|stopwatch|timer|clock|fizz ?buzz|"
    r"palindrome|fibonacci|sort(?:ing)?)\b", re.IGNORECASE)

_FILLER = frozenset(
    "a an the me my your our please can could would you i we us build create make write develop generate code "
    "program app application website web site project tool something thing new simple small basic good nice "
    "cool some for to do it that this one let lets just want need like help with and of in on".split())


@dataclass(frozen=True)
class Complexity:
    level: str                 # "simple" | "medium" | "high"
    score: int
    reasons: tuple[str, ...]

    @property
    def external_worthy(self) -> bool:
        return self.level in ("medium", "high")


def classify_complexity(task: str) -> Complexity:
    """Cheap, deterministic triage (no LLM call, microseconds): is this a snippet or a project?"""
    text = task or ""
    high = sorted({m.group(0).lower() for m in _HIGH.finditer(text)})
    medium = sorted({m.group(0).lower() for m in _MEDIUM.finditer(text)})
    simple = sorted({m.group(0).lower() for m in _SIMPLE.finditer(text)})
    words = len(text.split())
    score = 2 * len(high) + len(medium) - 2 * len(simple)
    reasons: list[str] = []
    # "a chat bot that answers questions AND does web search AND has a settings page" is several parts
    parts = [c for c in re.split(r",|\band\b|\bwith\b|\bplus\b|\balso\b", text, flags=re.IGNORECASE)
             if len(re.findall(r"[A-Za-z]+", c)) >= 2]
    if len(parts) >= 3:
        score += len(parts) - 1
        reasons.append("it has several separate parts")
    if high:
        reasons.append("it involves " + ", ".join(high[:3]))
    if medium and not simple:
        reasons.append("it is a full " + medium[0])
    if words > 35:
        score += 2
        reasons.append("the request is long and detailed")
    elif words > 20:
        score += 1
    if score >= 4:
        level = "high"
    elif score >= 1:
        level = "medium"
    else:
        level = "simple"
        reasons = ["it is a small, self-contained piece of code"]
    return Complexity(level, score, tuple(reasons))


_GREETING = re.compile(r"^\s*(?:(?:hey|hi|ok|okay)\s+\w+[,.]?\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?",
                       re.IGNORECASE)


def run_title(run) -> str:
    """The run's proper name (written by the model with the brief), else the first words of its task."""
    return (getattr(run, "title", "") or "").strip() or short_title(getattr(run, "task", ""))


def short_title(task: str, words: int = 7) -> str:
    """A name for a task that reads well aloud and works as a folder name: no greeting or politeness, first few words."""
    parts = _GREETING.sub("", task or "").split()
    return " ".join(parts[:words]) if parts else "the task"


def human_duration(seconds: float) -> str:
    """"45 seconds", "1 minute", "15 minutes" (a short limit must not be spoken as "0 minutes")."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} second{'s' if s != 1 else ''}"
    m = s // 60
    return f"{m} minute{'s' if m != 1 else ''}"


def needs_clarification(task: str) -> bool:
    """True when the request names nothing to build ("build an app", "make something")."""
    tokens = [t for t in re.findall(r"[a-z0-9+#.]+", (task or "").lower()) if t not in _FILLER]
    return len(tokens) == 0


# ====================================================================== agent specs
FRAME = (
    "You are working inside a new, empty project folder, which is the current directory. Do all of your work "
    "inside it and never read or modify files outside it. Task: {task}\n"
    "If something essential is unclear, ask ONE short question and wait. "
    "When you are finished, make sure a short README.md explains how to run it, and reply with a plain "
    "2-3 sentence summary of what you built and how to run it.{prefs}"
)

_CLAUDE_ALLOWED = ",".join((
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(python *)", "Bash(python3 *)", "Bash(py *)", "Bash(pytest *)", "Bash(pip install *)",
    "Bash(node *)", "Bash(npm *)", "Bash(npx *)", "Bash(git status*)", "Bash(git diff*)", "Bash(git add *)",
    "Bash(git commit *)", "Bash(git --version*)", "Bash(git log*)", "Bash(git show*)", "Bash(ls*)", "Bash(dir*)",
    "Bash(mkdir *)",
))
_CLAUDE_DENIED = ",".join((
    "Bash(rm *)", "Bash(del *)", "Bash(rmdir *)", "Bash(rd *)", "Bash(format *)", "Bash(git push *)",
    "Bash(curl *)", "Bash(wget *)", "Bash(powershell *)", "Bash(reg *)", "Bash(shutdown *)", "Bash(taskkill *)",
))


@dataclass(frozen=True)
class AgentSpec:
    key: str
    label: str
    exe_names: tuple[str, ...]
    env_passthrough: tuple[str, ...] = ()
    resolver: Callable[[Callable[[str], str | None]], str | None] | None = None   # finds a WORKING binary


def _claude_argv(exe: str, prompt: str, level: str, timeout_s: int, budget: float, *,
                 resume_id: str | None = None, extra_allowed: tuple[str, ...] = ()) -> list[str]:
    argv = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--max-budget-usd", f"{budget:.2f}"]
    if resume_id:
        argv += ["--resume", resume_id]
    if level == AUTONOMY_FULL:
        argv.append("--dangerously-skip-permissions")
    else:
        allowed = ",".join((_CLAUDE_ALLOWED, *extra_allowed)) if extra_allowed else _CLAUDE_ALLOWED
        argv += ["--permission-mode", "acceptEdits", "--allowedTools", allowed, "--disallowedTools", _CLAUDE_DENIED]
    return argv


def _agy_argv(exe: str, prompt: str, level: str, timeout_s: int, budget: float, *,
              resume_id: str | None = None, extra_allowed: tuple[str, ...] = ()) -> list[str]:
    argv = [exe, "-p", prompt, "--output-format", "stream-json", "--print-timeout", f"{max(30, timeout_s - 20)}s"]
    if resume_id:
        argv += ["--conversation", resume_id]
    if level == AUTONOMY_FULL:
        argv.append("--dangerously-skip-permissions")   # default mode (auto) otherwise: risky actions are soft-denied
    return argv


# Commands that are NEVER approvable by voice, and that the agent's own policy denies. ONE list drives both the
# voice-approval gate (classify_denials) and OpenCode's deny rules, so they cannot disagree. Rules are anchored at the
# START of a command: a leading wildcard would also block harmless text such as `echo "perform the task"`.
_UNIX_HARD = ("rm", "del", "rmdir", "rd", "erase", "format", "curl", "wget", "powershell", "pwsh", "reg", "shutdown",
              "taskkill", "kill", "sudo", "chmod", "chown", "mkfs", "dd", "ri", "iwr", "irm", "iex", "saps")
_PS_HARD = ("Remove-Item", "Clear-Content", "Clear-Item", "Clear-RecycleBin", "Format-Volume", "Stop-Process",
            "Start-Process", "Set-ExecutionPolicy", "Invoke-WebRequest", "Invoke-RestMethod", "Invoke-Expression",
            "Set-ItemProperty", "Remove-ItemProperty", "New-ItemProperty", "Stop-Computer", "Restart-Computer")
_HARD_WORDS = frozenset((*_UNIX_HARD, *(c.lower() for c in _PS_HARD)))


# ---- OpenCode (open source; ships free models, no account needed)
_STUB_MAX = 100_000        # npm leaves a ~500-byte placeholder when the package's postinstall step did not run
_OPENCODE_PLATFORMS = ("opencode-windows-x64", "opencode-windows-x64-baseline", "opencode-windows-arm64")

# Without a policy OpenCode runs ANY shell command unattended (verified: it deleted a file with `rm` on defaults).
# So every project folder gets an opencode.json: edits allowed, a deny list, a dev-command allow list, and
# everything else "ask", which a headless run auto-rejects (we read that rejection and ask the user).
# Later rules win, so the deny list goes last and nothing a user approves can override it.
_OPENCODE_ALLOW = ("python *", "python3 *", "py *", "pytest *", "pip install *", "node *", "npm *", "npx *",
                   "git status*", "git diff*", "git add *", "git commit *", "git --version*", "git log*", "git show*",
                   "git rev-parse*", "git ls-files*", "ls*", "dir*", "mkdir *", "cat *", "type *", "echo *", "cd *", "Get-ChildItem*", "Get-Content *", "Test-Path *", "Set-Location *",
                   # harmless output / read-only PowerShell the model strings together to inspect a folder; without
                   # these it kept asking permission for things like `Write-Output "---"` (seen in a real session)
                   "Write-Output *", "Write-Host *", "Select-Object *", "Where-Object *", "Sort-Object *",
                   "Format-Table*", "Format-List*", "Out-String*", "Get-Location*", "Get-Item *", "Get-Command *",
                   "Resolve-Path *", "Join-Path *", "Split-Path *", "pwd*",
                   # read-only version / package checks and the PowerShell pipe sink (seen asking permission for `Out-Null` and
                   # `pip --version` in a real session)
                   "Out-Null*", "pip --version*", "pip list*", "pip show *", "pip freeze*", "python --version*", "python3 --version*",
                   "py --version*", "node --version*", "node -v*", "npm --version*", "npm -v*",
                   # creating / writing files is the job; the agent can already do it through its edit tool
                   "Set-Content *", "Add-Content *", "Out-File *", "New-Item *", "Copy-Item *")
_OPENCODE_DENY = tuple(dict.fromkeys((
    *(f"{w} *" for w in _UNIX_HARD),
    *(f"{c}*" for c in _PS_HARD), *(f"{c.lower()}*" for c in _PS_HARD),
    "git push*")))


def _is_real_binary(path: str) -> bool:
    try:
        return os.path.getsize(path) > _STUB_MAX
    except OSError:
        return False


def _resolve_opencode(which: Callable[[str], str | None]) -> str | None:
    """The OpenCode binary that actually runs. The npm shim on PATH is not enough: an install whose postinstall
    step was skipped leaves a stub that only prints an error, so look for the real platform binary next to it."""
    shim = which("opencode")
    if shim is None:
        return None
    if sys.platform != "win32":
        return shim
    pkgs = os.path.join(os.path.dirname(shim), "node_modules", "opencode-ai", "node_modules")
    for plat in _OPENCODE_PLATFORMS:
        cand = os.path.join(pkgs, plat, "bin", "opencode.exe")
        if _is_real_binary(cand):
            return cand
    return shim if shim.lower().endswith(".exe") and _is_real_binary(shim) else None


def opencode_config(approved: tuple[str, ...] | list[str] = ()) -> dict:
    """The permission policy written to <project>/opencode.json (``approved`` = exact commands the user allowed)."""
    bash: dict[str, str] = {"*": "ask"}
    bash.update({p: "allow" for p in _OPENCODE_ALLOW})
    for rule in approved:                                   # "Bash(git init)" -> "git init"
        cmd = rule[5:-1] if rule.startswith("Bash(") and rule.endswith(")") else rule
        if cmd and cmd not in _OPENCODE_DENY:
            bash[cmd] = "allow"
    bash.update({p: "deny" for p in _OPENCODE_DENY})
    return {"$schema": "https://opencode.ai/config.json",
            "permission": {"edit": "allow", "webfetch": "deny", "bash": bash}}


def _opencode_argv(exe: str, prompt: str, level: str, timeout_s: int, budget: float, *,
                   resume_id: str | None = None, extra_allowed: tuple[str, ...] = ()) -> list[str]:
    argv = [exe, "run", prompt, "--format", "json"]
    model = os.getenv("FLEXIE_OPENCODE_MODEL", "").strip()      # default: whatever free model OpenCode picks
    if model:
        argv += ["-m", model]
    if resume_id:
        argv += ["-s", resume_id]
    if level == AUTONOMY_FULL:
        argv.append("--auto")                                    # approves everything not explicitly denied
    return argv


def _loads(text: str):
    with contextlib.suppress(ValueError, TypeError):
        return json.loads(text)
    return None


def _parse_claude(stdout: str) -> tuple[bool, str, dict]:
    """Final answer from a single-JSON (non-streaming) Claude output, or raw text."""
    data = _loads(stdout)
    if isinstance(data, list):
        data = next((d for d in reversed(data) if isinstance(d, dict) and d.get("type") == "result"), None)
    if isinstance(data, dict) and ("result" in data or "is_error" in data):
        ok = not data.get("is_error") and data.get("subtype", "success") == "success"
        text = data.get("result") or data.get("error") or ""
        return ok, str(text), {"cost_usd": data.get("total_cost_usd"), "turns": data.get("num_turns")}
    return bool(stdout.strip()), stdout, {}


def _parse_agy(stdout: str) -> tuple[bool, str, dict]:
    data = _loads(stdout)
    if isinstance(data, dict) and ("response" in data or "status" in data):
        ok = str(data.get("status", "SUCCESS")).upper() == "SUCCESS" and not data.get("error")
        text = data.get("response") or data.get("error") or ""
        return ok, str(text), {"turns": data.get("num_turns")}
    return bool(stdout.strip()), stdout, {}


def _parse_raw(stdout: str) -> tuple[bool, str, dict]:
    return bool(stdout.strip()), stdout, {}


SPECS: dict[str, AgentSpec] = {
    "claude": AgentSpec("claude", "Claude Code", ("claude",), env_passthrough=("CLAUDE_CODE_GIT_BASH_PATH",)),
    "antigravity": AgentSpec("antigravity", "Antigravity", ("agy",)),
    "opencode": AgentSpec("opencode", "OpenCode", ("opencode",), resolver=_resolve_opencode),
}
_BUILDERS = {"claude": _claude_argv, "antigravity": _agy_argv, "opencode": _opencode_argv}
_PARSERS = {"claude": _parse_claude, "antigravity": _parse_agy, "opencode": _parse_raw}
PREFERENCE = ("antigravity", "claude", "opencode")      # who to recommend first when several are installed


def _style_hint(task: str) -> str:
    """One line with the user's stored coding preferences, appended to the FIRST prompt only (a resume keeps the session)."""
    try:
        from core import coding_profile
        hint = clean_text(coding_profile.plain_block(task), 900)
        return " " + hint if hint else ""
    except Exception:  # noqa: BLE001
        return ""


def build_argv(key: str, exe: str, task: str, level: str, timeout_s: int, budget: float, *,
               resume_id: str | None = None, extra_allowed: tuple[str, ...] = (), reply: str | None = None) -> list[str]:
    """argv for ``key``. A resume carries the user's ``reply`` instead of the task. Batch-file shims
    (agy.cmd) go through cmd.exe, so shell metacharacters are removed from the prompt."""
    prompt = clean_text(reply, 3000) if reply is not None else FRAME.format(task=clean_text(task, 3000), prefs=_style_hint(task))
    if exe.lower().endswith((".cmd", ".bat")):
        prompt = _CMD_META.sub(" ", prompt)
    if prompt.startswith("-"):
        prompt = " " + prompt                       # never let a user reply be parsed as a command-line flag
    return _BUILDERS[key](exe, prompt, level, timeout_s, budget, resume_id=resume_id, extra_allowed=extra_allowed)


# ====================================================================== monitoring: stream, needs, denials
_RULE_BAD = re.compile(r"[,()*?\[$`\r\n]")        # would widen an exact rule, split the list, or hide a subshell
_SPLIT = re.compile(r"&&|\|\||;|\||\n")


def _hard_denied(segment: str) -> bool:
    words = segment.strip().split()
    if not words:
        return False
    first = os.path.basename(words[0]).lower().removesuffix(".exe")
    return first in _HARD_WORDS or segment.strip().lower().startswith("git push")


@dataclass
class Needs:
    """What a paused agent is waiting for: an answer to a question, or approval of blocked actions."""
    kind: str                       # "question" | "permission"
    text: str                       # the question, or a spoken description of the blocked actions
    rules: list[str] = field(default_factory=list)      # allow-rules to add if the user approves
    refused: list[str] = field(default_factory=list)    # blocked actions that can never be approved by voice


def _covered_globs(key: str) -> tuple[str, ...]:
    """The command globs an agent is ALREADY allowed to run (so only the other sub-commands blocked it)."""
    if key == "claude":
        return tuple(r[5:-1] for r in _CLAUDE_ALLOWED.split(",") if r.startswith("Bash(") and r.endswith(")"))
    if key == "opencode":
        return _OPENCODE_ALLOW
    return ()


def _covered(segment: str, globs: tuple[str, ...]) -> bool:
    low = segment.lower()
    return any(fnmatch.fnmatchcase(low, g.lower()) for g in globs)


_REDIRECT = re.compile(r"\s*\d?>&\d|\s*\d?>\s*(?:nul|/dev/null)\b", re.IGNORECASE)


def speakable(segment: str) -> str:
    """A command as it should be read aloud: no `2>&1` noise (a TTS reads it as "2 and 1")."""
    return " ".join(_REDIRECT.sub("", segment).split())


def classify_denials(denials: list, covered: tuple[str, ...] = ()) -> tuple[list[str], list[str], list[str]]:
    """Split an agent's blocked actions into (allow rules, spoken descriptions, refused descriptions).

    Only plain shell commands can be approved, one exact rule per sub-command. Anything dangerous, anything that
    could widen the rule (wildcards, subshells, commas) and every non-shell tool is refused outright. Sub-commands
    the agent was already allowed to run (``covered``) are left out: they are not what blocked it.
    """
    rules: list[str] = []
    spoken: list[str] = []
    refused: list[str] = []
    for d in denials or []:
        if not isinstance(d, dict):
            continue
        tool = str(d.get("tool_name", "a tool"))
        inp = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
        if tool != "Bash":
            refused.append(f"use {tool}")
            continue
        if d.get("hard"):                         # blocked by an explicit deny rule: never approvable
            refused.append("run " + clean_text(inp.get("command", ""), 80))
            continue
        cmd = str(inp.get("command", ""))
        if not cmd.strip():
            continue                                  # nothing concrete to approve or to report
        segs = [x.strip() for x in _SPLIT.split(cmd) if x.strip()]
        picked: list[str] = []
        ok = bool(segs)
        for seg in segs:
            if seg.split()[0].lower() == "cd":
                continue
            if _hard_denied(seg) or _RULE_BAD.search(seg) or len(seg) > 200:
                ok = False
                break
            if _covered(seg, covered):
                continue
            picked.append(seg)
        if ok and picked:
            rules.extend(f"Bash({seg})" for seg in picked)
            shown = [speakable(s) for s in picked]
            text = " and ".join(shown[:2]) + (f" and {len(shown) - 2} more" if len(shown) > 2 else "")
            spoken.append("run " + clean_text(text, 110))
        elif ok:
            continue                                  # everything in it was already allowed: nothing to decide
        else:
            refused.append("run " + clean_text(speakable(cmd), 80))
    return list(dict.fromkeys(rules)), spoken, refused


_Q_END = re.compile(r"\?[\s*_\")\]]*$")


def question_text(text: str) -> str | None:
    """The question the agent ended on, if it did: a '?' in one of the last two paragraphs of its reply."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    for para in reversed(paras[-2:]):
        for line in reversed([ln.strip() for ln in para.splitlines() if ln.strip()]):
            if _Q_END.search(line) or "? " in line:
                return clean_text(line.replace("**", "").replace("__", ""), 300)
    return None


@dataclass
class StreamState:
    """Live view of one agent process, filled in line by line from its event stream."""
    session_id: str = ""
    activity: str = "starting"
    tool_calls: int = 0
    last_event: float = field(default_factory=time.monotonic)
    result: dict | None = None
    denied_live: int = 0
    recent: deque = field(default_factory=lambda: deque(maxlen=12))
    # agents with no final "result" event (OpenCode): blocked actions seen, the last step's text, clean stop
    denials: list = field(default_factory=list)
    answer_parts: list = field(default_factory=list)
    finished: bool = False


def _describe_tool(name: str, inp: dict) -> str:
    target = os.path.basename(str(inp.get("file_path") or inp.get("path") or ""))
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return f"writing {target}" if target else "writing files"
    if name == "Read":
        return f"reading {target}" if target else "reading files"
    if name == "Bash":
        return "running " + clean_text(inp.get("command", ""), 60)
    if name in ("Glob", "Grep"):
        return "searching the project"
    if name == "TodoWrite":
        return "planning the work"
    return f"using {name}"


def feed_claude(state: StreamState, ev: dict) -> None:
    """One Claude Code stream-json event (see ``claude -p --output-format stream-json --verbose``)."""
    state.last_event = time.monotonic()
    kind = ev.get("type")
    if ev.get("session_id"):
        state.session_id = str(ev["session_id"])
    if kind == "assistant":
        for block in (ev.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                state.tool_calls += 1
                state.activity = _describe_tool(str(block.get("name", "")), block.get("input") or {})
                state.recent.append(state.activity)
    elif kind == "system" and ev.get("subtype") == "permission_denied":
        state.denied_live += 1
    elif kind == "result":
        state.result = ev
        state.activity = "finishing"


def feed_agy(state: StreamState, ev: dict) -> None:
    """One Antigravity CLI stream-json event (init / step_update / result, per its headless docs)."""
    state.last_event = time.monotonic()
    kind = str(ev.get("event") or ev.get("type") or "")
    if ev.get("conversation_id"):
        state.session_id = str(ev["conversation_id"])
    if kind == "step_update":
        state.tool_calls += 1
        state.activity = clean_text(ev.get("description") or ev.get("step") or f"step {state.tool_calls}", 60)
        state.recent.append(state.activity)
    elif kind == "result":
        state.result = ev
        state.activity = "finishing"


def feed_opencode(state: StreamState, ev: dict) -> None:
    """One OpenCode ``--format json`` event: step_start / tool_use / text / step_finish (no final result event)."""
    state.last_event = time.monotonic()
    kind = ev.get("type")
    part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
    if ev.get("sessionID"):
        state.session_id = str(ev["sessionID"])
    if kind == "step_start":
        state.answer_parts.clear()                 # only the last step's text is the final answer
        state.activity = "thinking"
    elif kind == "text":
        state.answer_parts.append(str(part.get("text", "")))
    elif kind == "tool_use":
        st = part.get("state") if isinstance(part.get("state"), dict) else {}
        name = str(part.get("tool", ""))
        inp = st.get("input") if isinstance(st.get("input"), dict) else {}
        state.tool_calls += 1
        target = os.path.basename(str(inp.get("filePath") or inp.get("path") or ""))
        if name == "bash":
            state.activity = "running " + clean_text(inp.get("command", ""), 60)
        elif name in ("write", "edit", "patch", "multiedit"):
            state.activity = f"writing {target}" if target else "writing files"
        elif name == "read":
            state.activity = f"reading {target}" if target else "reading files"
        elif name in ("glob", "grep", "list"):
            state.activity = "searching the project"
        else:
            state.activity = f"using {name}"
        state.recent.append(state.activity)
        err = str(st.get("error") or "") if st.get("status") == "error" else ""
        if "rejected permission" in err or "prevents you from using" in err:
            state.denied_live += 1
            state.denials.append({"tool_name": "Bash" if name == "bash" else name,
                                  "tool_input": {"command": inp.get("command", "")} if name == "bash" else inp,
                                  "hard": "prevents you from using" in err})   # a deny rule, not an "ask"
    elif kind == "step_finish" and part.get("reason") == "stop":
        state.finished = True
        state.activity = "finishing"


_FEEDERS = {"claude": feed_claude, "antigravity": feed_agy, "opencode": feed_opencode}


@dataclass
class Final:
    ok: bool
    text: str
    meta: dict
    session_id: str
    denials: list
    waiting: bool = False
    agent: str = ""


def interpret(key: str, state: StreamState, stdout_tail: str, returncode: int) -> Final:
    """What the finished process produced, from its ``result`` event (or its raw output if there was none)."""
    final = _interpret(key, state, stdout_tail, returncode)
    final.agent = key
    return final


def _interpret(key: str, state: StreamState, stdout_tail: str, returncode: int) -> Final:
    r = state.result
    if key == "claude" and r is not None:
        ok = not r.get("is_error") and r.get("subtype", "success") == "success"
        reason = "; ".join(str(e) for e in (r.get("errors") or [])) or str(r.get("subtype") or "")   # e.g. "Reached maximum budget ($0.01)"
        return Final(ok, str(r.get("result") or r.get("error") or ("" if ok else reason)),
                     {"cost_usd": r.get("total_cost_usd"), "turns": r.get("num_turns")},
                     str(r.get("session_id") or state.session_id), list(r.get("permission_denials") or []))
    if key == "antigravity" and r is not None:
        status = str(r.get("status", "SUCCESS")).upper()
        return Final(status == "SUCCESS" and not r.get("error"), str(r.get("response") or r.get("error") or ""),
                     {"turns": r.get("num_turns")}, str(r.get("conversation_id") or state.session_id), [],
                     waiting=status == "WAITING")
    if key == "opencode":
        text = " ".join(p.strip() for p in state.answer_parts if p.strip())
        return Final(returncode == 0 and (state.finished or bool(text)), text, {}, state.session_id, list(state.denials))
    ok, text, meta = _PARSERS[key](stdout_tail)
    return Final(ok and returncode == 0, text, meta, state.session_id, [])


def detect_needs(final: Final) -> tuple[Needs | None, list[str]]:
    """Is the agent waiting on the user? Returns (needs, refused-action descriptions)."""
    rules, spoken, refused = classify_denials(final.denials, _covered_globs(final.agent))
    if rules:
        return Needs("permission", "; ".join(spoken), rules, refused), []
    if final.waiting:
        return Needs("question", clean_text(final.text, 300) or "it is waiting for your input"), refused
    if final.ok:
        q = question_text(final.text)
        if q:
            return Needs("question", q), refused
    return None, refused


@dataclass
class StreamRun:
    returncode: int
    stderr: str = ""
    stdout_tail: str = ""
    timed_out: bool = False
    cancelled: bool = False


def run_streaming(argv, *, cwd: str, timeout: float, env: dict | None, cancel: threading.Event,
                  on_line: Callable[[str], None], stall_s: float = 0.0,
                  on_stall: Callable[[float], None] | None = None, poll: float = 0.2) -> StreamRun:
    """Run ``argv`` (no shell, scrubbed env) and hand each output line to ``on_line`` WHILE it runs.

    Output goes to temp files (never a pipe a grandchild could block); on timeout or cancel the whole process
    tree is killed. ``on_stall`` fires once per silence of ``stall_s`` seconds.
    """
    out_fd, out_path = tempfile.mkstemp(prefix="flexie_agent_out_")
    err_fd, err_path = tempfile.mkstemp(prefix="flexie_agent_err_")
    out_w, err_w = os.fdopen(out_fd, "wb"), os.fdopen(err_fd, "wb")
    reader = None
    timed_out = cancelled = False
    rc = -1
    try:
        proc = spawn_tracked(argv, cwd=cwd, env=env, stdout=out_w, stderr=err_w)
        reader = open(out_path, "rb")  # noqa: SIM115 - closed in the finally below
        buf = b""
        last_out = time.monotonic()
        stalled = False
        deadline = last_out + max(0.1, float(timeout))

        def drain():
            nonlocal buf, last_out, stalled
            chunk = reader.read()
            if not chunk:
                return
            last_out, stalled = time.monotonic(), False
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line.strip():
                    on_line(line.decode("utf-8", "replace").rstrip("\r"))

        try:
            while True:
                drain()
                try:
                    proc.wait(timeout=poll)
                    break
                except subprocess.TimeoutExpired:
                    pass
                now = time.monotonic()
                if cancel.is_set():
                    cancelled = True
                    break
                if now >= deadline:
                    timed_out = True
                    break
                if stall_s and on_stall is not None and not stalled and now - last_out >= stall_s:
                    stalled = True
                    on_stall(now - last_out)
            if timed_out or cancelled:
                kill_process_tree(proc.pid)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(Exception):
                        proc.kill()
            drain()
            if buf.strip():
                on_line(buf.decode("utf-8", "replace").rstrip("\r"))
        finally:
            release_tracked(proc)
        rc = proc.returncode if proc.returncode is not None else -1
    finally:
        for f in (out_w, err_w, reader):
            if f is not None:
                with contextlib.suppress(Exception):
                    f.close()
        tail = err = ""
        with contextlib.suppress(OSError):
            with open(out_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 4000))
                tail = f.read().decode("utf-8", "replace")
            with open(err_path, "rb") as f:
                err = f.read()[-4000:].decode("utf-8", "replace")
        for path in (out_path, err_path):
            with contextlib.suppress(OSError):
                os.unlink(path)
    return StreamRun(rc, err, tail, timed_out, cancelled)


# ====================================================================== opening results
def ide_command() -> str | None:
    """The IDE launcher to open projects with: FLEXIE_IDE_CMD, Antigravity IDE, then VS Code."""
    override = os.getenv("FLEXIE_IDE_CMD", "").strip()
    if override:
        return shutil.which(override) or (override if os.path.exists(override) else None)
    for name in ("antigravity-ide", "antigravity", "code"):
        found = shutil.which(name)
        if found:
            return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for rel in (("Programs", "Antigravity IDE", "Antigravity IDE.exe"), ("Programs", "Antigravity", "Antigravity.exe")):
            cand = os.path.join(local, *rel)
            if os.path.exists(cand):
                return cand
    return None


def open_in_ide(path: str) -> str | None:
    """Open a folder in the IDE (no shell). Returns the IDE's name, or None if only Explorer was used."""
    cmd = ide_command()
    if cmd and not (cmd.lower().endswith((".cmd", ".bat")) and _CMD_META.search(path)):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            subprocess.Popen([cmd, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags)
            return os.path.splitext(os.path.basename(cmd))[0]
        except OSError as e:
            logger.debug("IDE launch failed: %s", e)
    if hasattr(os, "startfile"):
        with contextlib.suppress(OSError):
            os.startfile(path)  # noqa: S606 - our own folder, Explorer
    return None


def open_results(folder: str, opener_ide: Callable[[str], str | None] = open_in_ide,
                 opener_url: Callable[[str], bool] | None = None) -> list[str]:
    """Open what the agent produced: index.html in the browser (if any) and the folder in the IDE."""
    opened: list[str] = []
    index = os.path.join(folder, "index.html")
    if os.path.isfile(index):
        if opener_url is None:
            from utils.helpers import open_url_in_chrome as opener_url
        with contextlib.suppress(Exception):
            if opener_url("file:///" + index.replace("\\", "/")):
                opened.append("index.html in your browser")
    with contextlib.suppress(Exception):
        ide = opener_ide(folder)
        opened.append(f"the project folder in {ide}" if ide else "the project folder")
    return opened


def assist_in_ide(folder: str, prompt: str, copy: Callable[[str], None] | None = None) -> bool:
    """Fallback when no headless CLI exists: open the project in the IDE and put the prompt on the clipboard.

    The IDE's own command line cannot send a prompt to its agent panel, and typing keystrokes into whatever
    window has focus could paste the prompt into the wrong app, so the final paste stays with the user.
    """
    try:
        if copy is None:
            import pyperclip
            copy = pyperclip.copy
        copy(FRAME.format(task=clean_text(prompt, 2000), prefs=_style_hint(prompt)))
    except Exception as e:  # noqa: BLE001
        logger.debug("clipboard unavailable: %s", e)
        return False
    return open_in_ide(folder) is not None


# ====================================================================== running what the agent built
_README_RUN = re.compile(r"(?:python3?|py)\s+[\"']?([^\s\"'`]+\.py)[\"']?", re.IGNORECASE)
_ENTRY_NAMES = ("main.py", "app.py", "run.py", "game.py", "play.py", "snake.py")
_MISSING_MODULE = re.compile(r"No module named ['\"]?([\w.\-]+)")


def _inside(folder: str, name: str) -> bool:
    root, path = os.path.abspath(folder), os.path.abspath(os.path.join(folder, name))
    try:
        return os.path.commonpath([root, path]) == root and os.path.isfile(path)
    except ValueError:                                       # different drives
        return False


def _read(path: str, limit: int = 20000) -> str:
    with contextlib.suppress(OSError):
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    return ""


def find_entry(folder: str) -> dict | None:
    """How to run a project an agent built: {"kind": "html" | "python" | "npm", "file": name} or None.

    The README the agent wrote usually says ("python snake_game.py"), so that is trusted first, but only if the
    file really is inside the project folder (a README must not be able to point at ``python ../../x.py``).
    """
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    lower = {n.lower(): n for n in names}
    if "index.html" in lower:
        return {"kind": "html", "file": lower["index.html"]}
    readme = next((n for n in names if n.lower().startswith("readme")), None)
    if readme:
        for m in _README_RUN.finditer(_read(os.path.join(folder, readme))):
            if _inside(folder, m.group(1)):
                return {"kind": "python", "file": m.group(1)}
    for n in _ENTRY_NAMES:
        if n in lower and _inside(folder, lower[n]):
            return {"kind": "python", "file": lower[n]}
    pys = [n for n in names if n.lower().endswith(".py") and not n.lower().startswith(("test_", "conftest"))
           and _inside(folder, n)]
    mains = [n for n in pys if "__main__" in _read(os.path.join(folder, n))]
    if len(mains) == 1 or (not mains and len(pys) == 1):
        return {"kind": "python", "file": (mains or pys)[0]}
    if "package.json" in lower:
        data = _loads(_read(os.path.join(folder, lower["package.json"])))
        if isinstance(data, dict) and isinstance(data.get("scripts"), dict) and "start" in data["scripts"]:
            return {"kind": "npm", "file": lower["package.json"]}
    return None


def launch_python(folder: str, file: str, *, wait_s: float = 3.0, popen: Callable = subprocess.Popen,
                  which: Callable[[str], str | None] = shutil.which) -> tuple[str, str]:
    """Start ``python <file>`` in ``folder`` (no shell, scrubbed environment) and report how it went.

    Returns ("running" | "exited" | "error", detail). Code written by an AI agent must not see Flexie's API keys, so
    it gets the same scrubbed environment as the agent itself. It is watched for a few seconds so an instant crash
    (a missing package, a syntax error) is reported instead of silently doing nothing.
    """
    if not _inside(folder, file):
        return "error", "that file is not inside the project folder"
    py = which("python") or which("py") or (sys.executable if not getattr(sys, "frozen", False) else None)
    if not py:
        return "error", "Python was not found on this machine"
    fd, err_path = tempfile.mkstemp(prefix="flexie_run_", suffix=".err")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        with os.fdopen(fd, "wb") as err:
            proc = popen([py, file], cwd=folder, env=scrubbed_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=err, creationflags=flags)
        # AI-written code: put it in a capped Job Object (memory, process count, killed when Flexie exits).
        # core/security/sandbox.py; a no-op off Windows, with FLEXIE_SANDBOX=0, or for a fake popen.
        with contextlib.suppress(Exception):
            from core.security import sandbox as _sandbox
            if _sandbox.contain(proc):
                with contextlib.suppress(Exception):
                    from core.security import audit_log
                    audit_log.record("sandbox.run", source="agent", result="started", detail=f"python {file}",
                                     cwd=folder, contained=True)
        deadline = time.monotonic() + wait_s
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        rc = proc.poll()
        if rc is None:
            return "running", ""
        tail = _read(err_path, 4000).strip().splitlines()
        detail = clean_text(tail[-1] if tail else f"exit code {rc}", 200)
        return ("exited", "") if rc == 0 else ("error", detail)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(err_path)


# ====================================================================== runs
class ActiveRunError(RuntimeError):
    """A coding agent is already working; only one runs at a time."""


@dataclass
class AgentRun:
    id: str
    agent_key: str
    label: str
    task: str
    cwd: str
    status: str = "running"          # running | needs_input | done | failed | cancelled | timeout
    title: str = ""                  # proper name for speech / folder (core/agent_brief.py); "" = first words of task
    started: float = field(default_factory=time.time)
    finished: float | None = None
    summary: str = ""
    error: str = ""
    files: int = 0
    meta: dict = field(default_factory=dict)
    # ---- monitoring
    activity: str = "starting"
    tool_calls: int = 0
    session_id: str = ""
    resumes: int = 0
    pauses: int = 0                  # how many times it paused for the user (lets a stale timer be recognised)
    needs: Needs | None = None
    notes: list = field(default_factory=list)
    extra_allowed: list = field(default_factory=list)
    last_event: float = field(default_factory=time.monotonic)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    on_done: Callable | None = field(default=None, repr=False)
    on_event: Callable | None = field(default=None, repr=False)
    queued_followup: tuple | None = field(default=None, repr=False)    # (agent key, instruction) to send when it finishes
    _final: Final | None = field(default=None, repr=False)

    @property
    def active(self) -> bool:
        return self.status in ("running", "needs_input")


_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".claude"}


def _count_files(folder: str) -> int:
    n = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in _SKIP]
        n += sum(1 for f in files if not (root == folder and f == "opencode.json"))   # our own policy file
    return n


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(s) > 32:
        s = s[:32].rsplit("-", 1)[0]                      # cut at a word boundary, not mid-word
    return s.strip("-") or "task"


class CodingAgentManager:
    """Starts coding-agent runs in the background, monitors them, and resumes them with the user's answers."""

    _instance: CodingAgentManager | None = None
    _instance_lock = threading.Lock()
    PROGRESS_EVERY = 2.0              # seconds between progress events

    def __init__(self, root: str | None = None, which: Callable[[str], str | None] = shutil.which,
                 runner: Callable = run_streaming):
        self._root_override = root
        self._which = which
        self._runner = runner
        self._runs: dict[str, AgentRun] = {}
        self._lock = threading.Lock()
        self._tracker = ProcessTracker()
        # Makes "paused -> running / done / cancelled" atomic: the user's answer, a cancel and the expiry timer
        # can all arrive at once, and exactly one of them may win (otherwise on_done fires twice).
        self._state_lock = threading.Lock()
        # Runs are remembered across a restart (a restart used to wipe them: "what about the food app?" then started a NEW build).
        # Tests that use the default folder never touch the real store.
        self._persist = self._root_override is not None or "PYTEST_CURRENT_TEST" not in os.environ
        self._load()

    # ---- persistence: a small JSON file in the agent projects folder
    STORE_NAME = ".flexie_runs.json"
    KEEP_RUNS = 25

    def _store_path(self) -> str:
        return os.path.join(self.root, self.STORE_NAME)

    def _save(self) -> None:
        if not self._persist:
            return
        try:
            with self._lock:
                runs = sorted(self._runs.values(), key=lambda r: r.started)[-self.KEEP_RUNS:]
                data = [{
                    "id": r.id, "agent_key": r.agent_key, "label": r.label, "task": r.task, "title": r.title, "cwd": r.cwd, "status": r.status,
                    "started": r.started, "finished": r.finished, "summary": r.summary, "error": r.error, "files": r.files,
                    "activity": r.activity, "tool_calls": r.tool_calls, "session_id": r.session_id, "resumes": r.resumes,
                    "pauses": r.pauses, "notes": list(r.notes), "extra_allowed": list(r.extra_allowed),
                    "needs": ({"kind": r.needs.kind, "text": r.needs.text, "rules": list(r.needs.rules), "refused": list(r.needs.refused)}
                              if r.needs else None),
                } for r in runs]
            os.makedirs(self.root, exist_ok=True)
            path = self._store_path()
            tmp = path + ".tmp"
            for attempt in range(4):                       # a locked file (antivirus / indexer) is retried, never fatal
                try:
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=1)
                    os.replace(tmp, path)
                    return
                except OSError:
                    time.sleep(0.4 * (attempt + 1))
        except Exception as e:  # noqa: BLE001
            logger.debug("could not save coding-agent runs: %s", e)

    def _load(self) -> None:
        """Bring back the runs of an earlier session. One that was still working when Flexie quit is marked 'interrupted'
        (its process is gone) but keeps its project folder and session id, so 'continue' can resume it."""
        if not self._persist:
            return
        try:
            with open(self._store_path(), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        for r in data if isinstance(data, list) else []:
            try:
                needs = r.get("needs")
                run = AgentRun(str(r["id"]), str(r["agent_key"]), str(r.get("label", r["agent_key"])), str(r.get("task", "")),
                               str(r.get("cwd", "")), status=str(r.get("status", "done")), title=str(r.get("title", "")),
                               started=float(r.get("started") or 0),
                               finished=r.get("finished"), summary=str(r.get("summary", "")), error=str(r.get("error", "")),
                               files=int(r.get("files") or 0), activity=str(r.get("activity", "")), tool_calls=int(r.get("tool_calls") or 0),
                               session_id=str(r.get("session_id", "")), resumes=int(r.get("resumes") or 0), pauses=int(r.get("pauses") or 0),
                               notes=list(r.get("notes") or []), extra_allowed=list(r.get("extra_allowed") or []),
                               needs=Needs(str(needs["kind"]), str(needs["text"]), list(needs.get("rules") or []),
                                           list(needs.get("refused") or [])) if isinstance(needs, dict) else None)
            except (KeyError, TypeError, ValueError):
                continue
            if run.status in ("running", "needs_input", "finishing"):
                run.status = "interrupted"
                run.error = "Flexie was closed while it was working"
                run.finished = run.finished or time.time()
            if run.cwd and os.path.isdir(run.cwd):
                run.files = _count_files(run.cwd)
            self._runs[run.id] = run

    @classmethod
    def get_instance(cls) -> CodingAgentManager:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
                atexit.register(cls._instance.shutdown)
            return cls._instance

    def shutdown(self) -> None:
        """Stop every running agent and its child processes.

        Flexie quits with ``os._exit`` on "bye", which skips atexit, so the exit handler calls this explicitly
        as well; otherwise a headless agent keeps running (and spending money) after Flexie is gone.
        """
        with self._lock:
            running = [r for r in self._runs.values() if r.active]
        for run in running:
            run.cancel_event.set()
            with contextlib.suppress(Exception):
                self._tracker.kill_all(run.id)
        self._save()

    # ---- discovery
    @property
    def root(self) -> str:
        return self._root_override or os.getenv("FLEXIE_CODING_AGENT_ROOT") or data_file(os.path.join("workspace", "agent_projects"))

    def available(self) -> dict[str, str]:
        """key -> executable for every supported agent that is installed (FLEXIE_<KEY>_CLI overrides PATH)."""
        found: dict[str, str] = {}
        for key, spec in SPECS.items():
            override = os.getenv(f"FLEXIE_{key.upper()}_CLI", "").strip()
            path = (self._which(override) or (override if os.path.exists(override) else None)) if override else None
            if path is None:
                if spec.resolver is not None:
                    path = spec.resolver(self._which)
                else:
                    path = next((p for p in (self._which(n) for n in spec.exe_names) if p), None)
            if path:
                found[key] = path
        return found

    def diagnose(self, key: str) -> str | None:
        """Why an agent that LOOKS installed cannot run (e.g. OpenCode's npm postinstall step never ran)."""
        spec = SPECS.get(key)
        if spec is None or key in self.available():
            return None
        if spec.resolver is not None and any(self._which(n) for n in spec.exe_names):
            return (f"{spec.label} is installed but its install is incomplete (its npm postinstall step did not run). "
                    "Run 'node postinstall.mjs' inside its npm package folder, or reinstall it without --ignore-scripts.")
        return None

    def preferred(self, available: dict[str, str] | None = None) -> list[str]:
        have = available if available is not None else self.available()
        return [k for k in PREFERENCE if k in have]

    # ---- lookup
    def get(self, run_id: str | None) -> AgentRun | None:
        return self._runs.get(run_id) if run_id else None

    def latest(self) -> AgentRun | None:
        with self._lock:
            return max(self._runs.values(), key=lambda r: r.started, default=None)

    def active_run(self) -> AgentRun | None:
        with self._lock:
            return next((r for r in self._runs.values() if r.active), None)

    def new_project_dir(self, task: str) -> str:
        folder = os.path.join(self.root, f"{_slug(short_title(task))}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.makedirs(folder, exist_ok=True)
        return folder

    # ---- starting / resuming
    def start(self, agent_key: str, task: str, on_done: Callable[[AgentRun], None] | None = None,
              on_event: Callable | None = None, level: str | None = None, timeout_s: float | None = None,
              budget: float | None = None, *, folder: str | None = None, resume_session: str | None = None,
              reply: str | None = None, extra_allowed: tuple[str, ...] | list[str] = (), title: str = "") -> AgentRun:
        """Start a run in a NEW project folder, or (``folder``) keep working in an existing one."""
        spec = SPECS.get(agent_key)
        exe = self.available().get(agent_key)
        if spec is None or exe is None:
            raise FileNotFoundError(f"{agent_key} is not installed")
        if folder is not None:
            root, target = os.path.abspath(self.root), os.path.abspath(folder)
            if os.path.commonpath([root, target]) != root or not os.path.isdir(target):
                raise ValueError("a follow-up must stay inside the agent projects folder")
        with self._lock:
            if any(r.active for r in self._runs.values()):
                raise ActiveRunError("a coding agent is already working")
            folder = folder or self.new_project_dir(title or task)
            run = AgentRun(uuid.uuid4().hex[:8], agent_key, spec.label, task, folder, title=title,
                           on_done=on_done, on_event=on_event)
            run.session_id = resume_session or ""
            run.extra_allowed = list(extra_allowed)
            self._runs[run.id] = run
        self._save()
        run.meta["exe"] = exe
        run.meta["level"] = level or autonomy()
        run.meta["timeout"] = int(timeout_s if timeout_s is not None else env_float("FLEXIE_CODING_AGENT_TIMEOUT", 900.0))
        run.meta["budget"] = budget if budget is not None else env_float("FLEXIE_CODING_AGENT_BUDGET_USD", 2.0)
        argv = build_argv(agent_key, exe, task, run.meta["level"], run.meta["timeout"], run.meta["budget"],
                          resume_id=resume_session, extra_allowed=tuple(extra_allowed), reply=reply)
        self._launch(run, argv)
        return run

    def follow_up(self, prev: AgentRun, agent_key: str, text: str, on_done: Callable | None = None,
                  on_event: Callable | None = None) -> AgentRun:
        """Send more work to the SAME project folder. The same agent resumes its own session (it remembers what
        it did); a different agent is told what the project is and what to do now."""
        if agent_key == prev.agent_key and prev.session_id:
            return self.start(agent_key, prev.task, on_done, on_event, folder=prev.cwd, resume_session=prev.session_id,
                              reply=text, extra_allowed=prev.extra_allowed, title=prev.title)
        reply = f"The project in this folder was started with this task: {prev.task}. Now do this: {text}"
        return self.start(agent_key, prev.task, on_done, on_event, folder=prev.cwd, reply=reply,
                          extra_allowed=prev.extra_allowed, title=prev.title)

    def resume(self, run: AgentRun, reply: str, approve: list[str] | None = None) -> None:
        """Continue a paused run: send the user's ``reply`` (and any approved allow-rules) into the same session."""
        with self._state_lock:                       # claim the paused run: only one of answer/cancel/expiry wins
            if run.status != "needs_input" or not run.session_id:
                raise ActiveRunError("that run is not waiting for an answer")
            if approve:
                run.extra_allowed = list(dict.fromkeys([*run.extra_allowed, *approve]))
            run.resumes += 1
            run.status, run.needs = "running", None
            run.activity = "continuing"
        argv = build_argv(run.agent_key, run.meta["exe"], run.task, run.meta["level"], run.meta["timeout"],
                          run.meta["budget"], resume_id=run.session_id, extra_allowed=tuple(run.extra_allowed), reply=reply)
        self._launch(run, argv)

    def abandon(self, run: AgentRun) -> None:
        """The user is done with a paused run (or never answered): wrap it up with what it already produced."""
        with self._state_lock:
            if run.status != "needs_input":
                return                               # someone else (answer / cancel / timer) already took it
            run.status = "finishing"
        self._conclude(run, run._final, StreamRun(0), timeout=run.meta.get("timeout", 0), allow_needs=False,
                       wrapped_up=True)

    def cancel(self, run_id: str | None = None) -> bool:
        run = self.get(run_id) if run_id else self.active_run()
        if run is None or not run.active:
            return False
        run.queued_followup = None                   # cancelling also drops an update that was waiting to be sent
        with self._state_lock:
            paused = run.status == "needs_input"
            if paused:                               # no process is running: conclude it right here
                run.status, run.needs = "cancelled", None
        if paused:
            self._complete(run)
        elif run.active:
            run.cancel_event.set()
        else:
            return False                             # it finished between the check above and now
        return True

    # ---- the worker
    def _prepare(self, run: AgentRun) -> None:
        """Per-agent setup before every launch. OpenCode needs its permission policy in the project folder."""
        if run.agent_key == "opencode" and run.meta.get("level") != AUTONOMY_FULL:
            path = os.path.join(run.cwd, "opencode.json")
            with contextlib.suppress(OSError):
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)      # a previous launch left it read-only
            with open(path, "w", encoding="utf-8") as f:
                json.dump(opencode_config(run.extra_allowed), f, indent=2)
            with contextlib.suppress(OSError):
                os.chmod(path, stat.S_IREAD)                      # raises the bar for an agent editing its own policy

    def _launch(self, run: AgentRun, argv: list[str]) -> None:
        extra = {k: os.environ[k] for k in SPECS[run.agent_key].env_passthrough if k in os.environ}
        self._prepare(run)
        run.cancel_event.clear()
        threading.Thread(target=self._work, args=(run, argv, extra), daemon=True, name=f"coding-agent-{run.id}").start()

    def _emit(self, run: AgentRun, kind: str, **payload) -> None:
        if run.on_event is not None:
            try:
                run.on_event(run, kind, **payload)
            except Exception as e:  # noqa: BLE001
                logger.warning("coding agent event callback failed (%s): %s", kind, e)

    def _work(self, run: AgentRun, argv: list[str], extra_env: dict[str, str]) -> None:
        state = StreamState()
        feeder = _FEEDERS[run.agent_key]
        timeout = run.meta["timeout"]
        stall_s = env_float("FLEXIE_CODING_AGENT_STALL_SECONDS", 120.0)
        last_emit = [0.0]

        def on_line(line: str) -> None:
            ev = _loads(line)
            if not isinstance(ev, dict):
                return
            feeder(state, ev)
            run.activity, run.tool_calls, run.last_event = state.activity, state.tool_calls, state.last_event
            if state.session_id:
                run.session_id = state.session_id
            now = time.monotonic()
            if now - last_emit[0] >= self.PROGRESS_EVERY:
                last_emit[0] = now
                run.files = _count_files(run.cwd)
                self._emit(run, "progress")

        def on_stall(silent_for: float) -> None:
            self._emit(run, "stalled", seconds=silent_for)

        try:
            with job_context(run.id, self._tracker, run.cancel_event):
                res = self._runner(argv, cwd=run.cwd, timeout=timeout + 15, env=scrubbed_env(extra_env),
                                   cancel=run.cancel_event, on_line=on_line, stall_s=stall_s, on_stall=on_stall)
            final = interpret(run.agent_key, state, res.stdout_tail, res.returncode)
        except Exception as e:  # noqa: BLE001
            logger.warning("coding agent run failed: %s", e)
            res, final = StreamRun(-1), Final(False, "", {}, run.session_id, [])
            run.error = clean_text(e, 300)
            self._conclude(run, final, res, timeout=timeout, allow_needs=False, failed=True)
            return
        self._conclude(run, final, res, timeout=timeout)

    def _conclude(self, run: AgentRun, final: Final | None, res: StreamRun, *, timeout: int,
                  allow_needs: bool = True, failed: bool = False, wrapped_up: bool = False) -> None:
        """Process finished (or the user wrapped a paused run up): pause for the user, or settle the final status."""
        final = final or Final(True, run.summary, {}, run.session_id, [])
        run._final = final
        run.session_id = final.session_id or run.session_id
        run.meta.update({k: v for k, v in (final.meta or {}).items() if v is not None})
        run.summary = clean_text(final.text)
        if not failed and allow_needs and not res.cancelled and not res.timed_out and run.resumes < MAX_RESUMES \
                and run.session_id:
            needs, refused = detect_needs(final)
            run.notes = list(dict.fromkeys([*run.notes, *[f"it also tried to {r}, which I can't approve by voice" for r in refused]]))
            if needs is not None:
                run.status, run.needs = "needs_input", needs
                run.pauses += 1
                run.files = _count_files(run.cwd)
                self._emit(run, "needs_input", needs=needs)
                self._save()
                return
        elif not failed:
            _, refused = detect_needs(final)
            run.notes = list(dict.fromkeys([*run.notes, *[f"it also tried to {r}, which I can't approve by voice" for r in refused]]))
        if run.resumes >= MAX_RESUMES and allow_needs and run._final is not None and detect_needs(final)[0] is not None:
            run.notes.append("it kept asking, so I stopped the conversation here")
        if failed:
            run.status = "failed"
        elif res.cancelled:
            run.status = "cancelled"
        elif res.timed_out:
            run.status, run.error = "timeout", f"no answer after {human_duration(timeout)}"
        elif res.returncode == 0 and (final.ok or wrapped_up):
            run.status = "done"
            if wrapped_up and not final.ok:
                run.notes.append("you wrapped it up before it had finished")
        else:
            run.status = "failed"
            run.error = clean_text(res.stderr or final.text or f"exit code {res.returncode}", 300)
        self._complete(run)

    def _complete(self, run: AgentRun) -> None:
        run.needs = None
        run.files = _count_files(run.cwd)
        run.finished = time.time()
        self._save()
        if run.on_done is not None:
            try:
                run.on_done(run)
            except Exception as e:  # noqa: BLE001
                logger.warning("coding agent completion callback failed: %s", e)
