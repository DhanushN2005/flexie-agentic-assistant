"""Capability catalogue: every intent Flexie's dispatcher handles, declared once with what it does and what it can break.

Each entry says:
  * summary  - one line the model can read to decide whether the capability fits a request
  * effect   - what it can change (see ``Effect``); the safety gate reads this, not the user's wording
  * online   - needs the internet
  * example  - one canonical phrase the keyword router understands for it (``""`` when none is known); the agent shows these
               to the model so it rewrites a fuzzy wish into a command the router accepts. A test checks every example.

The table is data on purpose: adding a handler means adding one line, and ``tests/test_catalogue.py`` fails if the
dispatcher gains an intent that is missing here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import IntEnum


class Effect(IntEnum):
    READ = 0                    # only looks or computes
    WRITE_REVERSIBLE = 1        # changes something that can be undone or is harmless (open an app, set a reminder)
    WRITE_IRREVERSIBLE = 2      # cannot be undone (delete, shutdown, arbitrary shell)
    SEND = 3                    # sends your words to another person or service
    SPEND = 4                   # costs money


R, W, I, S = Effect.READ, Effect.WRITE_REVERSIBLE, Effect.WRITE_IRREVERSIBLE, Effect.SEND  # noqa: E741
NEEDS_CONFIRMATION = frozenset({Effect.WRITE_IRREVERSIBLE, Effect.SEND, Effect.SPEND})


@dataclass(frozen=True)
class Capability:
    intent: str
    summary: str
    effect: Effect
    online: bool = False
    example: str = ""


def _c(intent, summary, effect, online=False, example=""):
    return Capability(intent, summary, effect, online, example)


# fmt: off
_TABLE = (
    # ── system, apps, windows, media ──
    _c("app_op", "open, close or switch to an application or window", W, False, "open notepad"),
    _c("media", "volume, mute, brightness and playback keys", W, False, "set volume to 40"),
    _c("power", "lock, sleep, restart or shut down the PC", I, False, "lock the screen"),
    _c("status", "Flexie's own status, battery and system health", R, False, "system status"),
    _c("awareness", "what is on screen or running right now", R, False, "what can you do"),
    _c("camera_capture", "take a photo with the webcam", W, False, "take a photo with the webcam"),
    _c("clipboard", "read or write the clipboard", W, False, "analyze my clipboard"),
    _c("clipboard_mgr", "clipboard history and snippets", W, False, "show my clipboard history"),
    _c("notification", "show a desktop notification", W, False, "notify me when it is done"),
    _c("mode", "switch Flexie's mode (focus, gaming, quiet...)", W, False, "switch to focus mode"),
    _c("exit", "quit Flexie", W, False, "exit flexie"),
    _c("voice", "voice settings: speed, volume, voice", W, False, "talk faster"),
    _c("voice_mute", "turn Flexie's voice off: replies stream into the popup as text", W, False, "mute yourself"),
    _c("voice_unmute", "turn Flexie's voice back on", W, False, "voice on"),
    _c("flexie_sleep", "Flexie stops listening until you say its name (it keeps running)", W, False, "go to sleep"),
    _c("voice_macro", "record or run a spoken macro", W, False, "run macro morning"),
    _c("dictation_mode", "type what the user says into the focused window", W, False, "start dictation"),
    _c("meeting_mode", "take meeting notes", W, False, "start meeting mode"),
    _c("mobile_mode", "start or stop the phone link", W, False, "mobile mode"),
    _c("open_web_ui", "open the Flexie web dashboard", W, False, "open web ui"),
    _c("close_web_ui", "close the Flexie web dashboard", W, False, "close web ui"),
    _c("vision_mode", "describe or read the screen with a vision model", R, True, "start vision mode"),
    _c("vision_analyze", "look at the screen and describe or answer a question about it", R, True, "analyze my screen"),
    _c("vision_capture", "capture the screen or a window to an image", W, False, "take a screenshot"),
    _c("undo", "undo the last Flexie action", W, False, "undo that"),
    _c("social", "greetings and small talk", R, False, "hello flexie"),
    # ── files ──
    _c("file_op", "create, move, organise or open files and folders", W, False, "create a folder called projects"),
    _c("file_save", "write text or code into a file", W, False, "save this as notes.txt"),
    _c("file_rename", "rename a file or folder", W, False, "rename report.pdf to final.pdf"),
    _c("file_delete", "delete a file or folder", I, False, "delete the file report.pdf"),
    _c("save_active", "save the file Flexie just generated", W, False, "save my work"),
    _c("auto_save", "turn automatic saving of answers on or off", W, False, "enable auto save"),
    _c("pdf", "read, merge or split PDF files", W, False, "read the pdf report.pdf"),
    _c("knowledge_search", "search the user's own files and notes", R, False, "search my files for invoice"),
    _c("local_code_search", "search the user's source code", R, False, "search my code for login function"),
    _c("image_gen", "generate an image", W, True, "generate an image of a sunset"),
    _c("image_download", "download an image", W, True, "download an image of a cat"),
    # ── web, search, browser ──
    _c("search", "search the web and answer", R, True, ""),
    _c("browser_search", "search in the browser", W, True, "search in the browser for laptops"),
    _c("research", "multi-source web research with a written summary", R, True, "search the web for solar panel prices"),
    _c("browser_navigate", "open a website or page", W, True, "open youtube.com"),
    _c("browser_control", "click, type, scroll or fill a page in the browser", W, True, "scroll down"),
    _c("browser_tab", "work with one browser tab", W, True, "on this tab, scroll down"),
    _c("browser_tabs", "list, switch or close browser tabs", W, True, "close this tab"),
    _c("browser_extract", "read the text of the current page", R, True, "extract text"),
    _c("wiki", "look something up on Wikipedia", R, True, "wikipedia albert einstein"),
    _c("news", "latest news headlines", R, True, "news today"),
    _c("weather", "weather and forecast", R, True, "what's the weather"),
    _c("ip_lookup", "look up an IP address", R, True, "lookup ip 8.8.8.8"),
    _c("translate", "translate text between languages", R, True, "translate hello to french"),
    _c("play_youtube", "play a song or video on YouTube", W, True, "play despacito on youtube"),
    _c("youtube", "control the YouTube player (next, pause, fullscreen)", W, True, "pause the video"),
    _c("chat_app", "ask a web chat assistant (ChatGPT, Gemini...) and bring back the answer", S, True, "open chatgpt"),
    # ── mail ──
    _c("mail_check", "list unread mail", R, True, "check my mail"),
    _c("check_mail", "list unread mail (alias)", R, True, ""),
    _c("gmail", "list unread mail (alias)", R, True, ""),
    _c("inbox", "list unread mail (alias)", R, True, ""),
    _c("mail_count", "how many unread mails", R, True, "count my emails"),
    _c("mail_read", "read one mail", R, True, "read my latest email"),
    _c("mail_search", "search mail", R, True, "search my mail for invoice"),
    _c("mail_sent", "show sent mail", R, True, "show my sent emails"),
    _c("mail_folders", "list mail folders", R, True, "list my mail folders"),
    _c("mail_summarize", "summarise one mail or the inbox", R, True, "summarize my latest mail"),
    _c("mail_send", "draft an email for the user's approval (never sends by itself)", W, True, "send an email to ravi about the meeting"),
    _c("mail_compose", "write an email with the model and stage it", W, True, "write an email to ravi"),
    _c("mail_reply", "draft a reply for approval", W, True, "reply to the email saying thanks"),
    _c("mail_forward", "draft a forward for approval", W, True, "forward the email to ravi@example.com"),
    _c("mail_draft", "save an email as a draft", W, True, "save a draft email to ravi"),
    _c("mail_send_pending", "send, or explain there is nothing to send, after 'send it'", S, True, "send it"),
    _c("mail_delete", "delete a mail", I, True, "delete email 1"),
    _c("mail_archive", "archive a mail", W, True, "archive email 1"),
    _c("mail_mark_read", "mark a mail as read", W, True, "mark email as read"),
    _c("comm", "call or message a contact", S, True, "message ravi on telegram"),
    # ── people-facing helpers ──
    _c("briefing", "spoken briefing of the day", R, True, ""),
    _c("daily_briefing", "spoken briefing of the day", R, True, "morning update"),
    _c("alarm", "set an alarm or timer", W, False, "set an alarm for 7 am"),
    _c("remind_me", "set a reminder", W, False, "set a reminder to call mom at 5 pm"),
    _c("list_reminders", "list reminders", R, False, "list my reminders"),
    _c("pomodoro", "start or stop a focus timer", W, False, "start a pomodoro"),
    _c("todo_list", "add, show or tick off to-dos", W, False, "show my todo list"),
    _c("take_note", "save a note", W, False, "take a note buy milk"),
    _c("memory", "remember or forget a fact about the user", W, False, "list my memories"),
    _c("memory_search", "recall what the user told Flexie before", R, False, "what did i tell you about my car"),
    _c("memory_system", "inspect or manage Flexie's memory", W, False, "remember that my favourite colour is teal"),
    _c("summarize", "summarise text, a page or a file", R, True, "summarize this text: the meeting moved to friday"),
    _c("intel", "answer a question from Flexie's own knowledge and context", R, True, "any suggestions"),
    # ── small tools ──
    _c("calc", "arithmetic and math", R, False, "what is 25 times 4"),
    _c("convert", "unit and currency conversion", R, False, "convert 10 km to miles"),
    _c("tip_calc", "tip and bill splitting", R, False, "split 1200 between 4 people with 10 percent tip"),
    _c("age_calc", "age and date differences", R, False, "how old am i if i was born in 2000"),
    _c("body_metrics", "BMI and similar health numbers", R, False, "calculate my bmi weight 70 kg height 175 cm"),
    _c("color_info", "colour codes and names", R, False, "what color is #ff5733"),
    _c("dictionary", "define a word", R, True, "define serendipity"),
    _c("facts", "a random fact", R, True, "tell me a random fact"),
    _c("jokes", "tell a joke", R, True, "tell me a joke"),
    _c("quotes", "an inspirational quote", R, False, "give me a quote"),
    _c("lorem", "placeholder text", R, False, "generate lorem ipsum"),
    _c("uuid", "generate a unique id", R, False, "generate a uuid"),
    _c("password", "generate a password", R, False, "give me a strong password"),
    _c("qr_code", "make a QR code", W, False, "make a qr code for https://example.com"),
    _c("text_tools", "count, case, sort or clean text", R, False, "count the words in this text"),
    _c("hash_encoder", "hash or encode text", R, False, "sha256 hash of hello"),
    _c("json_fmt", "format or validate JSON", R, False, "format this json"),
    # ── building and coding ──
    _c("dev_build", "build a software project (folder, code, tests, preview)", W, True, "build a todo web app"),
    _c("build_project", "build a software project (alias)", W, True, ""),
    _c("code_gen", "write a short piece of code", W, True, "generate code for a fibonacci function"),
    _c("dev_explain", "explain code or an error", R, True, "explain this folder"),
    _c("coding_agent", "hand a coding task to Claude Code, Antigravity, opencode or Codex", W, True, "ask claude code to fix the bug"),
    _c("automation", "create or run a saved automation rule", W, False, "automate opening chrome every morning"),
    _c("doctor", "run a health check of Flexie itself (packages, mic, models, ports)", R, False, "run diagnostics"),
    _c("schedule", "schedule a command to run later or on a repeat; list or cancel schedules", W, False,
       "schedule check the weather every day at 8am"),
    _c("complex", "a multi-step request to be split into steps", W, True, ""),
    _c("job_status", "status of a build job", R, False, "what's the build status"),
    _c("job_open", "open a finished build in the browser or editor", W, False, "open the project you built"),
    _c("job_launch", "run a built project", W, False, ""),
    _c("job_resume", "resume a paused or failed build", W, True, "resume the build"),
    _c("resume_build", "resume a paused or failed build (alias)", W, True, ""),
    _c("fix_build", "repair a failed build", W, True, ""),
    _c("job_fix", "repair a failed build (alias)", W, True, "fix the build"),
    _c("job_pause", "pause a build", W, False, "pause the build"),
    _c("pause_build", "pause a build (alias)", W, False, ""),
    _c("job_cancel", "cancel a build", W, False, "cancel the build"),
    _c("cancel_build", "cancel a build (alias)", W, False, ""),
    _c("job_undo", "undo the last phase of a build", W, False, "undo the last build phase"),
    _c("undo_last_phase", "undo the last phase of a build (alias)", W, False, ""),
    _c("open_project", "open an existing project folder", W, False, ""),
    _c("artifact_open", "open the file Flexie just generated", W, False, ""),
    _c("artifact_run", "run the file Flexie just generated", W, False, ""),
    _c("artifact_edit", "change the file Flexie just generated", W, False, ""),
    _c("artifact_extend", "add another file next to the generated one", W, False, ""),
    _c("run_command", "run an arbitrary shell command", I, False, "run command ipconfig"),
)
# fmt: on

CATALOGUE: dict[str, Capability] = {c.intent: c for c in _TABLE}
assert len(CATALOGUE) == len(_TABLE), "duplicate intent in the capability table"


_EFFECT_NAMES = {"read": R, "write": W, "irreversible": I, "send": S}


def _feature_caps() -> list[Capability]:
    """Capabilities of the add-on features (core/features/*), built fresh so late registrations show up."""
    try:
        from core import feature_registry
        return [_c(f.intent, f.summary or f.intent.replace("_", " "), _EFFECT_NAMES.get(f.effect, W), f.online, f.example)
                for f in feature_registry.features() if f.intent not in CATALOGUE]
    except Exception:  # noqa: BLE001
        return []


def _all_caps() -> list[Capability]:
    return list(_TABLE) + _feature_caps()


# Capabilities another one already covers (same phrases, same handler): tested through their twin.
ALIASES = {"check_mail": "mail_check", "gmail": "mail_check", "inbox": "mail_check", "search": "research",
           "briefing": "daily_briefing", "job_launch": "job_open", "open_project": "job_open",
           "resume_build": "job_resume", "pause_build": "job_pause", "cancel_build": "job_cancel",
           "undo_last_phase": "job_undo", "fix_build": "job_fix", "build_project": "dev_build"}
# Produced by the planner / build jobs (e.g. "artifact_open:<id>", multi-step plans), never by a spoken phrase.
INTERNAL = frozenset({"complex", "artifact_open", "artifact_run", "artifact_edit", "artifact_extend"})


def get(intent: str) -> Capability | None:
    cap = CATALOGUE.get(intent)
    if cap is None:
        cap = next((c for c in _feature_caps() if c.intent == intent), None)
    return cap


def effect_of(intent: str) -> Effect:
    """Effect class of an intent. An intent nobody classified is treated as a reversible write (never silently READ)."""
    cap = get(intent)
    return cap.effect if cap else Effect.WRITE_REVERSIBLE


# Long-running jobs that change a project on disk and spend model time. Live test: the agent rewrote "remind me to fix
# the project tomorrow" into a command that started a repair pass on the last project. From the agent they always ask.
AGENT_ASK_FIRST = frozenset({"dev_build", "sdd_build", "job_fix", "job_resume", "resume_build", "fix_build", "coding_agent",
                             "job_launch", "code_build"})


def needs_confirmation(intent: str) -> bool:
    return effect_of(intent) in NEEDS_CONFIRMATION or intent in AGENT_ASK_FIRST


def examples() -> list[Capability]:
    return [c for c in _all_caps() if c.example]


_WORD = re.compile(r"[a-z]{3,}")


def shortlist(request: str, k: int = 12) -> list[Capability]:
    """The k capabilities whose summary or example shares the most words with the request (cheap, no model).

    Used to show the model a relevant slice of the catalogue instead of all 120+ lines. Ties keep table order.
    """
    words = set(_WORD.findall((request or "").lower()))
    if not words:
        return []
    scored = []
    for idx, cap in enumerate(_all_caps()):
        hay = set(_WORD.findall((cap.summary + " " + cap.example + " " + cap.intent.replace("_", " ")).lower()))
        score = len(words & hay)
        if score:
            scored.append((-score, idx, cap))
    scored.sort()
    return [cap for _s, _i, cap in scored[:k]]
