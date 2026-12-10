import logging
import threading
import time
from datetime import datetime

from core.memory_manager import scrub
from utils.paths import data_file
from utils.sql_like import like_contains
from utils.sqlite_util import fast_connect

# ---------------------------------------------------------------------------
# Static self-knowledge: Flexie's single source of truth for "what can I do",
# "what can't I do", its sub-agents, modes, and internal sub-systems.
# ---------------------------------------------------------------------------
CAPABILITY_GROUPS = [
    ("System & PC",
     "control apps, volume, brightness, media keys, screen snapping, power (lock, sleep, restart, shut down, "
     "cancel shutdown; risky ones ask you first), system status like CPU, RAM, battery, a health check "
     "(say 'run diagnostics' or python -m core.doctor), and install my own optional Python packages."),
    ("Browser & Web",
     "open websites, search the web, drive Chrome with clicks, tabs, scrolls and forms, "
     "control YouTube (play, skip ads, pause, captions), host a live web dashboard, a phone view on your "
     "local network, and an MCP server so other AI tools can use my safe commands."),
    ("Coding & Dev",
     "write, generate, debug and run code, explain repositories, auto-build apps, "
     "search your codebase, run safe terminal commands, and scaffold projects."),
    ("Vision & Screen",
     "take screenshots, analyze or describe your screen when a vision model is available (otherwise "
     "I read the text on it with OCR), debug an error visible on screen, capture photos from your "
     "webcam, and download images from a web search or a page. The old 3D vision-mode orb has been removed."),
    ("Voice & Speech",
     "listen via mic and reply by voice, keep listening for commands while music plays, approve or cancel by "
     "voice, offline speech recognition with faster-whisper, adjust speech rate/language, and run "
     "voice-controlled hands-free gestures from the web UI."),
    ("Files & Email & Messaging",
     "open, rename, move, delete and organize files and folders, read and summarize PDFs, "
     "check, read and summarize email, draft and reply (nothing is sent until you approve), message on "
     "WhatsApp, and chat with me from Telegram when you set up a bot token."),
    ("Information",
     "answer questions with AI, web research with summaries, deep research with cited sources, weather, "
     "news, time, definitions, translations, Wikipedia, local file knowledge search, and search over your "
     "Obsidian vault, Notion pages and RSS feeds once connected."),
    ("Memory & Notes",
     "remember facts about you, list everything you asked me to remember, forget on request, keep chat "
     "history and notes, pick up facts from conversation automatically, and remember the approvals you gave."),
    ("Productivity & Automation",
     "set reminders, alarms, timers, notifications and pomodoros, a calendar (local, or Google Calendar once "
     "connected), a morning digest, scheduled tasks ('every day at 9 ...'), named routines, website and price "
     "monitors, proactive alerts, profiles, auto-save files, organize your desktop, and an audit log of my actions."),
    ("Utility Tools",
     "calculator, unit conversion, QR codes, passwords, dictionaries, UUIDs, JSON "
     "formatting, hashing, text tools, colors, tip splitting, BMI, age, image generation, "
     "quotes and jokes."),
    ("3D Modelling",
     "make 3D models from a description ('make a 3d model of a desk lamp', designed by your AI model and checked), "
     "show real 3D molecules with labelled atoms and bonds ('create a 3d molecule of caffeine'), edit a model by voice "
     "('make the fins red', 'make it bigger', 'undo that'), and open it in my own viewer; saved as OBJ with colours "
     "and STL for 3D printing."),
]

# Things Flexie explicitly CANNOT do (honest limitation awareness).
LIMITATIONS = [
    "I am software on your PC: I cannot physically touch hardware, move in the real world, or repair physical devices.",
    "I need internet for most AI brains, web search, weather, news, email, and image generation.",
    "I need your microphone allowed to hear you and your camera allowed to see you.",
    "I cannot unlock your phone, password-protected files, or accounts that require 2-factor verification.",
    "I cannot read your mind — you must speak, type, or gesture a command.",
    "I cannot describe a picture unless a vision model answers, and I cannot read the tab you are viewing in your own Chrome.",
    "Risky actions (delete, shutdown, sending mail or messages, running commands) always wait for your yes, and I refuse instructions hidden in web pages or emails.",
    "I run on your Windows PC: your phone can reach me through the local phone view, but I am not a mobile app or a cloud service.",
    "I only install Python packages I use myself; anything else I tell you the pip command to run.",
    "Without an AI model online (or a local Ollama model) I still run normal commands, but chat, writing, summaries and research need one.",
]

# Internal sub-agents / specialized executors Flexie can delegate to.
SUB_AGENTS = {
    "Browser Agent": "drives Chrome and the web: clicking, filling forms, tabs, extracting page content and navigating.",
    "Coding Agent": "writes and edits code, runs safe terminal commands, and builds apps in your workspace.",
    "Memory Agent": "stores, recalls and searches long-term facts, notes and conversation history.",
    "Verification Agent": "double-checks completed tasks against expected outcomes to catch failures.",
    "SDD Engineer": "turns a product idea into a structured build plan and generated task graph.",
    "Goal Planner": "breaks big or ambiguous requests into step-by-step plans I execute in order.",
    "Automation Scheduler": "runs recurring jobs and rules on a schedule (daily, hourly) in the background.",
}

# UI / behavior modes.
MODE_MAP = {
    "professional": "default balanced mode — standard responses and confirmations.",
    "developer": "optimized for coding, debugging and technical work.",
    "hacker": "silent autonomous mode — executes via tool calls without chatter.",
    "minimal": "distraction-free, minimal UI and replies.",
    "focus": "focus-mode UI that reduces interruptions.",
}

# Internal sub-systems (engines/components) — how Flexie is built.
SYSTEM_MAP = {
    "Brain": "multi-provider AI core (Groq, OpenAI, DeepSeek, Gemini, Anthropic, Mistral, plus local Ollama fallback).",
    "Router & Orchestrator": "turns natural language into intents, plans multi-step goals, and guards execution.",
    "Decision layer": "keyword router first; optionally the Laya model votes with it (FLEXIE_LAYA off/shadow/on) and an AI agent takes what neither is sure of. Risky disagreements ask you.",
    "Feature registry": "plug-in features (calendar, scheduler, routines, monitors, notes, research, packages ...) that add commands without touching the router.",
    "Security": "danger gate and approvals, injection scanning, SSRF guard, secret stripping, file policy, sandboxed commands, rate limits and an encrypted vault.",
    "Memory": "chat history, long-term facts, vector search and preference learning.",
    "Voice Interface": "speech input + TTS output, wake word control.",
    "Vision Engine": "screenshots, screen analysis, gesture hand tracking from the web UI.",
    "Browser Engine": "Playwright-driven Chrome automation and YouTube ad-skipping.",
    "Files & Developer": "file management and repository/code tooling.",
    "Knowledge & Search": "local file indexing and web research.",
    "Web Dashboard": "live web UI (bridge on port 8766), WebSocket 8765, UDP 9887.",
    "Music & Email & Weather & News": "media playback, mail, forecast and headlines engines.",
}

# TTS-safe concise phrasing for each section (spoken aloud).
_CAPABILITY_SPEECH = (
    "I control your system, apps, browser, YouTube and music; I write and run code, "
    "analyze projects, and can look at your screen when a vision model is available. I handle email drafts, "
    "reminders, alarms, your calendar, scheduled tasks, routines, website monitors, research with sources, "
    "weather, news, notes and memory, 3D models you can print, plus 30-plus tools like calculators, QR codes, "
    "translation and dictionaries. Ask 'do you have' or 'can you' with anything and I'll check my command list."
)

_LIMITATION_SPEECH = (
    "I run on your Windows PC: I need your mic, camera, and internet for most AI and "
    "email features, and I can't touch physical hardware or unlock password-protected "
    "accounts. Anything risky, like deleting, shutting down or sending, waits for your yes."
)

_SUB_AGENT_SPEECH = (
    "Sub-agents handle heavy lifting: the Browser agent drives Chrome and the web UI, "
    "the Coding agent writes and edits code, the Memory agent stores facts about you, "
    "the Verification agent double-checks my work, SDD Engineer scaffolds new projects, "
    "and Goal Planner breaks big tasks into plans I execute."
)

_MODE_SPEECH = (
    "I have five modes. Professional is the default balanced mode. Developer is "
    "tuned for coding and debugging. Hacker runs silently and autonomously. "
    "Minimal keeps the UI and replies distraction-free. Focus reduces "
    "interruptions for deep work."
)

_SYSTEM_SPEECH = (
    "I am built in Python: a multi-provider AI Brain, a router and orchestrator, memory, "
    "voice, vision, a browser engine, files and developer tools, plus a live web "
    "dashboard on port 8766 with WebSocket 8765."
)


class SelfAwareness:
    """Self-awareness system: tracks own state, capabilities, history, and personality."""

    def __init__(self, db_path: str | None = None):
        self._db_path = db_path or data_file("flexie_awareness.db")
        self._lock = threading.Lock()
        self._start_time = datetime.now()
        self._commands_processed = 0
        self._errors_encountered = 0
        self._features_used: dict[str, int] = {}
        self._init_db()

    def _init_db(self):
        with self._lock:
            conn = fast_connect(self._db_path)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS session_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL,
                    command TEXT,
                    intent TEXT,
                    response TEXT,
                    success INTEGER,
                    duration_ms REAL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS personality (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at REAL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fact TEXT UNIQUE,
                    category TEXT,
                    confidence REAL DEFAULT 1.0,
                    learned_at REAL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_session_log_ts ON session_log(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_user_facts_learned ON user_facts(learned_at)")
            conn.commit()
            conn.close()

    def log_command(self, command: str, intent: str, response: str, success: bool, duration_ms: float):
        """Log a command execution for self-awareness."""
        self._commands_processed += 1
        self._features_used[intent] = self._features_used.get(intent, 0) + 1
        command, response = scrub(command), scrub(response or "")
        with self._lock:
            conn = fast_connect(self._db_path)
            conn.execute(
                "INSERT INTO session_log (timestamp, command, intent, response, success, duration_ms) VALUES (?,?,?,?,?,?)",
                (time.time(), command, intent, response[:500], 1 if success else 0, duration_ms)
            )
            conn.commit()
            conn.close()

    def learn_fact(self, fact: str, category: str = "general", confidence: float = 1.0):
        """Learn a new fact about the user or world (secrets masked)."""
        fact = scrub(fact)
        with self._lock:
            conn = fast_connect(self._db_path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO user_facts (fact, category, confidence, learned_at) VALUES (?,?,?,?)",
                    (fact, category, confidence, time.time())
                )
                conn.commit()
            except Exception as _e:
                logging.debug("[engines/self_awareness.py:78] Swallowed exception: %s: %s", type(_e).__name__, _e)
                pass
            conn.close()

    def forget_fact(self, text: str) -> int:
        """Delete learned facts containing ``text``. Returns rows removed."""
        with self._lock:
            conn = fast_connect(self._db_path)
            try:
                cur = conn.execute(
                    "DELETE FROM user_facts WHERE fact LIKE ? ESCAPE '!'", (like_contains(text),)
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def forget_everywhere(self, text: str) -> dict[str, int]:
        """Delete ``text`` from learned facts AND the session log. Returns counts per table."""
        pat = like_contains(text)
        with self._lock:
            with fast_connect(self._db_path) as conn:
                counts = {
                    "user_facts": conn.execute(
                        "DELETE FROM user_facts WHERE fact LIKE ? ESCAPE '!'", (pat,)).rowcount,
                    "session_log": conn.execute(
                        "DELETE FROM session_log WHERE command LIKE ? ESCAPE '!' "
                        "OR response LIKE ? ESCAPE '!'", (pat, pat)).rowcount,
                }
        return {k: v for k, v in counts.items() if v and v > 0}

    def prune(self, max_log: int = 5000, max_facts: int = 2000) -> dict[str, int]:
        """Delete the oldest session-log rows / learned facts beyond the caps."""
        with self._lock:
            with fast_connect(self._db_path) as conn:
                out = {
                    "session_log": conn.execute(
                        "DELETE FROM session_log WHERE id <= "
                        "(SELECT id FROM session_log ORDER BY id DESC LIMIT 1 OFFSET ?)",
                        (max(0, max_log),)).rowcount,
                    "user_facts": conn.execute(
                        "DELETE FROM user_facts WHERE id <= "
                        "(SELECT id FROM user_facts ORDER BY id DESC LIMIT 1 OFFSET ?)",
                        (max(0, max_facts),)).rowcount,
                }
        return {k: v for k, v in out.items() if v and v > 0}

    def recall_facts(self, category: str | None = None, limit: int = 10) -> list[str]:
        """Recall learned facts."""
        with self._lock:
            conn = fast_connect(self._db_path)
            if category:
                rows = conn.execute(
                    "SELECT fact FROM user_facts WHERE category=? ORDER BY learned_at DESC LIMIT ?",
                    (category, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT fact FROM user_facts ORDER BY learned_at DESC LIMIT ?",
                    (limit,)
                ).fetchall()
            conn.close()
        return [r[0] for r in rows]

    def get_self_info(self) -> str:
        """Return self-awareness information."""
        uptime = datetime.now() - self._start_time
        hours = int(uptime.total_seconds() // 3600)
        mins = int((uptime.total_seconds() % 3600) // 60)

        top_features = sorted(self._features_used.items(), key=lambda x: x[1], reverse=True)[:5]
        features_str = ", ".join(f"{k}({v})" for k, v in top_features) if top_features else "None yet"

        facts = self.recall_facts(limit=5)
        facts_str = "; ".join(facts) if facts else "No facts learned yet."

        return (
            f"I am Flexie, your AI desktop assistant. "
            f"Uptime: {hours}h {mins}m. "
            f"Commands processed: {self._commands_processed}. "
            f"Top features: {features_str}. "
            f"What I know: {facts_str}"
        )

    def get_stats(self) -> str:
        """Return detailed statistics."""
        uptime = datetime.now() - self._start_time
        with self._lock:
            conn = fast_connect(self._db_path)
            total = conn.execute("SELECT COUNT(*) FROM session_log").fetchone()[0]
            success = conn.execute("SELECT COUNT(*) FROM session_log WHERE success=1").fetchone()[0]
            avg_duration = conn.execute("SELECT AVG(duration_ms) FROM session_log").fetchone()[0] or 0
            facts_count = conn.execute("SELECT COUNT(*) FROM user_facts").fetchone()[0]
            conn.close()

        rate = (success / total * 100) if total > 0 else 0
        return (
            f"Stats: {total} total commands, {success} successful ({rate:.0f}% success rate). "
            f"Average response time: {avg_duration:.0f}ms. "
            f"Facts learned: {facts_count}. "
            f"Uptime: {int(uptime.total_seconds() // 3600)}h {int((uptime.total_seconds() % 3600) // 60)}m."
        )

    def get_personality(self) -> str:
        """Return personality traits."""
        return (
            "I am Flexie, a helpful and efficient AI assistant. "
            "I am concise, direct, and action-oriented. "
            "I learn from our conversations and remember important details about you. "
            "I am always improving and adapting to your preferences."
        )

    # --- Full self-knowledge queries ------------------------------------

    def get_capabilities(self) -> str:
        """Return a spoken summary of what Flexie can do."""
        return _CAPABILITY_SPEECH

    def get_capabilities_detail(self) -> str:
        """Return structured capability groups (sections separated by newlines)."""
        return "\n".join(f"{name}: {desc}" for name, desc in CAPABILITY_GROUPS)

    def get_limitations(self) -> str:
        """Return spoken limitations of Flexie."""
        return _LIMITATION_SPEECH

    def get_limitations_detail(self) -> str:
        """Return structured limitation list."""
        return "\n".join(f"- {lim}" for lim in LIMITATIONS)

    def get_sub_agents(self) -> str:
        """Return spoken summary of internal sub-agents."""
        return _SUB_AGENT_SPEECH

    def get_sub_agents_detail(self) -> str:
        """Return structured sub-agent descriptions."""
        return "\n".join(f"{name}: {desc}" for name, desc in SUB_AGENTS.items())

    def get_modes(self) -> str:
        """Return spoken summary of the available modes."""
        return _MODE_SPEECH

    def get_modes_detail(self) -> str:
        """Return structured mode descriptions."""
        return "\n".join(f"{name}: {desc}" for name, desc in MODE_MAP.items())

    def get_system_map(self) -> str:
        """Return spoken summary of internal sub-systems."""
        return _SYSTEM_SPEECH

    def get_system_map_detail(self) -> str:
        """Return structured sub-system descriptions."""
        return "\n".join(f"{name}: {desc}" for name, desc in SYSTEM_MAP.items())

    def get_full_knowledge(self) -> str:
        """Return the complete structured self-knowledge profile (for logs/UI)."""
        parts = [
            "CAPABILITIES",
            self.get_capabilities_detail(),
            "\nLIMITATIONS",
            self.get_limitations_detail(),
            "\nSUB-AGENTS",
            self.get_sub_agents_detail(),
            "\nMODES",
            self.get_modes_detail(),
            "\nSUB-SYSTEMS",
            self.get_system_map_detail(),
        ]
        return "\n".join(parts)
