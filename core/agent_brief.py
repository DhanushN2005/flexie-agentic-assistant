"""Turn a spoken build request into a proper brief before it goes to a coding agent (OpenCode, Claude Code...).

Voice requests are short, run-on and full of speech-recognition slips ("mutlit level scrren app"). Handing that text
over verbatim gave the agent nothing to plan with, and the task title was just the first seven words. One LLM call
here writes a clear title and a structured brief; the user's own words are always kept at the end so nothing they
asked for can be lost. Any failure (offline, bad JSON, a brief that drops the request) falls back to the raw text.
"""
from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger("Flexie.AgentBrief")

MAX_BRIEF_CHARS = 2600          # what build_argv passes on (clean_text caps the prompt there too)

SYSTEM = """You turn a user's spoken request into a clear brief for an autonomous coding agent.
The request came through speech recognition: fix obvious misheard words ("scrren" -> screen, "mutlit" -> multi).
Keep EXACTLY the user's intent. Do not add big features they did not ask for, do not change the app type.
Fill only the gaps a good engineer would fill: screens/pages, data, flow, and how to run it.

Reply with ONE JSON object and nothing else:
{"title": "...", "brief": "..."}

title: 3 to 6 words naming the product, Title Case, no verbs like "build" (e.g. "Zomato-Style Food Ordering App").
brief: plain text, at most 1800 characters, with these parts:
Goal: one or two sentences.
Screens / features: a numbered list covering everything the user asked for.
Data: what sample data to include (realistic, no real personal data, no paid APIs or keys).
Tech: the simplest stack that runs locally with one command; prefer what the user named.
Done when: 3-5 checks the agent must verify itself (it starts, each screen works, the main flow completes).
"""


def _parse(text: str) -> dict | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower())}


def _keeps_request(raw: str, brief: str) -> bool:
    """A brief that lost most of the user's content words is a rewrite, not an enhancement."""
    asked = _words(raw) - {"build", "make", "create", "with", "that", "this", "please", "proper", "include", "also"}
    if not asked:
        return True
    return len(asked & _words(brief)) / len(asked) >= 0.4


def clean_title(title: str) -> str:
    t = re.sub(r"[^\w\s&'+.-]", " ", title or "")
    t = re.sub(r"\s+", " ", t).strip(" .-")
    words = t.split()
    return " ".join(words[:7])


def enhance(brain, raw: str) -> tuple[str, str] | None:
    """(title, brief) for ``raw``, or None when no model answered usefully (callers then use the raw text)."""
    raw = " ".join((raw or "").split())
    if brain is None or not raw or not hasattr(brain, "ask"):
        return None
    try:
        reply = brain.ask(f"User's request: {raw}", system_override=SYSTEM, use_rag=False, max_tokens=900,
                          expect_json=True, validate=lambda t: _parse(t) is not None)
    except TypeError:                         # a brain without the newer keyword arguments
        try:
            reply = brain.ask(f"User's request: {raw}", system_override=SYSTEM, use_rag=False)
        except Exception as e:  # noqa: BLE001
            logger.info("brief: model call failed: %s", e)
            return None
    except Exception as e:  # noqa: BLE001
        logger.info("brief: model call failed: %s", e)
        return None
    data = _parse(reply if isinstance(reply, str) else "")
    if not data:
        logger.info("brief: no usable JSON from the model")
        return None
    title, brief = clean_title(str(data.get("title", ""))), str(data.get("brief", "")).strip()
    if len(title) < 3 or len(brief) < 80 or not _keeps_request(raw, brief):
        logger.info("brief: rejected (title=%r, %d chars)", title, len(brief))
        return None
    brief = brief[:1800].rstrip()
    full = f"{brief}\n\nThe user's own words (follow these if anything above disagrees): {raw}"
    return title, full[:MAX_BRIEF_CHARS]
