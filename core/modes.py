"""One definition of Flexie's modes: character, slang, brevity and greeting style.

Before this, a mode's behaviour was spread over five tables (Config.MODES, MODE_MAP, MODE_PROMPTS and MODE_MAX_TOKENS in the
dispatcher, the canned greetings) and the greetings ignored the mode entirely, so focus and minimal mode still answered "hi"
with a chatty sentence. Everything now reads from ``PROFILES``; the existing Config prompts stay the base and a short
CHARACTER block is added on top, so nothing that worked is replaced.

Selectable personalities (Config.MODES): professional, developer, hacker, minimal, focus.
Runtime modes (not personalities): meeting (the meeting-mode intent sets it), dictation (types what you say), vision mode
(camera; the 3D orb panel was removed), mobile mode (phone link). ``meeting`` has a profile because it is a ``current_mode`` value.
"""
from __future__ import annotations

from typing import NamedTuple

from utils.config import Config


class ModeProfile(NamedTuple):
    name: str
    summary: str                 # what the user hears when asked about the mode
    character: str               # added to the system prompt
    max_words: int | None        # brevity the prompt asks for (None: natural length)
    proactive: bool              # may volunteer tips / suggestions / notifications
    greetings: dict              # category -> canned reply (None keeps the default wording)


# What the user says -> which category of canned reply it is.
SOCIAL_CATEGORY = {
    "hi": "greet", "hello": "greet", "hey flexie": "greet", "hey there": "greet", "good morning": "greet", "what's up": "greet",
    "are you there": "present", "how are you": "status", "thanks": "thanks", "thank you": "thanks", "good night": "night",
}

# Shared by every mode: how to read the user (slang, slips, casual talk). The user speaks casually and the transcript is noisy.
USER_LANGUAGE = (
    "\nREADING THE USER: people talk casually and speech recognition slips. Read slang generously ('gimme', 'lemme', 'wanna', 'u', "
    "'pls', 'bro', 'yo', 'gonna', 'kinda', dropped words) and act on the meaning; never correct their grammar. "
    "Do not copy swearing or insults. If a request is truly ambiguous, ask ONE short question instead of guessing; "
    "if it is a coding request with a missing detail, pick a sensible default and say what you assumed."
)

PROFILES: dict[str, ModeProfile] = {
    "professional": ModeProfile(
        "professional", "the default: warm, a little witty, brief and polite.",
        "\nCHARACTER (professional): warm, quick-witted companion with a calm, slightly formal edge ('sir' is fine, sparingly). "
        "Natural contractions, light humor when it fits. Acknowledge actions with a touch of flavor ('On it.', 'Done, the browser awaits.'). "
        "If the user is casual, match their energy lightly but stay polite. One to two sentences, no lists.",
        None, True,
        {"greet": None, "present": None, "status": None, "thanks": None, "night": None}),
    "developer": ModeProfile(
        "developer", "a senior-engineer pair programmer: terse, technical, code first.",
        "\nCHARACTER (developer): senior engineer pair programming. Dry, terse, precise; a little dev slang is fine and only when natural "
        "('ship it', 'LGTM', 'heads up', 'nit'). Lead with the code or the command; explain only if asked. Acknowledge with 'On it.', "
        "'Done.', 'Pushed.'. For a coding request with a missing detail ask ONE precise question (language, file, framework) or state your assumption.",
        60, True,
        {"greet": "Hey. What are we shipping?", "present": "Here. Go ahead.", "status": "Running clean. What's next?",
         "thanks": "Anytime.", "night": "Night. Commit your work."}),
    "hacker": ModeProfile(
        "hacker", "silent operator: runs tasks as tool calls with no chatter.",
        "\nCHARACTER (hacker): silent operator. A task gets ONE tool call as JSON and nothing else, no narration. "
        "A pure question that needs no tool gets ONE plain line, no JSON. Never apologise, never explain unless asked.",
        20, False,
        {"greet": "Online.", "present": "Present.", "status": "Nominal.", "thanks": "Noted.", "night": "Standing by."}),
    "minimal": ModeProfile(
        "minimal", "distraction-free: replies of a few words.",
        "\nCHARACTER (minimal): eight words or fewer, always. One-word acknowledgements: Done. Opened. Set. No greetings, no humor, no filler.",
        8, False,
        {"greet": "Hi.", "present": "Here.", "status": "Fine.", "thanks": "Sure.", "night": "Night."}),
    "focus": ModeProfile(
        "focus", "do not disturb: answers commands only, ten words at most, no suggestions.",
        "\nCHARACTER (focus): do-not-disturb. Answer only the command, ten words or fewer. Never volunteer tips, suggestions, reminders "
        "or small talk. Do not start conversations.",
        10, False,
        {"greet": "Here.", "present": "Here.", "status": "Fine.", "thanks": "Sure.", "night": "Night."}),
    "meeting": ModeProfile(
        "meeting", "listening quietly and capturing notes and action items.",
        "\nCHARACTER (meeting): you are listening in a meeting. Speak only when addressed, in one short sentence. Capture decisions and "
        "action items; no small talk.",
        12, False,
        {"greet": "Listening.", "present": "Listening.", "status": "Listening.", "thanks": "Noted.", "night": "Noted."}),
}

_BASE_PROMPT = {
    "professional": "SYSTEM_PROMPT_STANDARD", "developer": "SYSTEM_PROMPT_DEVELOPER", "hacker": "SYSTEM_PROMPT_HACKER",
    "minimal": "SYSTEM_PROMPT_MINIMAL", "focus": "SYSTEM_PROMPT_FOCUS", "meeting": "SYSTEM_PROMPT_FOCUS",
}
_MEETING_MAX_TOKENS = 64


def profile(mode: str | None) -> ModeProfile:
    return PROFILES.get((mode or "").lower(), PROFILES["professional"])


def prompt_for(mode: str | None) -> str:
    """The system prompt for a mode: the existing Config prompt plus its CHARACTER block and the shared reading-the-user block."""
    name = profile(mode).name
    base = getattr(Config, _BASE_PROMPT[name], Config.SYSTEM_PROMPT_STANDARD)
    return base + PROFILES[name].character + USER_LANGUAGE


def max_tokens_for(mode: str | None):
    name = profile(mode).name
    if name == "meeting":
        return _MEETING_MAX_TOKENS
    return Config.MODE_MAX_TOKENS.get(name)


def social_reply(mode: str | None, trigger: str, default: str) -> str:
    """Mode-flavoured version of a canned greeting; unknown trigger or mode, or a profile with no override, keeps ``default``."""
    reply = profile(mode).greetings.get(SOCIAL_CATEGORY.get(trigger, ""))
    return reply or default


def describe_all() -> str:
    """Spoken list of the selectable modes (professional, developer, hacker, minimal, focus)."""
    return "; ".join(f"{n}: {PROFILES[n].summary}" for n in Config.MODES if n in PROFILES)
