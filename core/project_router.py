"""Project requests are understood by the LLM, not by keywords.

Keyword rules got real requests wrong: "...use open code for this project" matched "open the project" and opened an
old build; "opencode use that to build the project" went to OpenCode word for word and made a folder called
"use-that-to-build-the-project"; "create a news project..." became a follow-up to an unrelated run.

For any command that is about a software project, ONE model call decides what the user means, with the recent
conversation and Flexie's own projects as context:

    new_build         start a new project (by OpenCode / Claude Code / Antigravity, or Flexie itself)
    open_project      open or run a project that already exists
    project_status    how is the build / coding agent doing
    continue_project  more work on the project in progress ("add a login page to it")
    not_project       anything else: normal routing

and writes a proper product name and a self-contained description of what to build ("that" resolved from the
conversation). Without a model, a few safe rules apply instead and anything unclear is asked, never guessed.
"""
from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger("Flexie.ProjectRouter")

ACTIONS = ("new_build", "open_project", "project_status", "continue_project", "not_project")
AGENTS = ("opencode", "claude", "antigravity", "flexie", "any")

_AGENT_WORDS = r"(?:open\s*code|claude\s*code|antigravity|coding\s+agent|agy)"
_THING = (r"(?:project|app|application|apps|website|web\s*site|site|web\s*app|game|dashboard|api|backend|frontend|"
          r"clone|portal|platform|bot|chatbot|extension|server|tool|software|program|landing\s+page|saas|system)")
_MAKE = r"(?:build|create|make|develop|code|write|generate|design|start|set\s+up|setup|scaffold)"
_LOOKS = re.compile(
    rf"\b{_AGENT_WORDS}\b"
    rf"|\b{_MAKE}\b[\w\s,'-]{{0,80}}\b{_THING}\b"
    rf"|\b(?:the|my|this|that|your|last|previous|current)\s+(?:project|build|app)\b"
    rf"|\b{_THING}\s+(?:just\s+)?like\s+\w+"
    rf"|\bbuild\b",
    re.IGNORECASE)
# Clearly not about software, even with a matching word ("make a note", "create a reminder", "open the app store")
_NOT = re.compile(
    r"^\s*(?:please\s+)?(?:make|create|write|set|add|start)\s+(?:a\s+|an\s+|the\s+|my\s+)?"
    r"(?:note|reminder|alarm|timer|todo|to-do|list|playlist|folder|file|document|doc|email|mail|message|event|"
    r"meeting|calendar|backup|screenshot|routine|pdf|copy|shortcut|call|coffee|tea|sound|noise)\b"
    r"|\b(?:app\s+store|play\s+store|microsoft\s+store)\b"
    r"|^\s*(?:open|launch|start|close|quit|kill)\s+(?!the\s+(?:project|build|app\b))[\w.]+(?:\s+[\w.]+)?\s*$",
    re.IGNORECASE)

SYSTEM = """You route a voice assistant's command about software projects. The assistant (Flexie) can build projects
itself or hand them to a coding agent: OpenCode, Claude Code or Antigravity. Speech recognition may garble words
("open code" = OpenCode, "lakshmi"/"flexi" at the start = the assistant's name Flexie, ignore it).

Decide what the user wants and reply with ONE JSON object only:
{"action": "...", "agent": "...", "title": "...", "what": "...", "project": "..."}

action:
- "new_build": they want a NEW project/app/website made (even if they name a coding agent to do it).
- "open_project": open, run or show a project that ALREADY exists (one from the context).
- "project_status": how is the build / the coding agent / OpenCode doing.
- "continue_project": more work on the project in progress (fix it, add a page to it, continue it).
- "not_project": not about building software at all.
agent: "opencode", "claude", "antigravity" if they named one (OpenCode = "open code"); "flexie" ONLY if they
explicitly said the assistant should build it itself ("you build it", "do it yourself", "without a coding agent");
otherwise "any" (the assistant will then offer the choice).
title: for new_build, the product's proper name, 2 to 6 words, Title Case, no verbs (e.g. "Zomato-Style Food Delivery
App", "News Q&A Chat App"). Never a sentence fragment like "Use That To Build".
what: for new_build, a clear self-contained description of what to build, fixing misheard words and replacing
"that"/"it"/"this" with what the conversation says it refers to. Empty string if it is still unknown what to build.
project: for open_project or continue_project, the title of the project from the context they mean, else "".
"""


def looks_like_project(text: str) -> bool:
    """Cheap pre-check: only these commands pay for the model call."""
    t = (text or "").strip()
    if len(t) < 6 or _NOT.search(t):
        return False
    return bool(_LOOKS.search(t))


def _parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("action") not in ACTIONS:
        return None
    data["agent"] = data.get("agent") if data.get("agent") in AGENTS else "any"
    for k in ("title", "what", "project"):
        data[k] = " ".join(str(data.get(k) or "").split())
    return data


_VAGUE = re.compile(r"^(?:\b(?:use|using|with|to|build|make|create|do|the|a|an|it|that|this|those|these|project|app|"
                    r"one|same|thing|stuff|please|for|me|now|again|just|so|then|and|of|code|open|opencode)\b[\s,]*)*$",
                    re.IGNORECASE)


def is_vague(what: str) -> bool:
    """'use that to build the project' says nothing about WHAT to build."""
    return not (what or "").strip() or bool(_VAGUE.match(what.strip(" .,!?")))


def good_title(title: str) -> str:
    """A product name, or '' when the model's title is a fragment of the sentence."""
    from core.agent_brief import clean_title
    t = clean_title(title)
    words = t.split()
    if not (2 <= len(words) <= 7) or is_vague(t) or re.match(r"(?i)^(?:use|build|make|create|please|i|can|it|that)\b", t):
        return ""
    return " ".join(w if (w.isupper() or not w[:1].isalpha()) else w[:1].upper() + w[1:] for w in words)


_DOMAIN = ("food", "delivery", "restaurant", "recipe", "grocery", "news", "chat", "messaging", "todo", "task", "notes",
           "weather", "blog", "shop", "store", "ecommerce", "e-commerce", "quiz", "portfolio", "calculator", "music",
           "movie", "booking", "hotel", "travel", "fitness", "workout", "expense", "budget", "finance", "school",
           "student", "library", "hospital", "clinic", "inventory", "crm", "social", "dating", "job", "resume",
           "invoice", "attendance", "parking", "ride", "taxi", "pet", "event", "ticket", "voting", "poll", "survey",
           "snake", "chess", "tetris", "pong", "game", "dashboard", "analytics", "landing", "q&a", "question", "gpt",
           "ai", "assistant", "translator", "timer", "habit", "diary", "journal", "gallery", "photo", "video", "url",
           "shortener", "password", "file", "markdown", "kanban", "calendar", "map", "news-reader")
_KIND = (("website", "Website"), ("web site", "Website"), ("site", "Website"), ("game", "Game"), ("dashboard", "Dashboard"),
         ("api", "API"), ("bot", "Bot"), ("extension", "Extension"), ("tool", "Tool"), ("app", "App"),
         ("application", "App"))
_STOP_NAMES = {"a", "an", "the", "my", "your", "this", "that", "it", "project", "app", "one", "something"}


def fallback_title(task: str) -> str:
    """A proper name without a model: 'just like zomato ... food delivery' -> 'Zomato-Style Food Delivery App'."""
    low = (task or "").lower()
    parts = []
    m = re.search(r"\b(?:just\s+)?like\s+([a-z][\w.-]{2,20})\b|\b([a-z][\w.-]{2,20})\s+clone\b", low)
    if m:
        brand = (m.group(1) or m.group(2)).strip(".-")
        if brand not in _STOP_NAMES:
            parts.append(brand.capitalize() + "-Style")
    m = re.search(r"\b(?:named|called)\s+[\"']?([a-z][\w -]{1,24}?)[\"']?(?:\s+(?:its|it|that|which|for|with|and)\b|[,.]|$)", low)
    named = m.group(1).strip() if m else ""
    seen = []
    for w in re.findall(r"[a-z&-]+", low):
        if w in _DOMAIN and w not in seen and w not in ("game", "dashboard"):
            seen.append(w)
    parts += [("Q&A" if w in ("q&a", "question") else "AI" if w in ("ai", "gpt") else w.capitalize()) for w in seen[:2]]
    kind = next((k for word, k in _KIND if re.search(rf"\b{word}\b", low)), "App")
    if named and named not in _STOP_NAMES and len(named.split()) <= 3:
        parts = [named.title()] + [p for p in parts if p.lower() != named.lower()][:1]
    title = " ".join(dict.fromkeys(parts + [kind]))
    return title if len(title.split()) >= 2 else "New " + kind + " Project"


def context_text(orch) -> str:
    """What the model needs to resolve "that" and "the project": recent turns and Flexie's own projects."""
    parts = []
    try:
        hist = orch.get_conversation_history(current_query=getattr(orch, "_project_cmd", None), limit=6) \
            if hasattr(orch, "get_conversation_history") else []
        lines = []
        for h in hist or []:
            if isinstance(h, dict):
                lines.append(f"{h.get('role', '?')}: {str(h.get('content', ''))[:300]}")
            else:
                lines.append(str(h)[:300])
        if lines:
            parts.append("Recent conversation:\n" + "\n".join(lines[-6:]))
    except Exception as e:  # noqa: BLE001
        logger.debug("context: history unavailable: %s", e)
    try:
        from core import coding_agents as ca
        run = ca.CodingAgentManager.get_instance().latest()
        if run is not None:
            parts.append(f"Latest coding-agent run: '{ca.run_title(run)}' by {run.label}, status {run.status}.")
    except Exception as e:  # noqa: BLE001
        logger.debug("context: agent run unavailable: %s", e)
    try:
        from core.dashboard_data import builds
        names = [f"'{b['title']}' ({b['status']})" for b in builds().get("items", [])[:5]]
        if names:
            parts.append("Existing projects, newest first: " + ", ".join(names) + ".")
    except Exception as e:  # noqa: BLE001
        logger.debug("context: builds unavailable: %s", e)
    return "\n".join(parts)


def classify(brain, text: str, context: str = "") -> dict | None:
    """The model's decision, or None (no model, failure, nonsense)."""
    if brain is None or not hasattr(brain, "ask"):
        return None
    prompt = (f"{context}\n\n" if context else "") + f"Command: {text}"
    try:
        reply = brain.ask(prompt, system_override=SYSTEM, use_rag=False, max_tokens=500, expect_json=True,
                          validate=lambda t: _parse(t) is not None, allow_search=False)
    except TypeError:
        try:
            reply = brain.ask(prompt, system_override=SYSTEM, use_rag=False)
        except Exception as e:  # noqa: BLE001
            logger.info("project router: model call failed: %s", e)
            return None
    except Exception as e:  # noqa: BLE001
        logger.info("project router: model call failed: %s", e)
        return None
    return _parse(reply if isinstance(reply, str) else "")


def fallback(text: str) -> dict:
    """No model: only what the words make certain. A named coding agent with build words is a new build."""
    from core.handlers.coding_agent import explicit_agent, extract_task
    agent = explicit_agent(text)
    if agent and re.search(rf"\b{_MAKE}\b", text, re.IGNORECASE):
        what = extract_task(text)
        what = re.sub(rf"\b(?:use|using|with|via|by)\s+(?:the\s+)?{_AGENT_WORDS}\b(?:\s+(?:for|to)\b)?", " ", what,
                      flags=re.IGNORECASE)
        return {"action": "new_build", "agent": agent, "title": "", "what": " ".join(what.split()), "project": ""}
    return {"action": "not_project", "agent": "any", "title": "", "what": "", "project": ""}


def route(orch, text: str) -> bool:
    """True when the command was handled here (started, asked, opened, reported); False = route it normally."""
    if not looks_like_project(text):
        return False
    try:
        from core.handlers import coding_agent as cah
        if cah.has_pending(orch):
            return False                        # an open question (which agent? what to build?) gets the reply
    except Exception:  # noqa: BLE001
        pass
    orch._project_cmd = text
    decision = classify(getattr(orch, "brain", None), text, context_text(orch)) or fallback(text)
    logger.info("[PROJECT] %r -> %s", text[:120], {k: v[:80] if isinstance(v, str) else v for k, v in decision.items()})
    return act(orch, text, decision)


def act(orch, text: str, d: dict) -> bool:
    from core.handlers import coding_agent as cah
    action = d.get("action")
    if action == "not_project":
        return False
    if action == "new_build":
        named = cah.explicit_agent(text)
        agent = named or (d.get("agent") if d.get("agent") in ("opencode", "claude", "antigravity") else None)
        what = d.get("what") or ""
        if is_vague(what):
            who = cah._LABEL.get(agent, "I") if agent else "I"
            orch.speak(f"What should {who} build? Tell me in a sentence or two what the app should do.")
            cah._set_pending(orch, kind="clarify", task="", agent=agent, asked=1)
            return True
        title = good_title(d.get("title") or "")
        if agent:
            return cah.begin(orch, agent, what, title=title)
        if d.get("agent") == "flexie":
            from core.jobs.handler import handle_job_intent
            handle_job_intent(orch, "dev_build", what)
            return True
        orch._project_title_hint = title
        return cah.maybe_route_build(orch, what) or _flexie_builds(orch, what)
    if action == "open_project":
        from core.jobs.handler import handle_job_intent
        handle_job_intent(orch, "job_open", text)
        return True
    if action == "project_status":
        from core import coding_agents as ca
        run = ca.CodingAgentManager.get_instance().latest()
        if run is not None and (run.active or re.search(rf"\b{_AGENT_WORDS}\b", text, re.IGNORECASE)):
            orch.speak(cah.describe_run(run))
            return True
        from core.jobs.handler import handle_job_intent
        handle_job_intent(orch, "job_status", text)
        return True
    if action == "continue_project":
        from core import coding_agents as ca
        mgr = ca.CodingAgentManager.get_instance()
        run = mgr.latest()
        if run is not None:
            return bool(cah._follow_up(orch, mgr, run, text, cah._all_named(text)))
        return False
    return False


def _flexie_builds(orch, what: str) -> bool:
    from core.jobs.handler import handle_job_intent
    handle_job_intent(orch, "dev_build", what)
    return True
