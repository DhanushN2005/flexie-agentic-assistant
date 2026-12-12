"""Grounded answers to "do you have X?" and "how do you decide what to do?".

Both read live data instead of a hand-written list, so a feature added later (core/features/*) is known at once:
* capability questions search the agent catalogue (core/agent/catalogue.py, which merges the feature registry);
* the "how do you work" answer reads the current switches (FLEXIE_LAYA, FLEXIE_AGENT, FLEXIE_TRANSLATOR).
"""
from __future__ import annotations

import re

CAPABILITY_Q = re.compile(
    r"^\s*(?:hey\s+|hi\s+)?(?:flexi(?:e|ee)?\W*\s*)?(?:so\s+)?(?:"
    r"do\s+you\s+(?:have|support|know\s+how\s+to|offer)|are\s+you\s+able\s+to|is\s+there\s+(?:a|an|any)\s+"
    r"(?:way|command|feature|option)\s+(?:to|for)|can\s+you\s+(?:also\s+|even\s+)?(?:do|handle|support|manage)"
    r")\b\s*(?P<what>.*?)\W*$", re.I)
HOW_Q = re.compile(
    r"\bhow\s+(?:do|does)\s+(?:you|flexie)\s+(?:decide|choose|pick|understand|know\s+what|work|process|handle\s+"
    r"(?:a|my)\s+command)|\bhow\s+(?:are|is)\s+(?:my\s+)?commands?\s+(?:handled|processed|routed)\b"
    r"|\bwhat\s+(?:model|ai|llm|brain)\s+are\s+you\s+using\b|\bis\s+laya\s+(?:on|off|running|enabled)\b", re.I)

_STOP = set("""a an the any some to for of on in at with and or me my your you i it this that do does have has
support know how able there is are can also even handle manage way command feature option please flexie flexi
flexiee like thing things something""".split())
_WORD = re.compile(r"[a-z0-9]+")
# words too generic to prove a capability on their own ("time travel" must not match "a set time")
_WEAK = set("time way task tasks stuff app apps use make get run feature features tool tools work job jobs".split())
_SYNONYMS = {"website": ("web", "page", "site"), "monitoring": ("monitor", "watch"), "monitor": ("watch",),
             "music": ("song", "youtube", "play"), "mail": ("email",), "email": ("mail",), "notes": ("note", "obsidian"),
             "message": ("whatsapp", "telegram"), "alarm": ("timer",), "pc": ("computer",), "scheduling": ("schedule",),
             "whatsapp": ("message", "contact"), "sms": ("message",), "calculator": ("calc", "arithmetic", "math"),
             "maths": ("calc", "math"), "math": ("calc", "arithmetic"), "reminder": ("remind",), "screenshot": ("capture", "screen"),
             "voice": ("speech", "speak"), "browser": ("chrome", "web"), "files": ("file",), "weather": ("forecast",)}


def _content_words(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 1]


def _you(summary: str) -> str:
    return (summary.replace("the user says", "you say").replace("the user's", "your").replace("the user", "you"))


def capability_answer(question: str) -> str | None:
    m = CAPABILITY_Q.search(question or "")
    if not m:
        return None
    words = _content_words(m.group("what"))
    if not words:
        return None
    try:
        from core.agent.catalogue import _all_caps as _all
    except Exception:  # noqa: BLE001
        return None
    def stem(w: str) -> str:
        return re.sub(r"(?:ing|ed|es|s)$", "", w) if len(w) > 4 else w

    def hits(w: str, hay: set) -> int:
        """How many of the word's forms (itself + synonyms) appear in the capability text; 0 = no match."""
        found = 0
        for alt in {w, *_SYNONYMS.get(w, ()), *_SYNONYMS.get(stem(w), ())}:
            sw = stem(alt)
            for h in hay:
                sh = stem(h)
                short, long_ = sorted((sw, sh), key=len)
                if sw == sh or (len(short) >= 5 and long_.startswith(short) and len(short) >= 0.75 * len(long_)):
                    found += 2 if alt == w else 1          # the user's own word counts more than a synonym
                    break
        return found

    strong = [w for w in words if w not in _WEAK] or words
    need = len(strong) if len(strong) <= 2 else max(2, -(-2 * len(strong) // 3))   # all of 1-2 words, else two thirds
    scored = []
    for idx, cap in enumerate(_all()):
        hay = set(_WORD.findall((cap.summary + " " + cap.example + " " + cap.intent.replace("_", " ")).lower()))
        per = [hits(w, hay) for w in strong]
        n = sum(1 for x in per if x)
        if n >= need:
            scored.append((-n, -sum(per), idx, cap))
    scored.sort(key=lambda t: t[:3])
    good, seen = [], set()
    for *_k, c in scored:
        if "(alias)" in c.summary or c.summary in seen:
            continue
        seen.add(c.summary)
        good.append(c)
        if len(good) == 3:
            break
    if not good:
        return (f"I don't have a dedicated command for {' '.join(words)}. If an AI model is online I can still try "
                "it through my agent, and I'll ask before anything risky.")
    first = good[0]
    summ = _you(first.summary)
    reply = f"Yes: {summ}."
    if first.example:
        reply += f" Try saying: '{first.example}'."
    extra = [c for c in good[1:] if c.summary != first.summary]
    if extra:
        reply += " Related: " + "; ".join(_you(c.summary) for c in extra) + "."
    return reply


def how_i_work() -> str:
    def _mode(mod, fn="mode"):
        try:
            return getattr(__import__(mod, fromlist=[fn]), fn)()
        except Exception:  # noqa: BLE001
            return "off"

    laya = _mode("core.agent.decision")
    agent = _mode("core.agent.gate", "agent_mode")
    translator = _mode("core.agent.translator")
    parts = ["First my keyword router reads your words; a precise match runs straight away."]
    if laya == "on":
        parts.append("My Laya model votes with the router: when both agree I act, when the router is sure of a "
                     "harmless command it wins, a calibrated Laya can pick when the router is unsure, and any risky "
                     "disagreement makes me ask you.")
    elif laya == "shadow":
        parts.append("My Laya model is in shadow mode: it only logs what it would have done, it doesn't decide yet.")
    else:
        parts.append("My Laya decision model is switched off right now, so the router decides on its own.")
    if translator == "on":
        parts.append("A small local Qwen model rewrites unusual phrasings into commands I know.")
    if agent != "off":
        parts.append("When nothing is sure, or you ask for several steps, an AI agent plans it using only my own "
                     "commands.")
    parts.append("Deleting, shutting down, sending or running commands always waits for your yes.")
    return " ".join(parts)


# Which capability group (engines/self_awareness.CAPABILITY_GROUPS) each command belongs to, for the dashboard.
_CATEGORY_PREFIX = [
    ("model3d_", "3D Modelling"), ("mail_", "Files & Email & Messaging"), ("calendar_", "Productivity & Automation"),
    ("routine_", "Productivity & Automation"), ("monitor_", "Productivity & Automation"), ("digest_", "Productivity & Automation"),
    ("feed_", "Information"), ("notes_", "Memory & Notes"), ("audit_", "System & PC"), ("profile_", "System & PC"),
    ("skill_", "Coding & Dev"), ("vision_", "Vision & Screen"), ("file_", "Files & Email & Messaging"), ("memory", "Memory & Notes"),
]
_CATEGORY = {
    'voice': 'Voice & Speech',
    'voice_mute': 'Voice & Speech',
    'voice_unmute': 'Voice & Speech',
    'flexie_sleep': 'Voice & Speech',
    'dictation_mode': 'Voice & Speech',
    'voice_macro': 'Voice & Speech',
    'meeting_mode': 'Voice & Speech',
    'clipboard_mgr': 'Utility Tools',
    'notification': 'Productivity & Automation',
    'mode': 'System & PC',
    'pdf': 'Files & Email & Messaging',
    'knowledge_search': 'Memory & Notes',
    'local_code_search': 'Coding & Dev',
    'browser_tabs': 'Browser & Web',
    'browser_control': 'Browser & Web',
    'ip_lookup': 'Utility Tools',
    'take_note': 'Memory & Notes',
    'memory_search': 'Memory & Notes',
    'tip_calc': 'Utility Tools',
    'body_metrics': 'Utility Tools',
    'facts': 'Utility Tools',
    'lorem': 'Utility Tools',
    'text_tools': 'Utility Tools',
    'hash_encoder': 'Utility Tools',
    'json_fmt': 'Coding & Dev',
    'job_status': 'Coding & Dev',
    'image_download': 'Browser & Web',
    'file_rename': 'Files & Email & Messaging',
    "app_op": "System & PC", "media": "System & PC", "power": "System & PC", "status": "System & PC", "mobile_mode": "System & PC",
    "doctor": "System & PC", "install_package": "System & PC", "performance_report": "System & PC", "model_status": "System & PC",
    "local_model_advice": "System & PC", "undo": "System & PC", "awareness": "System & PC",
    "research": "Information", "deep_research": "Information", "news": "Information", "weather": "Information", "wiki": "Information",
    "dictionary": "Information", "translate": "Information", "morning_digest": "Productivity & Automation",
    "play_youtube": "Browser & Web", "youtube": "Browser & Web", "browser_navigate": "Browser & Web",
    "remind_me": "Productivity & Automation", "schedule": "Productivity & Automation", "alarm": "Productivity & Automation",
    "pomodoro": "Productivity & Automation", "list_reminders": "Productivity & Automation", "todo_list": "Productivity & Automation",
    "proactive_toggle": "Productivity & Automation", "vip_manage": "Files & Email & Messaging", "telegram_bot": "Files & Email & Messaging",
    "dev_build": "Coding & Dev", "code_gen": "Coding & Dev",
    "calc": "Utility Tools", "convert": "Utility Tools", "jokes": "Utility Tools", "quotes": "Utility Tools", "password": "Utility Tools",
    "qr_code": "Utility Tools", "uuid": "Utility Tools", "age_calc": "Utility Tools", "image_gen": "Utility Tools",
}
# Commands that only make sense as a reply to something Flexie just asked or did ("confirm event", "undo that").
_DESC = {"awareness": "Flexie explains what it can do, how it decides, and what it is doing right now"}
_FOLLOW_UP = ("_confirm", "_discard", "_undo", "_add_step")
_NEEDS_SETUP = {"mail_check", "mail_summarize", "mail_send", "calendar_setup", "telegram_bot", "notes_sync", "notes_search", "vip_manage"}


def _category(intent: str) -> str:
    if intent in _CATEGORY:
        return _CATEGORY[intent]
    for prefix, cat in _CATEGORY_PREFIX:
        if intent.startswith(prefix):
            return cat
    return "Utility Tools"


_TITLES = {'voice': 'Voice speed and volume', 'voice_mute': 'Mute my voice (text only)', 'voice_unmute': 'Turn my voice back on', 'flexie_sleep': 'Go to sleep', 'dictation_mode': 'Dictation', 'voice_macro': 'Voice macros', 'meeting_mode': 'Meeting notes', 'clipboard_mgr': 'Clipboard history', 'notification': 'Notify me when done', 'mode': 'Switch mode', 'pdf': 'Read or merge PDFs', 'knowledge_search': 'Search my files', 'local_code_search': 'Search my code', 'browser_tabs': 'Browser tabs', 'browser_control': 'Control the browser', 'ip_lookup': 'IP lookup', 'mail_read': 'Read latest mail', 'mail_search': 'Search mail', 'take_note': 'Take a note', 'memory_search': 'Recall what I said', 'tip_calc': 'Tip and bill split', 'body_metrics': 'BMI calculator', 'facts': 'Random fact', 'lorem': 'Placeholder text', 'text_tools': 'Text tools', 'hash_encoder': 'Hash or encode', 'json_fmt': 'Format JSON', 'job_status': 'Build status', 'image_download': 'Download an image', 'file_rename': 'Rename a file', 'awareness': 'What Flexie can do', 'app_op': 'Open or close apps', 'media': 'Volume and brightness', 'power': 'Lock, sleep or restart', 'status': 'System status', 'mobile_mode': 'Phone link', 'vision_analyze': 'Analyze the screen', 'vision_capture': 'Take a screenshot', 'undo': 'Undo last action', 'file_op': 'Manage files and folders', 'file_delete': 'Delete a file', 'image_gen': 'Generate an image', 'research': 'Search the web', 'browser_navigate': 'Open a website', 'wiki': 'Wikipedia lookup', 'news': 'News headlines', 'weather': 'Weather forecast', 'translate': 'Translate text', 'play_youtube': 'Play on YouTube', 'youtube': 'Control YouTube', 'mail_check': 'Check mail', 'mail_summarize': 'Summarize mail', 'mail_send': 'Draft an email', 'alarm': 'Set an alarm', 'remind_me': 'Set a reminder', 'list_reminders': 'List reminders', 'pomodoro': 'Focus timer', 'todo_list': 'To-do list', 'memory': 'Remember a fact', 'memory_system': 'Remember or recall', 'calc': 'Calculator', 'convert': 'Unit converter', 'age_calc': 'Age and date maths', 'dictionary': 'Define a word', 'jokes': 'Tell a joke', 'quotes': 'Inspirational quote', 'uuid': 'Generate a UUID', 'password': 'Strong password', 'qr_code': 'QR code', 'dev_build': 'Build an app', 'code_gen': 'Write code', 'doctor': 'Health check', 'schedule': 'Schedule a task', 'audit_today': "Today's actions", 'audit_show': 'Show audit log', 'audit_verify': 'Verify audit log', 'calendar_read': 'Check my schedule', 'calendar_event': 'Create an event', 'calendar_confirm': 'Confirm an event', 'calendar_discard': 'Cancel an event', 'calendar_setup': 'Connect Google Calendar', 'deep_research': 'Deep research', 'morning_digest': 'Morning briefing', 'digest_schedule': 'Schedule the briefing', 'model3d_molecule': '3D molecule', 'model3d_create': 'Generate 3D model', 'model3d_open': 'Open a 3D model', 'model3d_list': 'List 3D models', 'model3d_edit': 'Edit a 3D model', 'model3d_undo': 'Undo a 3D change', 'monitor_add': 'Watch a page or price', 'monitor_list': 'List monitors', 'monitor_stop': 'Stop a monitor', 'notes_sync': 'Sync notes', 'notes_search': 'Search my notes', 'feed_add': 'Follow a feed', 'feed_list': 'List feeds', 'feed_news': "What's new in feeds", 'install_package': 'Install a package', 'performance_report': 'Performance report', 'model_status': 'Which AI model', 'proactive_toggle': 'Proactive alerts', 'vip_manage': 'VIP senders', 'profile_switch': 'Switch profile', 'profile_status': 'Current profile', 'local_model_advice': 'Best local model', 'routine_create': 'Create a routine', 'routine_add_step': 'Add a routine step', 'routine_run': 'Run a routine', 'routine_list': 'List routines', 'routine_show': 'Show a routine', 'routine_delete': 'Delete a routine', 'routine_schedule': 'Schedule a routine', 'skill_install': 'Install a skill', 'skill_install_confirm': 'Confirm a skill install', 'skill_list': 'List skills', 'skill_remove': 'Remove a skill', 'telegram_bot': 'Telegram'}


def _title(intent: str, summary: str) -> str:
    """A short command name; a new feature without one gets the first words of its summary."""
    if intent in _TITLES:
        return _TITLES[intent]
    head = re.split(r"[:;(]| - |, (?:or|and) |, ", summary, maxsplit=1)[0].strip()
    if len(head.split()) > 6:
        head = " ".join(head.split()[:6])
    return (head[:1].upper() + head[1:]) if head else intent.replace("_", " ").capitalize()


def features_payload() -> dict:
    """What the dashboard's Features page shows: the capability groups and every command with an example, read
    live from Flexie's own self-knowledge and command catalogue (so new features appear without editing the page).

    Each command: title, example, summary, category, requirement (local / online / setup), risky (asks first),
    follow_up (only meaningful right after Flexie asked something, so the page offers no Try)."""
    groups = []
    try:
        from engines.self_awareness import CAPABILITY_GROUPS
        groups = [{"name": n, "text": d} for n, d in CAPABILITY_GROUPS]
    except Exception:  # noqa: BLE001
        pass
    commands = []
    try:
        from core.agent.catalogue import Effect, _all_caps
        seen = set()
        for cap in _all_caps():
            if not cap.example or cap.example in seen or "(alias)" in cap.summary:
                continue
            seen.add(cap.example)
            summary = _you(_DESC.get(cap.intent, cap.summary))
            commands.append({
                "intent": cap.intent, "title": _title(cap.intent, summary), "summary": summary, "example": cap.example,
                "online": bool(cap.online), "category": _category(cap.intent),
                "requirement": "setup" if cap.intent in _NEEDS_SETUP else ("online" if cap.online else "local"),
                "risky": int(cap.effect) >= int(Effect.WRITE_IRREVERSIBLE),
                "follow_up": cap.intent.endswith(_FOLLOW_UP) or cap.intent in ("undo",),
            })
    except Exception:  # noqa: BLE001
        pass
    return {"groups": groups, "commands": commands, "how": how_i_work()}
