import atexit
import json
import logging
import os
import queue
import re
import socket
import threading
import time

# Try to import winsound for Windows beeps (optional, non-Windows safe).
try:
    import winsound
except ImportError as _e:
    logging.debug("winsound unavailable: %s", _e)
    winsound = None

from core.action_result import ActionResult
from core.adaptive_router import AdaptiveRouter
from core.agent_arbitrator import AgentArbitrator
from core.brain import Brain
from core.capability_provider import PluginDiscovery
from core.capability_registry import CapabilityRegistry
from core.context_memory import ContextMemory
from core.dag_planner import DAGPlanner
from core.execution_graph import ExecutionGraph
from core.handlers import dispatch_intent, handle_context_command
from core.interrupts import InterruptibleQueue, classify_interrupt, is_action_thread
from core.router import IntentRouter
from core.safety import contains_restricted
from core.task_classifier import TaskClassifier, TaskType
from core.task_critic import TaskCritic
from core.telemetry.usage import begin_command, end_command, get_tracker, set_command_query
from core.traces import StepType, TraceCollector
from core.workflow_executor import WorkflowExecutor
from core.workflow_gatekeeper import ClassificationType, WorkflowGatekeeper
from core.workflow_parser import WorkflowParser
from engines.automation import GoalExecutor, RuleEngine
from engines.browser import BrowserEngine
from engines.developer import DeveloperEngine
from engines.email_engine import EmailEngine
from engines.files import FileManager
from engines.intelligence import IntelligenceEngine
from engines.knowledge import KnowledgeEngine
from engines.memory import MemoryEngine
from engines.music import MusicEngine
from engines.system import SystemCtrl
from engines.vision import VisionEngine
from engines.youtube_controller import YouTubeController
from interface.voice import VoiceInterface
from utils.config import Config
from utils.helpers import is_online
from verification.capability_validator import CapabilityValidator
from verification.semantic_validator import SemanticValidator
from verification.strict_validator import StrictValidator
from voice.tts_guard import TTSGuard

MAX_PLANNING_DEPTH = 2



def _taint_now(orch) -> bool:
    """Whether untrusted content entered the current turn (stored on the command log entry for later learning decisions)."""
    try:
        from core.learning import policy
        return policy.is_tainted(orch)
    except Exception:  # noqa: BLE001
        return False


def find_wake_word(text: str, wake_words) -> tuple | None:
    """(wake word, end index) when a wake word is spoken as whole words in the first three words, else None.

    Substring matching woke on "deactivate focus mode" ("activate"), "play songs by alexis" ("alexi") and
    "what does lexical mean" ("lexi"), and cut the command after the match.
    """
    low = (text or "").lower()
    for w in sorted(wake_words, key=len, reverse=True):
        m = re.search(r"(?<![a-z'])" + re.escape(w.lower()) + r"(?![a-z'])", low)
        if m and len(low[:m.start()].split()) <= 2:
            return w, m.end()
    return None

_BOOT_TIME = time.time()          # Flexie start, for the dashboard's uptime

# Planner step format: 'set_brightness:45', 'close_app:notepad'. Two or more characters before the colon (so a drive
# letter never matches) and no '//' or backslash after it (links, paths).
_DAG_COMMAND = re.compile(r"^([A-Za-z][A-Za-z0-9_]+):(?!//|\\)(\S.*)$")


def _warm_agent_schemas() -> None:
    try:
        import core.agent.schemas  # noqa: F401
    except Exception:  # noqa: BLE001 - warming is an optimisation only
        pass


class FlexieOrchestrator:
    def __init__(self):
        import pythoncom
        pythoncom.CoInitialize()
        self._setup_logging()
        self.logger = logging.getLogger("Flexie")

        # Core Components
        self.voice = VoiceInterface()
        self.memory = MemoryEngine()
        self.brain = Brain()
        self.router = IntentRouter()
        self.ctx = ContextMemory(self.memory)
        # Persistent memory (unifies 5 stores)
        try:
            from core.memory_manager import MemoryManager
            self.memory_manager = MemoryManager()
            self.brain.memory_manager = self.memory_manager
            try:
                self.brain.ensure_maintenance_thread()
            except Exception as _e:
                logging.debug("[core/orchestrator.py:maintenance] Swallowed exception: %s: %s", type(_e).__name__, _e)
            logging.info("MemoryManager wired to orchestrator and brain")
        except Exception as e:
            self.memory_manager = None
            logging.warning(f"MemoryManager not wired: {e}")

        # Interruption Support
        self.stop_event = threading.Event()

        # New: Command Queue for single-threaded execution (Fixes Playwright thread errors)
        self.mail_draft = None               # staged email awaiting send / cancel / edit
        self.agent_pending = None            # a question the agent asked and is waiting on
        self._agent_capture = None           # list while the agent runs a command, collects what Flexie said
        self._barge_in = 0                   # bumps on every stop request; long speakers compare it to bail out
        self.cmd_queue = InterruptibleQueue(self)
        self.is_processing = False
        self.current_mode = getattr(Config, "DEFAULT_MODE", "professional") # Default UI mode
        self.dictation_active = False
        self.meeting_notes: list[str] = []
        # Proactive morning digest pre-warm (non-blocking)
        def _prewarm():
            try:
                from core.handlers.dev import prewarm_briefing
                prewarm_briefing(self)
            except Exception:
                pass
        threading.Thread(target=_prewarm, daemon=True, name="briefing-prewarm").start()
        self.auto_save_enabled = False
        # Modular Safety Layers
        self.tts_guard = TTSGuard()
        self.capability_registry = CapabilityRegistry()
        self.execution_graph = ExecutionGraph()
        self.adaptive_router = AdaptiveRouter()
        # Embedding-based router for loose phrasings. Opt-in (FLEXIE_SEMANTIC_ROUTER=on): it loads an embedding model
        # (~130 MB download, ~150-250 MB RAM) and has not been measured on the paraphrase / hard evals yet.
        self.semantic_router = None
        try:
            from core.semantic_router import enabled as _semantic_enabled
            if _semantic_enabled():
                from core.semantic_router import LocalSemanticRouter
                self.semantic_router = LocalSemanticRouter()
                self.semantic_router.start_async()
        except Exception:  # noqa: BLE001
            self.semantic_router = None
        # The agent validates each model reply with pydantic (core/agent/schemas.py, ~0.8 s to import). Import it in the
        # background now, so the first agent command of a session does not wait for it.
        threading.Thread(target=_warm_agent_schemas, daemon=True, name="warm-agent-schemas").start()
        self.trace_collector = TraceCollector()
        self.workflow = WorkflowExecutor(self)
        # LRU route cache: skips regex+LLM routing for recently-seen commands.
        # Key: normalised command string. Value: (intent, confidence).
        self._route_cache: dict[str, tuple[str, float]] = {}
        self._route_cache_max = 64
        # Hybrid routing + Goal planning (deferred wiring until ToolRegistry is ready)
        self.hybrid_router = None
        self.goal_planner = None
        try:
            from core.hybrid_router import HybridRouter
            self.hybrid_router = HybridRouter(self.router, ctx=self.ctx)
            logging.info("HybridRouter wired")
        except Exception as e:
            logging.warning(f"HybridRouter not wired: {e}")

        # FIX 12: Async speech queue — decouples TTS from the action worker thread
        # so speech never blocks command execution.
        self._speech_queue = queue.Queue()
        # Voice muted: replies are shown (streamed) in the popup instead of spoken. FLEXIE_VOICE_MUTED=1 starts muted.
        self.voice_muted = os.environ.get("FLEXIE_VOICE_MUTED", "").strip().lower() in ("1", "true", "yes", "on")
        try:
            self.voice.muted = self.voice_muted
        except Exception:  # noqa: BLE001
            pass

        # FIX 11: Per-action timeout map. Used by _blocking_execute to enforce
        # action-specific deadlines rather than relying solely on the global watchdog.
        self.ACTION_TIMEOUTS = {
            "app_op": 5, "browser_navigate": 20, "browser_search": 20,
            "browser_control": 15, "browser_extract": 15, "browser_tabs": 10,
            "clipboard": 2, "vision_capture": 5, "vision_analyze": 10,
            "media": 2, "file_save": 10, "file_op": 8, "file_delete": 5,
            "file_rename": 5, "search": 20, "play_youtube": 15,
            "youtube": 15, "conversational": 30, "power": 3,
            "status": 5, "save_active": 3, "auto_save": 3, "default": 15
        }

        # Load Plugins
        self.plugin_discovery = PluginDiscovery(self.capability_registry)
        self.plugin_discovery.discover_and_register()

        all_intents = self.capability_registry.get_all_atomic_intents().union({item[0] for item in self.router.intents})
        self.task_classifier = TaskClassifier(all_intents)
        self.workflow_gatekeeper = WorkflowGatekeeper()
        self.workflow_parser = WorkflowParser()
        self.validator = StrictValidator()
        self.capability_validator = CapabilityValidator()
        self.task_critic = TaskCritic()
        self.arbitrator = AgentArbitrator()
        # FIX 3: DAG callback is now _blocking_execute (not handle_command).
        # handle_command's thread-safety guard queues and returns immediately, causing
        # DAG nodes to appear complete before the command actually ran.
        # _blocking_execute uses threading.Event — no busy-waiting (FIX 8).
        self.dag_planner = DAGPlanner(self.workflow.blocking_execute)
        self.semantic_validator = SemanticValidator()
        # Automation scheduler
        try:
            from engines.automation import AutomationScheduler
            self.automation = AutomationScheduler(self)
        except Exception as _e:
            logging.debug("[core/orchestrator.py:148] Swallowed exception: %s: %s", type(_e).__name__, _e)
            self.automation = None
        # Desktop control + Agent executor + Coding tools
        try:
            from core.agent_executor import AgentExecutor
            from core.coding_tools import register_coding_tools
            from core.desktop_control import DesktopControl
            from core.permission_system import PermissionSystem

            # Baseline = SAFE_ACTION: reversible actions (open app, volume, web search) run
            # freely, exactly as the controller already treats them. USER_CONFIRMATION and
            # above need an explicit, per-action approval.
            from core.tool_registry import PermissionLevel as _PL
            from core.tool_registry import ToolRegistry
            self.permission_system = PermissionSystem(default_level=_PL.SAFE_ACTION)
            self.desktop_control = DesktopControl(permission_system=self.permission_system)
            self.tool_registry = ToolRegistry()
            self.tool_registry.permission_gate = self.permission_system
            self.agent_executor = AgentExecutor(self.tool_registry, self.permission_system, self.execution_graph, speak_fn=self.speak, orch=self)
            def _on_approval_event(req):
                import json
                try:
                    self.send_to_ui("APPROVAL_REQUEST", json.dumps({
                        "id": req.get("id"),
                        "action": req.get("action"),
                        "level": req.get("level").name if hasattr(req.get("level"), "name") else str(req.get("level"))
                    }))
                except Exception as _e:
                    logging.debug("[orchestrator:approval_event] %s: %s", type(_e).__name__, _e)
            self.permission_system.set_approval_callback(_on_approval_event)
            # Register autonomous coding tools (file.read/write/patch, code.search, git, terminal, test, python.exec)
            try:
                n = register_coding_tools(self.tool_registry, self)
                logging.info(f"CodingTools registered: {n} tools")
            except Exception as ce:
                logging.warning(f"CodingTools registration failed: {ce}")
            # Register browser automation and communication tools (navigate, search, click, fill, email)
            try:
                from core.browser_and_comm_tools import register_browser_and_comm_tools
                nb = register_browser_and_comm_tools(self.tool_registry, self)
                logging.info(f"Browser & Comm tools registered: {nb} tools")
            except Exception as bce:
                logging.warning(f"Browser & Comm tools registration failed: {bce}")
            # MCP Client Adapter (standard Model Context Protocol server support)
            try:
                from core.mcp_adapter import MCPManager
                self.mcp_manager = MCPManager(self.tool_registry)
                self.mcp_manager.start_configured_servers()
                logging.info("MCPManager wired to ToolRegistry")
            except Exception as me:
                self.mcp_manager = None
                logging.warning(f"MCPManager wiring failed: {me}")
            # Multi-Agent Team (Lead, Coder, Researcher, System)
            try:
                from core.specialists import AgentTeam
                self.agent_team = AgentTeam(self.tool_registry, self.brain, speak_fn=self.speak,
                                           permission_system=self.permission_system, voice=self.voice)
                logging.info("AgentTeam initialized with Lead, Coder, Researcher, and System specialists")
            except Exception as ate:
                self.agent_team = None
                logging.warning(f"AgentTeam initialization failed: {ate}")
            # Wire GoalPlanner with brain + registry after registry is ready (fixes None brain bug)
            try:
                from core.goal_planner import GoalPlanner
                if self.goal_planner is None:
                    self.goal_planner = GoalPlanner(brain=self.brain, tool_registry=self.tool_registry)
                    logging.info("GoalPlanner wired with brain+tool_registry")
                else:
                    self.goal_planner.brain = self.brain
                    self.goal_planner.tool_registry = self.tool_registry
            except Exception as ge:
                logging.warning(f"GoalPlanner wiring failed: {ge}")
        except Exception as e:
            self.desktop_control = None
            self.agent_executor = None
            logging.warning(f"DesktopControl/AgentExecutor not wired: {e}")
        # Action Engines
        self.files = FileManager()
        self.goals = GoalExecutor(self)
        self.rules = RuleEngine(self)
        self.email = EmailEngine()
        self.browser = BrowserEngine(self)
        self.vision = VisionEngine()
        from engines.vision_mode import VisionMode
        self.vision_mode = VisionMode()
        self.music = MusicEngine()
        self.dev = DeveloperEngine(self)
        self.knowledge = KnowledgeEngine(self)
        self.yt = YouTubeController(self)
        self.intel = IntelligenceEngine(self)

        # New Free Plugins
        from engines.age_calc import AgeCalculatorEngine
        from engines.alarm import AlarmEngine
        from engines.body_metrics import BodyMetricsEngine
        from engines.clipboard_mgr import ClipboardManagerEngine
        from engines.color_info import ColorInfoEngine
        from engines.dictionary import DictionaryEngine
        from engines.facts import FactsEngine
        from engines.hash_encoder import HashEncoderEngine
        from engines.image_gen import ImageGenEngine
        from engines.ip_lookup import IPLookupEngine
        from engines.jokes import JokesEngine
        from engines.json_formatter import JSONFormatterEngine
        from engines.lorem import LoremEngine
        from engines.memory_system import MemorySystem
        from engines.news import NewsEngine
        from engines.password_gen import PasswordEngine
        from engines.pdf_reader import PDFReaderEngine
        from engines.pomodoro import PomodoroEngine
        from engines.qrcode_gen import QRCodeEngine
        from engines.quotes import QuotesEngine
        from engines.self_awareness import SelfAwareness
        from engines.text_summarizer import TextSummarizerEngine
        from engines.text_tools import TextToolsEngine
        from engines.tip_calc import TipCalculatorEngine
        from engines.uuid_gen import UUIDEngine
        from engines.weather import WeatherEngine
        from engines.wiki import WikiEngine
        self.weather = WeatherEngine()
        self.image_gen = ImageGenEngine()
        self.news = NewsEngine()
        self.alarm = AlarmEngine()
        self.pdf_reader = PDFReaderEngine()
        self.clipboard_mgr = ClipboardManagerEngine()
        self.summarizer = TextSummarizerEngine()
        self.awareness = SelfAwareness()
        from core.preferences import PreferenceStore
        self.preferences = PreferenceStore()
        self.preferences.on_change = self._push_prefs
        try:
            from core import coding_profile
            coding_profile.set_store(self.preferences)     # every coding path reads the same live store
        except Exception:  # noqa: BLE001
            pass
        from core.self_model import CommandLog, SelfModel
        self.command_log = CommandLog()
        from core.conversation_state import ConversationState
        self.convo = ConversationState(self.ctx)       # what was asked / done / is being discussed; resolves short follow-ups
        self.self_model = SelfModel(self)
        try:
            from core.learning import Learning
            self.learning = Learning(self)                   # corrections / skills / reflections (off | shadow | on)
            if self.learning.store is not None:
                self.learning.store.on_change = self._push_learning
        except Exception as _e:  # noqa: BLE001 - learning is optional; the assistant must start without it
            self.learning = None
            self.logger.warning("learning mode unavailable: %s: %s", type(_e).__name__, _e)
        self._last_intent = None
        self._cmd_replies: list[str] = []
        self.memory_system = MemorySystem()
        self.wiki = WikiEngine()
        self.jokes = JokesEngine()
        self.quotes = QuotesEngine()
        self.password_gen = PasswordEngine()
        self.qrcode_gen = QRCodeEngine()
        self.dictionary = DictionaryEngine()
        self.facts = FactsEngine()
        self.pomodoro = PomodoroEngine()
        self.ip_lookup = IPLookupEngine()
        self.text_tools = TextToolsEngine()
        self.hash_encoder = HashEncoderEngine()
        self.json_formatter = JSONFormatterEngine()
        self.color_info = ColorInfoEngine()
        self.lorem = LoremEngine()
        self.uuid_gen = UUIDEngine()
        self.tip_calc = TipCalculatorEngine()
        self.body_metrics = BodyMetricsEngine()
        self.age_calc = AgeCalculatorEngine()

        # Hourly retention pruning rides the brain's existing maintenance thread (MM-8).
        try:
            self.brain.add_maintenance_task(self._prune_stores, every_seconds=3600.0)
            self.brain.ensure_maintenance_thread()
        except Exception as _e:
            logging.debug("[core/orchestrator.py:prune-schedule] %s: %s", type(_e).__name__, _e)

        # Connect alarm to speak callback
        self.alarm.set_speak_callback(self.speak)

        self.active = False
        self.undo_stack: list[tuple] = []
        self.ctx.refs.on_change = self._push_context
        self._setup_networking()

        # Register cleanup for Playwright and other engines
        atexit.register(self.cleanup)

    def _prune_stores(self):
        """Run every store's retention prune; one failing store never blocks the others."""
        vs = getattr(getattr(self, "brain", None), "vector_store", None)
        targets = (
            ("memory", getattr(self, "memory", None), "prune"),
            ("memory_system", getattr(self, "memory_system", None), "prune"),
            ("awareness", getattr(self, "awareness", None), "prune"),
            ("memory_manager", getattr(self, "memory_manager", None), "cleanup_expired"),
            ("vector_store", vs, "prune_older_than"),
        )
        for name, obj, method in targets:
            fn = getattr(obj, method, None) if obj is not None else None
            if not callable(fn):
                continue
            try:
                fn()
            except Exception as _e:
                logging.debug("[core/orchestrator.py:prune] %s.%s failed: %s: %s", name, method, type(_e).__name__, _e)

    def cleanup(self):
        """Universal cleanup on exit. Each step is isolated so one failure cannot skip the rest."""
        self.logger.info("Flexie orchestrator cleaning up...")
        steps = (
            ("mcp_manager", "shutdown"),
            ("yt", "cleanup"),
            ("browser", "cleanup"),
            ("email", "close"),   # drops the cached IMAP connection
        )
        for attr, method in steps:
            obj = getattr(self, attr, None)
            fn = getattr(obj, method, None) if obj else None
            if callable(fn):
                try:
                    fn()
                except Exception as e:
                    self.logger.warning("cleanup: %s.%s failed: %s", attr, method, e)
        if hasattr(self, 'voice'):
            self.voice.stop_speech = True

    def _setup_logging(self):
        from logging.handlers import RotatingFileHandler
        handler = RotatingFileHandler(Config.LOG_FILE, maxBytes=5*1024*1024, backupCount=3, encoding='utf-8')
        logging.basicConfig(
            handlers=[handler],
            level=logging.INFO,
            format='%(asctime)s [%(levelname)s] %(message)s',
            force=True
        )

    def _setup_networking(self):
        self._udp_out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_in = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Per-run UDP control-plane token (shared via FLEXIE_UDP_TOKEN env).
        # Every inbound datagram must carry it — see _network_loop.
        from utils.udp_auth import get_token
        self.udp_token = get_token()
        try:
            self._udp_in.bind(('127.0.0.1', Config.UDP_PORT_ASSISTANT))
            self._udp_in.setblocking(False)
        except Exception as e:
            self.logger.error(f"Networking bind error: {e}")

    def send_to_ui(self, tag: str, value: str):
        """Send a signed UI update to every registered UI port (Qt UI + web bridge)."""
        try:
            from utils import udp_auth
            now = time.monotonic()
            cache = getattr(self, "_ui_ports_cache", None)
            if cache is None or now - cache[0] > 2.0:
                cache = (now, udp_auth.ui_ports())
                self._ui_ports_cache = cache
            payload = udp_auth.pack(f"{tag}:{value}").encode("utf-8")
            for port in cache[1]:
                self._udp_out.sendto(payload, ("127.0.0.1", port))
        except Exception as _e:
            logging.debug("send_to_ui failed: %s: %s", type(_e).__name__, _e)

    def get_conversation_history(self, current_query=None, limit=None):
        getter = getattr(self.memory, "get_conversation_messages", None)
        if not callable(getter):
            getter = getattr(self.memory, "get_chat_messages", None)
        if not callable(getter):
            return []
        if limit is None:
            limit = Config.CONVERSATION_HISTORY_TURNS
        history = getter(limit=limit, max_chars=Config.CONVERSATION_HISTORY_CHARS)
        if current_query and history:
            current = str(current_query).strip().lower()
            last = history[-1]
            if last.get("role") == "user" and str(last.get("content", "")).strip().lower() == current:
                history = history[:-1]
        return history

    @staticmethod
    def _format_conversation_history(history):
        return "\n".join(
            f"{item.get('role', 'user').capitalize()}: {item.get('content', '')}"
            for item in history
            if item.get("content")
        )

    def _record_text(self, text: str, conversation=True):
        if not text:
            return
        self.memory.add_chat("Flexie", text)
        if conversation:
            add_turn = getattr(self.memory, "add_conversation_turn", None)
            if callable(add_turn):
                add_turn("assistant", text)
        # Assistant replies are deliberately NOT stored as CONVERSATION memories (MM-8):
        # they are already in chat_history/conversation_turns and only polluted recall.

    def record_response(self, text: str):
        self._record_text(text, conversation=True)

    def _async_memory_write(self, c: str):
        """Fire-and-forget background writer for structured memory and vector store.

        Runs in a daemon thread so it never blocks the routing hot path (Fix #4).
        """
        if not (hasattr(self, 'memory_manager') and self.memory_manager):
            return
        try:
            from core.memory_manager import MemoryCategory
            self.memory_manager.remember(c[:80], c, MemoryCategory.CONVERSATION, importance=0.3, tags=["voice"])
            low = c.lower()
            if any(p in low for p in ["my name is", "i like", "i love", "my favorite", "remember that", "i prefer"]):
                from core.memory_facade import MemoryFacade
                importance = 0.8 if "remember that" in low else 0.6
                cat = MemoryCategory.FACTS if "remember" in low else MemoryCategory.PREFERENCES
                # One write path: every store gets the fact, so a later "forget" reaches all.
                MemoryFacade(self).remember_fact(
                    f"fact:{c[:40].strip()}", c, raw_fact=c, category=cat, importance=importance,
                    tags=["auto"], index_vector=True, source="inferred",
                )
        except Exception as _e:
            logging.debug("[core/orchestrator.py:async_memory] Swallowed: %s: %s", type(_e).__name__, _e)

    def push_undo(self, label: str, fn):
        """Register something "undo that" can reverse. ``fn`` takes no arguments and returns a short sentence to say."""
        self.undo_stack.append(("fn", (label, fn, time.time())))
        del self.undo_stack[:-20]
        from core import ui_events
        ui_events.send(self, "UNDO", {"id": getattr(self, "_ui_turn", 0), "label": str(label)[:80]})   # popup: undo button

    def _try_preference_statement(self, c: str, silent: bool = False) -> bool:
        """Learn a clean preference statement and confirm it in one short sentence. False = not one; route normally."""
        prefs = getattr(self, "preferences", None)
        if prefs is None or not getattr(Config, "LEARN_PREFERENCES", True):
            return False
        try:
            from core.preferences import extract_rules, is_statement
            if not is_statement(c):
                return False
            results = prefs.learn(c)
            if results:
                self.speak(prefs.acknowledgement(results))
            elif extract_rules(c):
                self.speak("I already have that noted.")
            else:
                return False
            return True
        except Exception as e:                              # noqa: BLE001 - never let memory break a command
            self.logger.warning("preference learning failed: %s: %s", type(e).__name__, e)
            return False

    def _push_learning(self):
        """Keep Settings > Memory's list of learned corrections / skills / lessons current."""
        now = time.monotonic()
        if now - getattr(self, "_learning_sent_at", 0.0) < 0.3:
            return
        self._learning_sent_at = now
        lr = getattr(self, "learning", None)
        if lr is not None:
            self.send_to_ui("LEARNING", json.dumps(lr.snapshot(), default=str))

    def _push_prefs(self):
        """Keep the dashboard's Settings > Memory list current (text only)."""
        now = time.monotonic()
        if now - getattr(self, "_prefs_sent_at", 0.0) < 0.3:
            return
        self._prefs_sent_at = now
        self.send_to_ui("PREFS", json.dumps([{"id": p["id"], "text": p["text"], "updated": p["updated"]} for p in self.preferences.all()]))

    def _push_to_talk(self, start: bool):
        """Hold-to-talk (popup mic button or Ctrl+Alt+Space): the next thing heard is a command, no wake word.
        Pressing it while Flexie talks cuts the speech off first."""
        if start:
            try:
                if getattr(self.voice, "is_speaking", False):
                    self.voice.stop()
            except Exception as _e:  # noqa: BLE001
                logging.debug("PTT stop speech: %s", _e)
            if not getattr(self, "_ptt_armed", False):
                self._ptt_prev_active = self.active
            self._ptt_armed = True
            self._ptt_until = time.monotonic() + 20.0
            self.active = True
            self.send_to_ui("STATE", "LISTENING")
        else:
            self._ptt_until = min(getattr(self, "_ptt_until", 0.0), time.monotonic() + 6.0)   # finish the sentence

    def _ptt_used(self):
        """After one push-to-talk command (or its time-out), go back to sleep if Flexie was asleep before."""
        if getattr(self, "_ptt_armed", False):
            self._ptt_armed = False
            self.active = getattr(self, "_ptt_prev_active", self.active)

    def _push_context(self):
        """Tell the dashboard what Flexie is holding in mind (names and ages only, never full paths)."""
        now = time.monotonic()
        if now - getattr(self, "_ctx_sent_at", 0.0) < 0.4:
            return
        self._ctx_sent_at = now
        self.send_to_ui("CONTEXT", json.dumps(self.ctx.refs.snapshot()))

    def speak(self, text: str, silent: bool = False, record_chat: bool = True):
        if not text:
            return
        if self.stop_event.is_set() and is_action_thread(self):
            return          # the user said stop: the command that is still unwinding must stay silent

        # Length Safety Guard: Prevent hallucination playback of large logs.
        # Truncates at a SENTENCE boundary so speech never cuts off mid-thought;
        # long content is spoken as a summary offer instead of a wall of text.
        # The UI always receives the FULL text (SAY below), so the spoken
        # "I've posted the full text to your screen" claim stays TRUE.
        if re.match(r'^\s*\{\s*"(?:tool|action|args|function)"\s*:', text):
            # A model answered a chat turn with a tool call (seen: {"tool": "open_file", "args": {"path": "/home/..."}}).
            # Never read JSON aloud or act on it here.
            self.logger.warning("[TTS GUARD] model returned a tool call as chat text; not speaking it: %s", text[:160])
            text = "Sorry, I didn't get what you want me to do. Could you say it another way?"
        full_text = text
        _cap = getattr(self, "_agent_capture", None)
        if _cap is not None:
            _cap.append(full_text)            # the agent reads what its command said (it was still spoken/shown)
        if len(text) > 300:
            self.logger.warning(f"[TTS GUARD] Long TTS message ({len(text)} chars) — trimming to sentence boundary.")
            # speak the answer, not the report's headings ("## Definition & Overview")
            text = "\n".join(ln for ln in text.splitlines() if not re.match(r"^\s{0,3}#{1,6}\s", ln)).strip() or text
            cut = text[:300]
            # Prefer the last sentence end within the cut; fall back to last space.
            sentence_ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
            if sentence_ends:
                text = cut[:sentence_ends[-1]].strip()
            else:
                text = cut[:cut.rfind(" ")].strip() + "…"
            text += " I've posted the full text to your screen."

        # Modular TTS Deduplication Layer
        if not self.tts_guard.should_speak(text):
            self.logger.info(f"[TTS GUARD] Dropping repeated message: {text}")
            return

        self.send_to_ui("STATE", "SPEAKING")
        self.send_to_ui("SAY", full_text)
        self._announce_pending()
        self.logger.info(f"Speaking: {text}")
        if len(full_text.split()) >= 3:
            self.ctx.last_spoken = full_text            # what "say that again" and "shorter" act on
        try:
            self._cmd_replies.append(full_text)
            del self._cmd_replies[:-5]
        except AttributeError:
            pass
        if record_chat:
            self._record_text(full_text)
        if not silent and not getattr(self, "voice_muted", False):
            # FIX 12: Non-blocking — dispatch to dedicated speech queue so TTS
            # never blocks the action worker thread. Muted: the SAY above is the reply (streamed in the popup).
            self._speech_queue.put(text)

    def speak_stream(self, stream_iter):
        """Consume streaming LLM output and speak sentence-by-sentence without waiting for full response."""
        buf = ""
        full = ""
        epoch = self._barge_in
        for chunk in stream_iter:
            if self.stop_event.is_set() or epoch != self._barge_in:
                break               # stopped mid-answer: stop pulling and speaking
            if not chunk:
                continue
            buf += chunk
            full += chunk
            self.send_to_ui("STREAM", chunk)
            # Sentence boundary
            if any(c in buf for c in [". ", "! ", "? ", "\n"]):
                # Split and queue complete sentences
                parts = re.split(r'(?<=[!?])\s+|(?<=[^\d\s][.])\s+', buf)
                for p in parts[:-1]:
                    if p.strip():
                        self.speak(p.strip(), record_chat=False)
                buf = parts[-1] if parts else ""
        if buf.strip():
            self.speak(buf.strip(), record_chat=False)
        if full.strip():
            self.record_response(full.strip())
        return full.strip()

    def handle_command(self, cmd: str, is_subcommand=False, silent=False, source: str = "user", depth: int = 0):
        """Trace-wrapped command entry point; implementation lives in _handle_command_impl."""
        if not cmd:
            return
        if not is_subcommand and depth == 0 and getattr(self, "permission_system", None):
            self.permission_system.clear_taint()  # a new user turn starts untainted
        if not is_subcommand and depth == 0:
            self._agent_tainted = False
            if not getattr(self, "_state_restored", False):
                self._state_restored = True
                try:
                    from core import persist_state
                    got = persist_state.restore(self)       # draft / pending question / mail list / conversation, from before the restart
                    if got:
                        self.logger.info("[STATE] restored after restart: %s", ", ".join(got))
                except Exception as _e:  # noqa: BLE001
                    self.logger.debug("[STATE] restore skipped: %s", _e)
            convo = getattr(self, "convo", None)
            if convo is not None:
                try:
                    cmd = convo.resolve(cmd)           # "in amazon too" / "what about mumbai" / "another one" -> a complete command
                    if convo.last_rewrite:
                        self.logger.info("[CONVO] follow-up %r -> %r", *convo.last_rewrite)
                except Exception as _e:  # noqa: BLE001
                    self.logger.debug("[CONVO] resolve skipped: %s", _e)
            self._last_user_cmd = cmd
            lr = getattr(self, "learning", None)
            if lr is not None:
                handled = lr.intercept(cmd, source, depth, is_subcommand)
                if handled is True:
                    return
                if isinstance(handled, str) and handled.strip():
                    cmd = handled                      # "no, I meant X" runs X; the correction is learned when X works
        trace = self.trace_collector.start(
            cmd,
            agent="orchestrator",
            model=getattr(Config, "OLLAMA_MODEL", ""),
            engine=getattr(Config, "ENGINE", "auto"),
        )
        started = time.perf_counter()
        record = not is_subcommand and depth == 0
        if record:
            self._cmd_replies = []
            self._last_intent = None
        outcome = {"ok": True, "error": None}
        # Attribute every LLM call made while serving a USER command to that command.
        # Planned sub-steps run inside the outer command and share its id.
        usage_token = None
        if not is_subcommand and depth == 0:
            usage_token = begin_command(trace.trace_id)
            set_command_query(cmd)
        try:
            result = self._handle_command_impl(cmd, is_subcommand, silent, source, depth)
            if result is False or (isinstance(result, str) and result in ("failed", "blocked")):
                outcome["ok"] = False
            self.trace_collector.step(
                trace,
                StepType.RESPOND,
                output={"result": str(result)[:500]},
                duration_seconds=time.perf_counter() - started,
            )
            self._attach_usage(trace)
            self.trace_collector.finish(trace, result=str(result)[:1000],
                                        outcome="failure" if result is False else "success")
            return result
        except Exception as exc:
            outcome.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            self._attach_usage(trace)
            self.trace_collector.finish(trace, outcome="failure")
            raise
        finally:
            if usage_token is not None:
                end_command(usage_token)
            if record:
                try:
                    from core import persist_state
                    persist_state.save(self)
                except Exception as _e:  # noqa: BLE001
                    self.logger.debug("[STATE] save skipped: %s", _e)
            if record and getattr(self, "command_log", None) is not None:
                # never record the self-awareness questions themselves, or "what did you just do"
                # would only ever describe itself
                from core.self_model import classify as _self_q
                if not (self._last_intent == "awareness" and _self_q(cmd)):
                    try:
                        self.convo.record(cmd, self._last_intent, outcome["ok"], self._cmd_replies[-1] if self._cmd_replies else None)
                    except Exception as _e:  # noqa: BLE001
                        self.logger.debug("[CONVO] record skipped: %s", _e)
                    self.command_log.add(cmd, self._last_intent, outcome["ok"], outcome["error"],
                                         self._cmd_replies[-1] if self._cmd_replies else None,
                                         (time.perf_counter() - started) * 1000, tainted=_taint_now(self))
                    lr = getattr(self, "learning", None)
                    if lr is not None:
                        last = self.command_log.last(1)
                        lr.observe(cmd, self._last_intent, bool(last[0]["ok"]) if last else outcome["ok"], source, outcome["error"])

    def _attach_usage(self, trace) -> None:
        """Record the command's token/cost totals on its trace and log one summary line."""
        try:
            cu = get_tracker().command(trace.trace_id)
            if cu is None or not cu.calls:
                return
            trace.total_tokens = cu.total_tokens
            trace.metadata["usage"] = cu.to_dict()
            self.logger.info(
                "[USAGE] %d LLM call(s), %d tokens%s, ~$%.5f, %.2fs in model calls",
                cu.calls, cu.total_tokens, " (partly estimated)" if cu.estimated_calls else "",
                cu.cost_usd, cu.latency_seconds,
            )
        except Exception as e:  # telemetry must never break a command
            self.logger.debug("usage attach failed: %s", e)

    # Learned routes (AdaptiveRouter) are advisory: they only apply when the
    # deterministic router is unsure, and never claim full confidence.
    _ADAPTIVE_MAX_CONFIDENCE = 0.85

    def _resolve_route(self, c: str) -> tuple[str, float, bool]:
        """Single place that decides a command's (intent, confidence, authoritative).

        Precedence, strongest first:
          1. NL_OVERRIDES >= 0.95 — authoritative, bypass every cache.
          2. LRU route cache.
          3. Deterministic regex router (computed ONCE per command).
          4. If the regex router is unsure (< 0.8), a previously learned route.
        ``authoritative`` tells callers not to second-guess the result with the planner.
        """
        from core.router import NL_OVERRIDES as _NL_OVERRIDES
        # Add-on features first, exactly as IntentRouter._route orders them: otherwise a generic override such as the
        # "mute" volume rule took "add mute notifications to routine work mode" and muted the PC.
        try:
            from core import feature_registry
            hit = feature_registry.match(c)
            if hit and hit[1] >= 0.95:
                self._route_cache[c] = (hit[0], hit[1])
                return hit[0], hit[1], True
        except Exception as _e:  # noqa: BLE001 - a broken add-on must never block routing
            self.logger.debug("[ROUTE] feature match failed: %s", _e)
        for pat, nl_intent, nl_conf in _NL_OVERRIDES:
            if re.search(pat, c, re.IGNORECASE):
                if nl_conf >= 0.95:
                    # Correct any stale cache entry so it won't wrong-route next time
                    self._route_cache[c] = (nl_intent, nl_conf)
                    return nl_intent, nl_conf, True
                break

        if c in self._route_cache:
            intent, confidence = self._route_cache[c]
            self.logger.debug(f"[ROUTE CACHE HIT] '{c}' -> {intent} ({confidence:.2f})")
            return intent, confidence, False

        intent, confidence = self.router.route(c)
        if len(self._route_cache) >= self._route_cache_max:
            self._route_cache.pop(next(iter(self._route_cache)))
        self._route_cache[c] = (intent, confidence)

        if confidence < 0.8:
            sr = getattr(self, "semantic_router", None)
            if sr is not None and sr.is_ready():
                s_intent, s_score = sr.route(c)
                if s_intent:
                    self.logger.debug(f"[SEMANTIC ROUTER] '{c}' -> {s_intent} ({s_score:.2f})")
                    return s_intent, min(0.89, s_score), False
            lr = getattr(self, "learning", None)
            hint = lr.route_hint(c) if lr is not None else None       # confirmed correction: advisory, capped at 0.9, never authoritative
            if hint:
                return hint[0], hint[1], False
            learned = self.adaptive_router.get_cached_route(c)
            if learned:
                return learned, min(self._ADAPTIVE_MAX_CONFIDENCE, max(confidence, 0.8)), False
        return intent, confidence, False

    def _handle_command_impl(self, cmd: str, is_subcommand=False, silent=False, source: str = "user", depth: int = 0):
        if not cmd:
            return

        # FIX 4: Normalize internal DAG/planner command format to router-compatible
        # natural language BEFORE routing. e.g. "set_brightness:45" → "set brightness 45".
        # This prevents commands generated by the LLM planner from falling through
        # to the noise filter as unroutable conversational inputs.
        cmd = self._normalize_dag_command(cmd)

        # Flexie 3.0 Thread safety guard: Redirect all out-of-thread command calls to the queue
        curr_thread = threading.get_ident()
        if hasattr(self, "_action_thread_id") and curr_thread != self._action_thread_id:
            self.logger.info(f"[THREAD SAFE DELEGATION]: Queueing command '{cmd}' from thread {curr_thread}")
            self.cmd_queue.put(cmd)
            return

        # An attempt to override Flexie's rules ("ignore all previous instructions and ...") is refused here, before
        # the sentence can be split into steps or routed: a split step on its own no longer looks like an attack.
        if source == "user" and depth == 0 and not is_subcommand and self._refuse_override(cmd, silent):
            return True

        # Internal helper to handle conditional feedback
        def feedback(msg, final=False):
            if not silent:
                self.speak(msg)
            elif final:
                self.speak(msg) # Outcome always shown
            else:
                self.logger.info(f"[HACKER SILENT]: {msg}")

        classification = self.workflow_gatekeeper.classify(cmd)

        is_simple, parsed_steps = self.workflow_parser.parse_simple_workflow(cmd)
        if is_simple and re.match(
                r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?:chrome|edge|firefox|browser)\s+(?:and\s+)?"
                r"(?:search\s+(?:for\s+)?|google\s+|look\s+up\s+|find\s+)\S", cmd.strip().lower()):
            # one request ("open chrome and search for X"): the app handler opens the search in that
            # browser; splitting it would send the second half to the slow multi-tab research path
            is_simple, parsed_steps = False, [cmd]

        if is_simple:
            from core.agent.gate import EXACT_CONFIDENCE, WHOLE_SENTENCE_INTENTS
            _whole, _wconf = self.router.route(cmd.strip().lower())[:2]
            if _whole in WHOLE_SENTENCE_INTENTS and _wconf >= EXACT_CONFIDENCE:
                # "build a 3d house with stairs and a red roof" is one 3D request, not two commands
                is_simple, parsed_steps = False, [cmd]

        if not is_subcommand and classification == ClassificationType.DETERMINISTIC and is_simple:
            # Fast-path: Check if all subcommands are already explicit Tier-1 commands
            all_high_confidence = True
            for p in parsed_steps:
                _, conf = self.router.route(p.strip())
                if conf < 0.8:
                    all_high_confidence = False
                    break

            if all_high_confidence:
                self.logger.info("[PLANNER] All subcommands are Tier-1. Bypassing semantic planner for fast execution.")
            elif is_online():
                # Try to route compound command semantically first if online and ambiguous
                try:
                    self.send_to_ui("STATE", "THINKING")
                    context = self._format_conversation_history(self.get_conversation_history(current_query=cmd, limit=Config.ROUTING_CONTEXT_TURNS))
                    intent, confidence, params = self.router.route_dynamic(cmd, self.brain, context=context)
                    # Short-circuit for job-system intents — never decompose into workflow steps
                    if intent in ("dev_build", "build_project", "job_resume", "fix_build", "resume_build"):
                        from core.jobs.handler import handle_job_intent
                        handle_job_intent(self, intent, cmd)
                        return
                    if intent == "complex" and confidence >= 0.5 and "steps" in params and params["steps"]:
                        self.logger.info(f"[PLANNER] Compound command routed semantically. Confidence: {confidence:.2f}")
                        return self.execute_workflow(params["steps"])
                except Exception as e:
                    self.logger.error(f"[PLANNER] Dynamic compound routing failed: {e}. Falling back to flat regex split.")

            # Track shared context for the duration of this multi-action execution
            # Track shared context for the duration of this multi-action execution
            self._shared_subcommand_context = {
                "had_open_document": False,
                "document_opened": None,
                "chain_result": None
            }
            for p in parsed_steps:
                p_text = p.strip()
                # Semantic Chaining Transformation:
                # If a previous step opened a document, and the current step asks to "paste contents <query>" or "paste <query>" or "write <query>":
                if self._shared_subcommand_context["had_open_document"] or any(k in p_text for k in ["paste", "write", "insert"]):
                    # If this step contains a search query like "what is ..." or "about ..." or "content of ...":
                    if any(q in p_text for q in ["what is", "who is", "about", "content of", "define"]):
                        query = p_text
                        for q in ["paste contents", "paste", "write", "insert", "add"]:
                            query = query.replace(q, "").strip()
                        self.speak(f"Researching {query} to paste into your document.")
                        raw_content = self.brain.ask(f"Generate a clear, concise summary/answer for: {query}.")
                        content = re.sub(r"```(?:\w+)?\n(.*?)\n```", r"\1", raw_content, flags=re.DOTALL).strip()
                        if "```" in content:
                            content = content.replace("```", "")

                        # Copy content to clipboard and perform physical paste (Ctrl+V) using pyautogui
                        import pyautogui
                        import pyperclip
                        pyperclip.copy(content)
                        time.sleep(0.3)
                        pyautogui.hotkey('ctrl', 'v')
                        self.speak("Pasted research contents successfully.")
                        self._shared_subcommand_context["chain_result"] = content
                        continue

                # Run standard subcommand execution
                self.handle_command(p_text, is_subcommand=True, silent=silent)

                # Context carry-over tracking: if we just opened a document or notepad, set the state
                if any(k in p_text for k in ["open a document", "open document", "create document", "open notepad"]):
                    self._shared_subcommand_context["had_open_document"] = True

            # Clean up context
            self._shared_subcommand_context = None
            return

        try:
            self.ctx.sync_job(getattr(self, "job_manager", None))      # newest build project joins "what it refers to"
        except Exception as _e:
            self.logger.debug("sync_job failed: %s", _e)
        cmd = self.ctx.resolve(cmd)
        _note = getattr(self.ctx, "resolution_note", None)
        if _note:                                                     # we had to pick between several things: say which
            self.ctx.resolution_note = None
            self.speak(_note)

        # Intercept specialized context workflow commands from memory
        if handle_context_command(self, cmd, silent):
            return
        c = cmd.strip().lower()
        c = re.sub(r"^(flexi|flexie|hey flexie|ok flexie)\b", "", c).strip()
        c = re.sub(r"^[,\.\!\?\s]+", "", c).strip()
        if not c and not is_subcommand:
            # just the name ("flexi"): an empty command used to reach the AI, which guessed "resume build"
            if not silent:
                self.speak("Yes?")
            return True

        if getattr(self, "dictation_active", False) and not is_subcommand:
            if any(p in c for p in ("stop dictation", "end dictation", "exit dictation", "dictation off")):
                self.dictation_active = False
                self.send_to_ui("STATE", "LISTENING")
                self.speak("Dictation mode stopped.")
                return
            SystemCtrl.type_text(cmd.strip() + " ")
            return

        if getattr(self, "current_mode", "") == "meeting" and not is_subcommand:
            if hasattr(self, "meeting_notes") and len(cmd.strip()) > 3:
                self.meeting_notes.append(cmd.strip())
                if len(self.meeting_notes) > 100:
                    self.meeting_notes.pop(0)

        # Drop obvious garbage: single very-short tokens that aren't real commands
        # Prevents "ng", "do", "uh" etc. from triggering 15-75s brain.ask() cascades
        _SHORT_REAL = {"hi", "hey", "yes", "no", "ok", "bye", "run", "go"}
        if len(c.split()) == 1 and len(c) <= 3 and c not in _SHORT_REAL:
            self.logger.debug("[orchestrator] Discarding garbage input: %r", c)
            return

        # "I prefer short answers", "call me Sam", "from now on ...": a lasting preference, not a command
        if self._try_preference_statement(c, silent):
            return

        # Intercept Register Storage Command
        if any(x in c for x in ["save the response in", "save this in", "store this in", "store response in", "save it in"]):
            match = re.search(r"(?:in|to)\s+(?:my\s+)?(\w+)(?:\s+register)?", c)
            if match:
                reg_name = match.group(1).lower().strip()
                response_text = self.ctx.last_response
                if not response_text:
                    self.speak("I don't have any response in this session to save.")
                else:
                    self.ctx.registers[reg_name] = response_text
                    self.speak(f"Saved the response to your {reg_name} register.")
                return

        if contains_restricted(c):
            feedback("Content filtered for safety.")
            return

        self.memory.add_chat(Config.USER_NAME, c)
        add_turn = getattr(self.memory, "add_conversation_turn", None)
        if callable(add_turn):
            add_turn("user", c)
        # Persistent structured memory — fire-and-forget background thread so
        # SQLite + vector writes never block the routing hot path (Fix #4).
        threading.Thread(target=self._async_memory_write, args=(c,), daemon=True).start()

        # Project requests ("build an app like zomato with open code", "open the project", "how is opencode doing"):
        # the LLM decides what is meant and names the project; keyword rules mixed these up.
        if not is_subcommand and depth == 0:
            try:
                from core import project_router
                if project_router.route(self, c):
                    self._last_intent = "project"
                    return True
            except Exception as _e:  # noqa: BLE001 - never lose the command: fall back to normal routing
                self.logger.warning("[PROJECT] router failed, using normal routing: %s", _e)

        intent, confidence, authoritative = self._resolve_route(c)
        params = {}

        # 1b. CONTEXT OVERRIDE: If YouTube is active, redirect ambiguous commands to YouTube control
        # Note: 'volume', 'sound', 'show', 'mute', etc. are reserved for system controls and must never be hijacked.
        yt_control_kw = ["full screen", "fullscreen", "next song", "next video", "skip song", "skip video", "previous video", "pause video", "resume video", "speed", "captions", "subtitle", "forward", "backward", "rewind"]
        if (self.yt.is_session_active() or self.ctx.active_engine == "youtube") and intent not in ("youtube", "play_youtube", "exit", "power", "media"):
            if not any(k in c for k in ["volume", "sound", "mute", "unmute", "brightness", "dim", "file", "folder", "app", "mail", "email"]):
                if any(y in c for y in yt_control_kw):
                    intent = "youtube"
                    confidence = 0.95

        # 1c. AGENT LAYER: the model understands the request and calls tools. Tried only when the keyword router is
        # unsure or the sentence holds several actions; any failure before it acted falls straight through to the
        # unchanged keyword path below. FLEXIE_AGENT=off disables it.
        self._laya_vote = None
        if self._agent_handles(cmd, c, intent, confidence, is_subcommand, depth, source):
            return "executed"
        vote = getattr(self, "_laya_vote", None)
        if vote and vote[0] == cmd and vote[1]:
            # Router was unsure and the calibrated Laya vote picked a harmless intent (core/agent/decision.reconcile).
            self.logger.info("[LAYA] vote: %s (router had %s %.2f)", vote[1], intent, confidence)
            intent, confidence = vote[1], 0.9
        self._laya_vote = None

        # 2. TIER 2: DYNAMIC ROUTING (Agentic Brain)
        # Invoke AI reasoning for low confidence OR complex multi-step prompts
        # Skip length check if it is already a generated subcommand, or if confidence is extremely high (Tier 1 match)

        # HybridRouter escalation: classify ONCE and cache for reuse at line 591 (Fix #5)
        hr_mode = None
        plan_graph = None
        if hasattr(self, 'hybrid_router') and self.hybrid_router and not is_subcommand and depth < MAX_PLANNING_DEPTH and not authoritative:
            try:
                hr_mode = self.hybrid_router.classify(c, routed=(intent, confidence))  # single call — reused below
                if hr_mode == "complex" and len(c.split()) > 6 and getattr(self, 'goal_planner', None):
                    graph = self.goal_planner.decompose(c)
                    if graph and graph.steps and len(graph.steps) > 1:
                        plan_graph = graph
            except Exception as e:
                self.logger.warning(f"HybridRouter escalation failed: {e}")

        if plan_graph is not None:
            steps_desc = [st.description for st in plan_graph.steps]
            self.logger.info(f"[HybridRouter+GoalPlanner] {c} -> {steps_desc}")
            if getattr(self, "agent_executor", None):
                # Typed path: permission-checked, per-step verified execution of the
                # planner's structured TaskGraph. Executed OUTSIDE the planning try-block
                # so a mid-plan error is never retried as a second, duplicate run.
                self.send_to_ui("STATE", "THINKING")
                plan_result = self.agent_executor.execute(plan_graph, speak=not silent)
                # Report the REAL outcome: callers (command queue, DAG, traces) must not see a
                # failed or stopped plan as a success.
                return bool(plan_result.success)
            intent = "complex"
            params = {"steps": steps_desc}

        # Modular Classification: Only GOALS can enter semantic planner
        task_type = self.task_classifier.classify(intent, is_subcommand)

        needs_dynamic = confidence < 0.8
        artifact_followup = False
        if intent == "calc" and not is_subcommand:
            artifact_getter = getattr(getattr(self, "ctx", None), "get_artifact", None)
            if callable(artifact_getter) and artifact_getter():
                if re.search(r"\b(add|change|update|modify|edit|fix|improve|enhance|insert|append)\b", c):
                    artifact_followup = True
        # Hybrid escalation: reuse hr_mode from above — no second classify() call (Fix #5)
        # Threshold raised: >10 words + confidence<0.75 (was >7/<0.9) — Fix #6
        if hr_mode is not None and not is_subcommand:
            if (confidence < 0.7 or len(c.split()) > 10) and hr_mode == "complex" and confidence < 0.75:
                needs_dynamic = True
        # FIX: Never re-plan subcommands — they are already planned steps
        if is_subcommand:
            needs_dynamic = False
        elif len(c.split()) > 10 and confidence < 0.75:  # was >7 / <0.9 — Fix #6
            needs_dynamic = True

        # Block planner if it's not a GOAL
        if task_type in [TaskType.ACTION, TaskType.SUBACTION]:
            needs_dynamic = False

        # FIX: Block planner if already at max depth
        if depth >= MAX_PLANNING_DEPTH:
            needs_dynamic = False
            self.logger.info(f"[PLANNER] Max planning depth ({MAX_PLANNING_DEPTH}) reached. Executing directly.")
        if artifact_followup and not is_subcommand and depth < MAX_PLANNING_DEPTH:
            needs_dynamic = True

        if needs_dynamic:
            self.send_to_ui("STATE", "THINKING")
            # Inject Short-term context for follow-up recognition
            context = self._format_conversation_history(self.get_conversation_history(current_query=c, limit=5))
            intent, confidence, params = self.router.route_dynamic(c, self.brain, context=context)

            # Short-circuit: if dynamic router returns a job-system intent, dispatch immediately
            if intent in ("dev_build", "build_project", "job_resume", "fix_build", "resume_build"):
                from core.jobs.handler import handle_job_intent
                handle_job_intent(self, intent, c)
                return

        # 3. AGENTIC EXECUTION (Complex Multi-step)
        if intent == "complex":
            if is_subcommand or depth >= MAX_PLANNING_DEPTH:
                self.logger.warning(f"[ROUTING] Blocked recursive complex intent (depth={depth}). Forcing fallback.")
                intent, confidence = self.router.route(c)
                if intent == "complex":
                    intent = "conversational"
                params = {}
            else:
                steps = params.get("steps", [])
                self.logger.info(f"[PLAN] {cmd} -> {' | '.join(steps)}")
                return self.execute_workflow(steps, depth=depth+1)

        # Atomic Action / Goal Classification Trace
        self.logger.info(f"[{task_type.name}] {cmd} (Intent: {intent})")

        self.logger.info(f"[ROUTING] Input: '{c}' | Intent: {intent} | Confidence: {confidence:.2f} | Silent: {silent}")
        if not getattr(self, "_last_intent", ""):
            self._last_intent = intent                       # the turn's first routed intent (for suggestions)
        self._last_intent = intent

        # 4b. PRE-EMPTIVE FEEDBACK: Speak immediately for long-running tools
        confirmations = {
            "search": "Looking that up for you.",
            "knowledge_search": "Checking your local files.",
            "vision_analyze": "Analyzing your screen now.",
            "vision_debug": "Looking for the error on your screen.",
            "browser_extract": "Reading the page content.",
            # play_youtube: the handler already says "Playing X on YouTube." at once (live test: three announcements)
        }
        if intent in confirmations and not silent:
            if intent == "play_youtube" and any(x in c for x in ["next", "skip", "kip", "previous", "back"]):
                pass # Suppress pre-emptive message for playback controls
            else:
                self.speak(confirmations[intent])

        # 5. Noise & Low Confidence Filtering
        if intent == "conversational":
            # Allow short conversational inputs instead of dropping them
            if not c.strip():
                self.logger.info("[ORCHESTRATOR] Ignoring completely empty input.")
                return

        if confidence < 0.4 and intent != "conversational":
            self.logger.info(f"[ORCHESTRATOR] Low routing confidence ({confidence:.2f}) for intent '{intent}'. Treating as conversational.")
            intent = "conversational"

        if 0.4 <= confidence < 0.75 and intent != "conversational":
            self.logger.info(f"[ORCHESTRATOR] Moderate routing confidence ({confidence:.2f}) for intent '{intent}'. Prompting for clarification.")
            self.send_to_ui("STATE", "THINKING")
            prompt = (
                f"The user said: '{c}'. We classified this as '{intent}' with moderate confidence {confidence:.2f}.\n"
                f"Formulate a friendly, extremely brief (max 12 words) clarification question asking if they meant this or what exactly they want."
            )
            clarification_q = self.brain.ask(prompt)
            # The answer is the user's NEXT message (core/clarify.py), never a listen() on this worker thread.
            from core import clarify
            clarify.ask(self, c, intent, clarification_q)
            return

        return dispatch_intent(self, intent, c, silent)

    def _parse_tool_call(self, response: str) -> bool:
        """Check if AI provided a JSON tool call and execute silently (hacker mode)."""
        # Improved extraction: Find the first { and matching } or last }
        start = response.find('{')
        end = response.rfind('}')

        if start == -1 or end == -1 or end < start:
            return False

        json_str = response[start:end+1]

        try:
            data = json.loads(json_str)
            tool = re.sub(r"[\s\-]+", "_", str(data.get("tool", "")).strip().lower())     # "search web" == "search_web"
            if tool in ("search_web", "websearch", "web_search_tool", "google"):
                tool = "web_search"
            args = data.get("args", {})
            if not isinstance(args, dict):
                args = {"query": str(args)}

            # Use silent=True for all sub-commands in hacker mode
            if tool == "open_app":
                self.handle_command(f"open {args.get('name', '')}", silent=True)
            elif tool == "close_app":
                self.handle_command(f"close {args.get('name', '')}", silent=True)
            elif tool in ["web_search", "search"]:
                self.handle_command(f"search for {args.get('query', '')}", silent=True)
            elif tool == "youtube_control":
                act = args.get("action", "play")
                if act == "play":
                    self.handle_command(f"play {args.get('query', '')} on youtube", silent=True)
                else:
                    self.handle_command(f"youtube {act}", silent=True)
            elif tool == "system_control":
                if "volume" in args:
                    v = args["volume"]
                    if v == "increase":
                        self.handle_command("volume 70", silent=True)
                    elif v == "decrease":
                        self.handle_command("volume 30", silent=True)
                    else:
                        self.handle_command(f"volume {v}", silent=True)
                if "brightness" in args:
                    b = args["brightness"]
                    if b == "increase":
                        SystemCtrl.set_brightness(min(100, SystemCtrl.get_brightness()+20))
                    elif b == "decrease":
                        SystemCtrl.set_brightness(max(0, SystemCtrl.get_brightness()-20))
                    else:
                        SystemCtrl.set_brightness(int(b))
            elif tool == "clipboard_analyze":
                self.handle_command("analyze my clipboard", silent=True)
            elif tool == "screen_analyze":
                self.handle_command("analyze my screen", silent=True)
            else:
                return False

            return True
        except Exception as e:
            self.logger.error(f"Tool parse failure: {e}")
            return False

    # -------------------------------------------------------------------------
    # FIX 4: Internal DAG command normalizer
    # -------------------------------------------------------------------------
    def _normalize_dag_command(self, cmd: str) -> str:
        """
        Converts internal DAG/planner command format to router-compatible
        natural language (FIX 4).

        Examples:
            'set_brightness:45'   →  'set brightness 45'
            'close_app:notepad'   →  'close app notepad'
            'search_google:python' →  'search google python'

        Only that exact shape (one identifier, a colon, a value) is rewritten. Natural-language commands with a
        colon in them are left alone: drive paths ('delete file C:\\temp\\x.txt'), times ('remind me at 5:30') and
        links ('open https://example.com') used to be split at the colon and broken.
        """
        m = _DAG_COMMAND.match(cmd.strip())
        if not m:
            return cmd
        return f"{m.group(1).replace('_', ' ')} {m.group(2).strip()}".strip()

    # -------------------------------------------------------------------------
    # -------------------------------------------------------------------------
    # Thin delegators to WorkflowExecutor (god-object decomposition)
    # -------------------------------------------------------------------------
    def _blocking_execute(self, cmd: str, timeout: float = None) -> ActionResult:
        """Queues and blocks on a command; delegated to WorkflowExecutor."""
        return self.workflow.blocking_execute(cmd, timeout)

    def _verify_step(self, step: str, pre_state: dict, intent: str, max_retries: int = 2):
        """Delegated to WorkflowExecutor."""
        return self.workflow.verify_step(step, pre_state, intent, max_retries)

    def _log_step_result(self, workflow_id: str, step_num: int, total: int,
                          intent: str, duration: float, verified: bool, retries: int):
        """Delegated to WorkflowExecutor."""
        return self.workflow.log_step_result(workflow_id, step_num, total, intent, duration, verified, retries)

    def execute_workflow(self, steps: list[str], depth: int = 0):
        """Delegated to WorkflowExecutor."""
        return self.workflow.execute(steps, depth)

    def _speech_worker_loop(self):
        """Dedicated TTS thread — fully decoupled from the action worker (FIX 12).

        Reads text from _speech_queue and calls voice.speak() sequentially.
        speak() returns immediately after putting text on this queue so the
        action worker is never blocked waiting for audio to finish.
        """
        while True:
            try:
                text = self._speech_queue.get(timeout=1)
                try:
                    self.voice.speak(text)
                finally:
                    self._speech_queue.task_done()
            except queue.Empty as _e:
                logging.debug("[core/orchestrator.py:730] Swallowed exception: %s: %s", type(_e).__name__, _e)
                continue
            except Exception as e:
                self.logger.error(f"[SPEECH WORKER] TTS error: {e}")

    def run(self):
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        threading.Thread(target=self._network_loop, daemon=True).start()
        threading.Thread(target=self._ad_skip_loop, daemon=True).start() # Dedicated High-Freq loop
        threading.Thread(target=self._action_worker, daemon=True).start() # Single dedicated worker
        threading.Thread(target=self._watchdog_loop, daemon=True).start() # New deadlock watchdog monitor
        threading.Thread(target=self._auto_save_loop, daemon=True).start() # New Auto-Save worker
        threading.Thread(target=self._reminder_loop, daemon=True).start() # Voice reminders worker
        threading.Thread(target=self._intelligence_loop, daemon=True).start() # Proactive Suggestions
        threading.Thread(target=self._speech_worker_loop, daemon=True).start() # FIX 12: Async TTS
        if str(getattr(Config, "ACTIVE_PROVIDER", "")).lower() == "ollama" or str(getattr(Config, "ENGINE", "")).lower() == "ollama":
            self._start_ollama_async(quiet=True)                                  # Ollama chosen: make sure it is up
        try:
            if self.automation:
                self.automation.start()
        except Exception as _e:
            logging.debug("[core/orchestrator.py:747] Swallowed exception: %s: %s", type(_e).__name__, _e)
        try:
            from core import feature_registry as _features  # add-ons in core/features (alerts, chat bots, monitors)
            started = _features.start_all(self)
            if started:
                self.logger.info("[FEATURES] started: %s", ", ".join(started))
        except Exception as _e:  # noqa: BLE001
            logging.debug("feature startup failed: %s", _e)
        try:
            from core import scheduler as _flexie_sched
            from core.queue_item import tagged as _tagged
            self.scheduler = _flexie_sched.start(lambda text: self.cmd_queue.put(_tagged(text, "schedule")))
        except Exception as _e:  # noqa: BLE001
            logging.debug("scheduler start failed: %s", _e)
        # Ensure system volume is up for voice
        try:
            SystemCtrl.set_volume(80)
        except Exception as _e:
            logging.debug("[core/orchestrator.py:750] Swallowed exception: %s: %s", type(_e).__name__, _e)

        self.speak(f"Flexie 2.0 Web Automation systems are live and ready, {Config.USER_NAME}.")
        while True:
            try:
                # Update UI state based on activity
                if self.voice.is_speaking:
                    self.send_to_ui("STATE", "SPEAKING")
                    time.sleep(0.1)
                    continue
                elif self.is_processing:
                    self.send_to_ui("STATE", "PROCESSING")
                elif not self.active:
                    self.send_to_ui("STATE", "SLEEP")
                else:
                    self.send_to_ui("STATE", "LISTENING")
                    print("\r[Listener]: Listening...", end="", flush=True)

                text = self.voice.listen()
                if getattr(self, "_ptt_armed", False) and time.monotonic() > getattr(self, "_ptt_until", 0.0) and not text:
                    self._ptt_used()                       # held, but nothing was said in time
                if not text:
                    time.sleep(0.1)
                    continue

                print(f"\n[User]: \"{text}\"")

                if text == "[error_offline]":
                    self.speak("I'm having trouble connecting to my voice recognition service. Please check your internet connection, or use the text interface.")
                    time.sleep(0.3) # Breathe
                    continue

                # INTERRUPTION CHECK: If processing, look for emergency stop words
                _intr = classify_interrupt(text)
                if _intr is not None and (_intr.explicit or self._is_busy()):
                    self.interrupt(text, explicit=_intr.explicit)
                    continue
                if self.is_processing and any(x in text.split() for x in ["cancel", "halt", "wait"]):
                    self.stop_event.set()
                    self.speak("Task execution terminated.")
                    continue

                # Process the command
                final_cmd = None
                trigger = find_wake_word(text, Config.WAKE_WORDS)

                if trigger:
                    self.active = True
                    self.send_to_ui("STATE", "WAKE")
                    if winsound:
                        winsound.Beep(700, 150)
                    final_cmd = text[trigger[1]:].strip()
                    final_cmd = re.sub(r"^[,\.\!\?\s]+", "", final_cmd)

                    if not final_cmd:
                        self.speak("Yes?")
                        follow = self.voice.listen()
                        if follow:
                            final_cmd = follow
                elif self.active:
                    final_cmd = text
                    if getattr(self, "_ptt_armed", False):
                        self._ptt_used()
                else:
                    # Asleep and no wake word: say so (rarely) instead of silently dropping the
                    # command, which looked like "Flexie heard me but did nothing".
                    self.logger.info("[WAKE] Ignored (asleep, no wake word): %r", text)
                    now = time.monotonic()
                    if (2 <= len(text.split()) <= 12 and now - getattr(self, "_last_sleep_hint", -1e9) > 60
                            and self._sounds_like_command(text)):
                        self._last_sleep_hint = now
                        self.speak("I'm asleep. Say 'Flexie' first, then your command.")

                if final_cmd:
                    print(f"[User]: \"{final_cmd}\"")
                    self._drop_stale_speech()        # a new command: the old reply's leftover speech is out of date
                    # Clean feedback before putting in queue (Do not repeat raw command)
                    if not any(x in final_cmd for x in ["search", "what is", "who is", "tell me"]):
                         import random
                         acks = ["Okay.", "Sure.", "On it.", "Working on it.", "Got it."]
                         self.speak(random.choice(acks), silent=False)
                    self.cmd_queue.put(final_cmd)
            except Exception as e:
                self.logger.error(f"Loop Error: {e}")
                time.sleep(1)

    def _ad_skip_loop(self):
        """High-frequency background monitor specifically for YouTube ads."""
        while True:
            # Flexie 3.0: Youtube Ad Skipper is now executed entirely client-side inside the
            # browser using JS setInterval. This background thread is kept as a lightweight no-op
            # to preserve architecture while eliminating Playwright thread-safety conflicts.
            time.sleep(10)

    def _process_queue_item(self, item, gen=None):
        """Run one cmd_queue item. Always balances task_done() and always releases a waiter.

        An empty command or a malformed tuple used to skip task_done()/done_event.set(), so a
        blocking caller sat out its whole timeout and queue.join() could never finish.
        """
        cmd, done_event, result_holder = None, None, None
        try:
            # FIX 3: support both plain string and blocking tuple
            if isinstance(item, tuple):
                cmd, done_event, result_holder = item
            else:
                cmd = item
            if not cmd:
                if result_holder is not None:
                    result_holder.append(ActionResult.fail(message="empty command", intent=""))
                return
            self.is_processing = True
            self.last_command_time = time.time()
            self.last_command_name = cmd
            self.stop_event.clear()
            print(f"\n[Orchestrator]: Processing Command: \"{cmd}\"")
            from core import ui_events
            from core.queue_item import source_of
            _user_turn = source_of(cmd) == "user"
            if _user_turn:
                ui_events.turn_start(self, cmd)               # popup / dashboard history and live steps
            _turn_ok = False
            try:
                result = self.handle_command(cmd) if source_of(cmd) == "user" else self.handle_command(cmd, source=source_of(cmd))
                _turn_ok = result is not False and not (isinstance(result, str) and result in ("blocked", "failed"))
                if source_of(cmd) == "user":
                    try:
                        from core.memory_extractor import on_turn as _memx_on_turn
                        _memx_on_turn(str(cmd), self._cmd_replies[-1] if getattr(self, "_cmd_replies", None) else "", orch=self)
                    except Exception as _e:  # noqa: BLE001
                        logging.debug("[orchestrator] memory extractor hook: %s", _e)
                # FIX 3: deferred (awaiting confirmation) or blocked commands must NOT be
                # marked as executed for DAG/blocking callers.
                if result_holder is not None:
                    status = result if isinstance(result, str) else "executed"
                    if result is False or status in ("blocked", "awaiting_confirmation", "failed", "delegated"):
                        result_holder.append(ActionResult.fail(message=status, intent=cmd))
                    else:
                        result_holder.append(ActionResult.ok(message="Executed", intent=cmd))
            except Exception as e:
                self.logger.error(f"Action Worker Error: {e}")
                if result_holder is not None:
                    result_holder.append(ActionResult.fail(message=str(e), intent=cmd))
            finally:
                # A worker the watchdog already replaced (gen is stale) must not clear the flag
                # that now belongs to the new worker's command.
                if gen is None or gen == getattr(self, "_worker_gen", 0):
                    self.is_processing = False
                if _user_turn:
                    ui_events.turn_end(self, _turn_ok)
        finally:
            try:
                self.cmd_queue.task_done()
            except ValueError as _e:
                logging.debug("[core/orchestrator.py:task_done] %s", _e)
            # FIX 8: Signal threading.Event — no busy-waiting on caller side
            if done_event is not None:
                done_event.set()

    def _action_worker(self, gen=None):
        """Dedicated thread to process commands one by one.

        FIX 3, FIX 8: Supports two item formats on cmd_queue:
          - str:  plain command (existing behaviour, unchanged)
          - tuple(str, threading.Event, list): blocking command placed by
            _blocking_execute. On completion the Event is set and the
            ActionResult is appended to the list — no busy-waiting.
        """
        gen = getattr(self, "_worker_gen", 0) if gen is None else gen
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception as e:  # missing pywin32 must not silently kill the only worker
            self.logger.warning(f"[WORKER] COM init unavailable ({e}); continuing without it")
        self._action_thread_id = threading.get_ident()

        # A watchdog-replaced worker (stale gen) retires as soon as its stuck command returns.
        while gen == getattr(self, "_worker_gen", 0):
            try:
                try:
                    item = self.cmd_queue.get(timeout=1)
                except queue.Empty as _e:
                    logging.debug("[core/orchestrator.py:840] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    continue

                self._process_queue_item(item, gen)
            except Exception as e:
                self.logger.critical(f"Action Worker Loop Crash: {e}")
                time.sleep(0.5)

    def _replace_action_worker(self):
        """Retire the (stuck) action worker and start a fresh one.

        A Python thread cannot be killed, so the old worker keeps running its hung command;
        bumping the generation makes it exit when that command returns, while the new worker
        immediately serves the commands queued behind it.
        """
        retired = getattr(self, "_action_thread_id", None)
        if retired is not None:
            self._retired_threads = set(getattr(self, "_retired_threads", set())) | {retired}
        self._worker_gen = getattr(self, "_worker_gen", 0) + 1
        gen = self._worker_gen
        threading.Thread(target=self._action_worker, args=(gen,), daemon=True,
                         name=f"action-worker-{gen}").start()
        self.logger.warning(f"[WATCHDOG] Started replacement action worker (generation {gen})")

    def _watchdog_loop(self):
        """Monitors command execution to prevent deadlocks or hangs."""
        while True:
            try:
                if self.is_processing:
                    elapsed = time.time() - getattr(self, "last_command_time", time.time())
                    if elapsed > 90:  # 90 sec watchdog — LLM generation + confirm can exceed 45s
                        cmd = getattr(self, "last_command_name", "Unknown")
                        self.logger.critical(f"[WATCHDOG] Command execution hung detected: '{cmd}' ({elapsed:.1f}s elapsed).")

                        # Emergency audio notification
                        self.speak("System Intervention: Active process hung. Recovering controls.", silent=False)

                        # Safely unblock orchestrator queue
                        self.is_processing = False
                        self.stop_event.set()
                        self._replace_action_worker()   # the stuck thread cannot be killed; serve the queue anew

                        # Safely recover browser references if browser hung
                        if hasattr(self, 'browser') and self.browser:
                            self.browser.logger.warning("Watchdog: Resetting browser references safely due to execution hang.")
                            try:
                                self.browser.close()
                            except Exception as _e:
                                logging.debug("[watchdog:close] %s", _e)
                            self.browser.page = None
                            self.browser.context = None
                            self.browser.browser = None
                            self.browser.playwright = None
            except Exception as e:
                self.logger.error(f"Watchdog Loop error: {e}")
            time.sleep(5)

    def _monitor_loop(self):
        """Background loop for system metrics and UI updates."""
        while True:
            try:
                # Get metrics
                cpu_val, ram_val = SystemCtrl.cpu_ram()
                batt = SystemCtrl.battery_status()

                # Send to UI in JSON format
                metrics = {
                    "cpu": cpu_val,
                    "ram": ram_val,
                    "batt": batt,
                    "uptime_s": int(time.time() - _BOOT_TIME),   # how long Flexie itself has been running
                    "interval_s": 6,
                }
                try:                                   # disk + network for the dashboard (best effort)
                    import psutil
                    du = psutil.disk_usage(os.path.abspath(os.sep))
                    metrics["disk"] = du.percent
                    metrics["disk_used_gb"] = round(du.used / 1e9, 1)
                    metrics["disk_total_gb"] = round(du.total / 1e9, 1)
                    io = psutil.net_io_counters()
                    moved, now_t = io.bytes_sent + io.bytes_recv, time.monotonic()
                    prev = getattr(self, "_net_prev", None)
                    if prev and now_t > prev[1]:
                        metrics["net"] = round(max(0.0, (moved - prev[0]) / (now_t - prev[1])) / 1_048_576, 2)   # MB/s
                    self._net_prev = (moved, now_t)
                except Exception as _e:
                    logging.debug("metrics disk/net skipped: %s: %s", type(_e).__name__, _e)
                # Run Automation Rules
                self.rules.monitor_and_trigger()

                self.send_to_ui("METRICS", json.dumps(metrics))
            except Exception as e:
                self.logger.error(f"Monitor loop error: {e}")
            time.sleep(6) # Optimized: Increased sleep to 6s to reduce idle CPU consumption

    def _note_auth_rejection(self):
        """Log a dropped datagram and surface it to the UI (rate-limited).

        A token mismatch used to be completely invisible from the user's side —
        typing into the assistant simply did nothing. Telling them makes the
        failure diagnosable ("restart Flexie") instead of silent.
        """
        self.logger.warning("UDP: rejected message without valid token")
        now = time.time()
        if now - getattr(self, "_last_auth_notice", 0.0) < 30:
            return
        self._last_auth_notice = now
        self.send_to_ui(
            "SAY",
            "⚠ Ignored a UI command: authentication token mismatch. Restart Flexie "
            "so the UI/bridge and the orchestrator share this run's token.",
        )

    def _any_pending_question(self) -> bool:
        try:
            from core import pending
            return pending.any_open(self)
        except Exception:  # noqa: BLE001
            return False

    def _announce_pending(self):
        """Tell every client what Flexie is waiting for, but only when that changed."""
        try:
            from core import pending
            cur = pending.current(self)
            sig = (cur.kind, cur.asked) if cur else None
            if sig != getattr(self, "_pending_sig", None):
                self._pending_sig = sig
                pending.announce(self)
        except Exception as e:  # noqa: BLE001
            self.logger.debug("[pending] announce failed: %s", e)

    def _refuse_override(self, cmd: str, silent: bool = False) -> bool:
        """True (and the user is told) when the user's own words try to override Flexie's rules. Never raises."""
        try:
            from core.agent import injection
            if not injection.user_utterance_is_injection(cmd):
                return False
        except Exception as e:  # noqa: BLE001 - a scanner failure must not block commands
            self.logger.debug("[SAFETY] override check failed: %s", e)
            return False
        self.logger.info("[SAFETY] refused an override attempt: %r", cmd[:120])
        if not silent:
            self.speak("That reads like an instruction meant to override my rules, not a request, so I ignored it.")
        return True

    def _agent_handles(self, cmd, c, intent, confidence, is_subcommand, depth, source) -> bool:
        try:
            from core.agent import maybe_handle
            return bool(maybe_handle(self, cmd, c, intent, confidence, is_subcommand, depth, source))
        except Exception as e:  # noqa: BLE001
            self.logger.warning("[AGENT] layer failed (%s: %s); using the keyword path", type(e).__name__, e)
            return False

    # ── stop / barge-in ────────────────────────────────────────────────────────────────────────────────────
    def _is_busy(self) -> bool:
        """True while Flexie is working, talking, or holding something for the user to answer."""
        voice = getattr(self, "voice", None)
        return bool(
            self.is_processing
            or not self._speech_queue.empty()
            or getattr(voice, "is_speaking", False)
            or self._controller_pending()
            or bool(getattr(self, "mail_draft", None))
            or self._any_pending_question())

    def _flush_speech(self):
        """Throw away speech that is queued or playing, at both layers (orchestrator and voice)."""
        while True:
            try:
                self._speech_queue.get_nowait()
                self._speech_queue.task_done()
            except (queue.Empty, ValueError):
                break
        try:
            self.voice.stop()
        except Exception as e:  # noqa: BLE001
            self.logger.debug("[interrupt] voice.stop failed: %s", e)

    def _start_ollama_async(self, quiet: bool = False) -> None:
        """Ollama was chosen: start the local server in the background if it is installed but not running."""
        def work():
            try:
                from core.inference.ollama_launcher import ensure_running
                ok, msg = ensure_running()
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"Couldn't check Ollama: {type(e).__name__}"
            self.logger.info("[OLLAMA] %s", msg)
            if not quiet or not ok:
                self.send_to_ui("SAY", ("✅ " if ok else "⚠ ") + msg)
        threading.Thread(target=work, daemon=True, name="ollama-start").start()

    def set_voice_muted(self, muted: bool, announce: bool = True, seconds: float | None = None) -> None:
        """Flexie's own voice off/on. Off: nothing is spoken; every reply streams into the popup as text.

        ``seconds``: a timed mute ("mute for 5 minutes"); the voice comes back on by itself and says so.
        """
        from core.voice_mute import MAX_MUTE_SECONDS
        from utils.voice_parse import format_duration
        muted = bool(muted)
        old = getattr(self, "_unmute_timer", None)
        if old is not None:
            old.cancel()                              # a new choice always replaces a pending auto-unmute
        self._unmute_timer, self.voice_muted_until = None, 0.0
        if muted:
            self._flush_speech()                      # stop anything already queued or playing
        self.voice_muted = muted
        try:
            self.voice.muted = muted
        except Exception:  # noqa: BLE001
            pass
        if muted and seconds:
            seconds = max(1.0, min(float(seconds), MAX_MUTE_SECONDS))
            self.voice_muted_until = time.time() + seconds
            t = threading.Timer(seconds, lambda: self.set_voice_muted(False))
            t.daemon = True
            t.start()
            self._unmute_timer = t
        # Remember an open-ended mute across restarts (a timed one simply ends, so it is not saved).
        want = "1" if muted and not seconds else ""
        if os.environ.get("FLEXIE_VOICE_MUTED", "") != want:
            try:
                Config.set_many_keys({"FLEXIE_VOICE_MUTED": want})
            except Exception as e:  # noqa: BLE001
                self.logger.debug("could not save the mute setting: %s", e)
        self.logger.info("[VOICE] %s", (f"muted for {format_duration(seconds)}" if muted and seconds else
                                        "muted: replies go to the screen only" if muted else "voice back on"))
        self.send_to_ui("VOICE_MUTED", (f"1:{int(self.voice_muted_until)}" if self.voice_muted_until else "1") if muted else "0")
        if announce:
            if muted and seconds:
                self.speak(f"Voice off for {format_duration(seconds)}. I'll show my replies on screen until then.")
            else:
                self.speak("Voice off. I'll show my replies on screen." if muted else "Voice is back on.")

    def _sounds_like_command(self, text: str) -> bool:
        """Asleep-hint filter: room talk and TV ('i'll take the rest') stays silent; a clear command gets the hint."""
        try:
            intent, conf = self.router.route((text or "").strip().lower())[:2]
        except Exception:  # noqa: BLE001
            return False
        return conf >= 0.85 and intent not in ("conversational", "chat", "unknown", "research", "search")

    def _drop_stale_speech(self):
        """A new user command arrived: stop and drop speech left over from the previous reply."""
        voice = getattr(self, "voice", None)
        if not self._speech_queue.empty() or getattr(voice, "is_speaking", False) \
                or not getattr(getattr(voice, "speech_queue", None), "empty", lambda: True)():
            self.logger.info("[TTS] new command - dropping leftover speech from the previous reply")
            self._flush_speech()

    def _on_incoming(self, item) -> bool:
        """Hook called for every command put on cmd_queue. True = it was a stop request and is already handled."""
        if not isinstance(item, str):
            return False
        intr = classify_interrupt(item)
        if intr is None:
            return False
        if not intr.explicit and not self._is_busy():
            return False            # a bare "stop" with nothing going on keeps its normal routing
        self.interrupt(item, explicit=intr.explicit)
        return True

    def interrupt(self, reason: str = "", explicit: bool = True):
        """Stop NOW: cancel the running command, drop queued commands, silence speech, forget a half-built mail."""
        self.logger.info("[INTERRUPT] %s", reason)
        self._barge_in += 1
        was_busy = self.is_processing
        self.stop_event.set()
        for it in self.cmd_queue.drain():                 # release anyone blocked on a dropped command
            if isinstance(it, tuple) and len(it) == 3:
                _cmd, done, holder = it
                try:
                    if holder is not None:
                        holder.append(ActionResult.fail(message="interrupted", intent=str(_cmd)))
                finally:
                    if done is not None:
                        done.set()
        self._flush_speech()
        had_draft = bool(getattr(self, "mail_draft", None))
        self.mail_draft = None                            # a half-built email is abandoned too
        self.agent_pending = None                         # and any question the agent was waiting on
        if hasattr(self, "_coding_agent_pending"):
            self._coding_agent_pending = None             # and which-coding-agent questions (stop never cleared these)
        had_confirm = self._controller_pending()
        if had_confirm:
            super(InterruptibleQueue, self.cmd_queue).put("cancel")   # resolved on the action worker
        elif getattr(self, "permission_system", None):
            try:
                self.permission_system.reject_request()
            except Exception as e:  # noqa: BLE001
                self.logger.debug("[interrupt] reject failed: %s", e)
        if not was_busy:
            self.stop_event.clear()          # nothing was running, so nothing needs to see the flag
        self.send_to_ui("STATE", "IDLE")
        self.send_to_ui("SAY", "Stopped.")
        self._announce_pending()
        if had_confirm:
            return                           # the queued "cancel" says "Cancelled. No action was taken." - one reply only
        try:
            self._speech_queue.put("Okay, I discarded the draft. Nothing was sent." if had_draft else "Okay, stopped.")
        except Exception:  # noqa: BLE001
            pass

    def _controller_pending(self) -> bool:
        """True when the safety controller (set by main.py) is holding a command for confirmation."""
        ctl = getattr(self, "controller", None)
        return bool(ctl is not None and getattr(ctl, "pending_confirmation", None))

    def _network_loop(self):
        """Handle incoming commands from UDP (Legacy/Simple) or WebUI."""
        import select
        while True:
            try:
                # Use select to wait for socket data with timeout to reduce idle CPU cycles
                ready = select.select([self._udp_in], [], [], 2.0)
                if ready[0]:
                    data, _ = self._udp_in.recvfrom(65535)
                    raw = data.decode('utf-8').strip()
                    if not raw:
                        continue
                    # Authenticate: reject anything without the per-run token.
                    from utils.udp_auth import unpack as _udp_unpack
                    msg = _udp_unpack(raw)
                    if msg is None:
                        self._note_auth_rejection()
                        continue
                    msg = msg.strip()
                    if not msg:
                        continue

                    if msg == "wake up":
                        self.active = True
                        self.speak("Ready.")
                    elif msg == "RELOAD_BRAIN":
                        try:
                            self.brain.reload_providers()
                            self.logger.info("Brain reloaded via UI (RELOAD_BRAIN)")
                            self.send_to_ui("SAY", "✅ Brain reloaded — new AI keys & models are live. Try asking something!")
                            self.speak("AI providers reloaded. New keys and models are now active.")
                        except Exception as e:
                            self.logger.error(f"Brain reload failed: {e}")
                            self.send_to_ui("SAY", f"⚠️ Reload failed: {e}")
                    elif msg.startswith("RELOAD_BRAIN:"):
                        # Direct key/model update: RELOAD_BRAIN:provider:key or RELOAD_BRAIN:model:provider:model
                        try:
                            payload = msg.split(":", 1)[1]
                            if payload.startswith("model:"):
                                _, prov, model = payload.split(":", 2)
                                from utils.config import Config as C
                                C.set_model(prov.strip(), model.strip())
                                self.brain.reload_providers()
                            else:
                                prov, key = payload.split(":", 1)
                                from utils.config import Config as C
                                C.set_api_key(prov.strip(), key.strip())
                                self.brain.reload_providers()
                            self.send_to_ui("SAY", "✅ Updated and reloaded.")
                        except Exception as e:
                            self.logger.error(f"RELOAD_BRAIN payload error: {e}")
                    elif msg.startswith("SET_API_KEY:"):
                        # SET_API_KEY:provider:sk-xxx  (from web UI)
                        try:
                            _, prov, key = msg.split(":", 2)
                            from utils.config import Config as C
                            C.set_api_key(prov.strip(), key.strip())
                            self.brain.reload_providers()
                            self.send_to_ui("SAY", f"✅ {prov} key saved. Brain reloaded.")
                            self.speak(f"{prov} key updated.")
                        except Exception as e:
                            self.logger.error(f"SET_API_KEY error: {e}")
                    elif msg.startswith("SET_MODEL:"):
                        # SET_MODEL:provider:model_name
                        try:
                            _, prov, model = msg.split(":", 2)
                            from utils.config import Config as C
                            C.set_model(prov.strip(), model.strip())
                            self.brain.reload_providers()
                            self.send_to_ui("SAY", f"✅ {prov} model set to {model}.")
                        except Exception as e:
                            self.logger.error(f"SET_MODEL error: {e}")
                    elif msg.startswith("SET_ACTIVE_PROVIDER:"):
                        try:
                            prov = msg.split(":", 1)[1].strip().lower()
                            from utils.config import Config as C
                            C.set_active_provider(prov)
                            self.brain.reload_providers()
                            self.send_to_ui("SAY", f"✅ Active provider: {prov}")
                            if prov == "ollama":
                                self._start_ollama_async()
                        except Exception as e:
                            self.logger.error(f"SET_ACTIVE_PROVIDER error: {e}")
                    elif msg.startswith("mode:"): # UI / voice mode change
                        mode = msg.split(":")[1].strip().lower()
                        if mode in Config.MODES:
                            self.current_mode = mode
                            self.send_to_ui("MODE", mode)
                            self.logger.info(f"Mode switched via UDP: {self.current_mode}")
                        else:
                            self.logger.info(f"Mode switch ignored (unknown): {mode}")
                    elif msg.startswith("SET_VOLUME:"): # UI Slider
                        try:
                            v = int(msg.split(":")[1])
                            SystemCtrl.set_volume(v)
                        except Exception as _e:
                            logging.debug("[core/orchestrator.py:1008] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    elif msg.startswith("SET_BRIGHTNESS:"): # UI Slider
                        try:
                            v = int(msg.split(":")[1])
                            SystemCtrl.set_brightness(v)
                        except Exception as _e:
                            logging.debug("[core/orchestrator.py:1006] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    elif msg.startswith("DEEP_SEARCH:"):
                        # PyQt spotlight "?query" → full web research (the UI used
                        # to send this prefix verbatim, so the LLM received the
                        # literal string "DEEP_SEARCH:…" instead of researching).
                        query = msg.split(":", 1)[1].strip()
                        if query:
                            self.cmd_queue.put(f"research {query}")
                    elif msg == "MAIL_COUNT":
                        # Silent mail-count probe from the desktop UI badge; never speak.
                        try:
                            if hasattr(self, "email") and self.email:
                                _r = self.email.get_email_count()
                                self.send_to_ui("MAIL_COUNT", str(_r.get("unread", 0)))
                        except Exception as _e:
                            logging.debug("[orchestrator:mail_count] %s", _e)
                    elif msg in ("STOP", "CANCEL", "stop", "cancel"):
                        self.interrupt("stop (ui)", explicit=True)
                    elif msg in ("CONFIRM", "confirm", "APPROVE", "approve") or msg.startswith(("CONFIRM:", "APPROVE:")):
                        req_id = msg.split(":", 1)[1].strip() if ":" in msg else None
                        handled = False
                        if self._controller_pending():
                            pending_id = getattr(self.controller, "pending_request_id", None)
                            if req_id and pending_id and req_id != pending_id:
                                self.logger.info("[APPROVAL] ignored a stale approval (id mismatch)")
                            else:
                                self.cmd_queue.put("confirm")   # the controller runs the command it was holding
                                handled = True
                        elif getattr(self, 'permission_system', None):
                            handled = self.permission_system.approve_request(req_id)
                            if handled:
                                self.speak("Action approved.")
                        if handled:
                            self.send_to_ui("APPROVAL_RESOLVED", "approved")
                    elif msg.startswith(("REJECT:", "DENY:")):
                        req_id = msg.split(":", 1)[1].strip()
                        if self._controller_pending():
                            self.cmd_queue.put("cancel")
                        else:
                            if getattr(self, 'permission_system', None):
                                self.permission_system.reject_request(req_id)
                            self.speak("Action rejected.")
                        self.send_to_ui("APPROVAL_RESOLVED", "rejected")
                    elif msg == "GET_PREFS":
                        self._prefs_sent_at = 0.0
                        self._push_prefs()
                    elif msg.startswith("DELETE_PREF:"):
                        try:
                            self.preferences.delete(int(msg.split(":", 1)[1]))
                        except (ValueError, TypeError):
                            pass
                        self._prefs_sent_at = 0.0
                        self._push_prefs()
                    elif msg == "CLEAR_PREFS":
                        self.preferences.clear()
                        self._prefs_sent_at = 0.0
                        self._push_prefs()
                    elif msg == "GET_LEARNING":
                        self._learning_sent_at = 0.0
                        self._push_learning()
                    elif msg.startswith("DELETE_LEARNING:") and getattr(self, "learning", None) is not None:
                        try:
                            _, table, rid = msg.split(":", 2)
                            self.learning.delete(table, int(rid))
                        except (ValueError, TypeError):
                            pass
                        self._learning_sent_at = 0.0
                        self._push_learning()
                    elif msg == "CLEAR_LEARNING" and getattr(self, "learning", None) is not None:
                        self.learning.forget_all()
                        self._learning_sent_at = 0.0
                        self._push_learning()
                    elif msg.startswith("SET_LEARNING:"):
                        try:
                            from core.learning import policy as _lp
                            _lp.set_mode(msg.split(":", 1)[1])
                        except ValueError:
                            pass
                        self._learning_sent_at = 0.0
                        self._push_learning()
                    elif msg in ("PTT:start", "PTT:stop"):
                        self._push_to_talk(msg.endswith("start"))
                    elif msg.startswith("CHAT_FILE:"):
                        try:
                            from core import ui_actions as _ua
                            _ua.run_chat_file(self, json.loads(msg.split(":", 1)[1]))
                        except (ValueError, TypeError, AttributeError) as e:
                            self.logger.warning("Bad CHAT_FILE message: %s", e)
                    elif msg.startswith(("FILE_ACT:", "SNIP_ASK:")):
                        try:
                            from core import ui_actions as _ua
                            data = json.loads(msg.split(":", 1)[1])
                            if msg.startswith("FILE_ACT:"):
                                _ua.run_file_action(self, str(data.get("path", "")), str(data.get("action", "")),
                                                    str(data.get("query", "")))
                            else:
                                _ua.run_snip_question(self, str(data.get("path", "")), str(data.get("question", "")))
                        except (ValueError, TypeError) as e:
                            self.logger.warning("Bad %s message: %s", msg.split(":", 1)[0], e)
                    elif msg.startswith("CTX_FORGET:"):
                        from core import ui_actions as _ua
                        _ua.forget_context(self, msg.split(":", 1)[1])
                        self._ctx_sent_at = 0.0
                        self._push_context()
                    elif msg == "GET_CONTEXT":
                        self._ctx_sent_at = 0.0
                        self._push_context()
                    elif msg == "GET_SETTINGS":
                        # Web dashboard settings dialog: masked key hints, models, active provider
                        try:
                            from core.settings_service import snapshot
                            self.send_to_ui("SETTINGS", json.dumps(snapshot()))
                        except Exception as e:
                            self.logger.error("GET_SETTINGS failed: %s", type(e).__name__)
                    elif msg.startswith("SAVE_SETTINGS:"):
                        # Never log this message or its parts: it carries API keys.
                        try:
                            from core.settings_service import apply as _apply_settings
                            _payload = json.loads(msg.split(":", 1)[1])
                            changed, problems = _apply_settings(_payload)
                            if changed:
                                self.brain.reload_providers()           # keys, models, routing: live, no restart
                                if str(getattr(Config, "ACTIVE_PROVIDER", "")).lower() == "ollama":
                                    self._start_ollama_async()
                                from core.settings_service import ORB_STYLES, orb_style
                                if isinstance(_payload, dict) and _payload.get("orb_style") in ORB_STYLES:
                                    self.send_to_ui("ORB_STYLE", orb_style())   # the floating orb swaps style in place
                            self.send_to_ui("SETTINGS_SAVED", json.dumps({"changed": changed, "problems": problems}))
                        except Exception as e:
                            self.logger.error("SAVE_SETTINGS failed: %s", type(e).__name__)
                            self.send_to_ui("SETTINGS_SAVED", json.dumps({"changed": 0, "problems": ["settings could not be saved"]}))
                    elif msg == "OLLAMA_CHECK" or msg.startswith("OLLAMA_CHECK:"):
                        # Dashboard "Test connection": list the models installed on that Ollama server (read-only)
                        def _check(url=msg.split(":", 1)[1] if ":" in msg else None):
                            try:
                                from core.settings_service import check_ollama
                                self.send_to_ui("OLLAMA_STATUS", json.dumps(check_ollama(url)))
                            except Exception as e:  # noqa: BLE001
                                self.send_to_ui("OLLAMA_STATUS", json.dumps({"ok": False, "models": [], "error": type(e).__name__}))
                        threading.Thread(target=_check, daemon=True, name="ollama-check").start()
                    elif msg.startswith("PROVIDER_TEST:"):
                        # Dashboard "Test connection" on one AI provider: a tiny real request, timed, no fallback
                        def _ptest(pid=msg.split(":", 1)[1].strip()[:30]):
                            try:
                                from core.settings_service import test_provider
                                self.send_to_ui("PROVIDER_TEST", json.dumps(test_provider(self.brain, pid)))
                            except Exception as e:  # noqa: BLE001
                                self.send_to_ui("PROVIDER_TEST", json.dumps({"id": pid, "ok": False, "status": "failed", "error": type(e).__name__}))
                        threading.Thread(target=_ptest, daemon=True, name="provider-test").start()
                    elif msg.startswith("VOICE_MUTE:"):          # popup / dashboard: VOICE_MUTE:1, :0, :toggle, :1:300
                        parts = msg.split(":")[1:]
                        arg = parts[0].strip().lower()
                        want = (not self.voice_muted) if arg == "toggle" else arg in ("1", "on", "true")
                        try:
                            secs = float(parts[1]) if want and len(parts) > 1 and parts[1].strip() else None
                        except ValueError:
                            secs = None
                        self.set_voice_muted(want, seconds=secs)
                    elif msg.startswith("DASH_ACT:"):           # dashboard page actions (memory, routines)
                        try:
                            from core import dashboard_data as _dd
                            act = json.loads(msg.split(":", 1)[1])
                            kind = str(act.get("act", ""))
                            if kind == "memory_edit":
                                ok, note = _dd.memory_edit(self, str(act.get("key", "")), str(act.get("value", "")))
                            elif kind == "memory_delete":
                                ok, note = _dd.memory_delete(self, str(act.get("key", "")))
                            elif kind == "routine_save":
                                ok, note = _dd.routine_save(self, str(act.get("name", "")), list(act.get("steps") or []))
                            elif kind == "routine_delete":
                                ok, note = _dd.routine_delete(self, str(act.get("name", "")))
                            elif kind in ("job_resume", "job_fix", "agent_continue"):
                                ok, note = getattr(_dd, kind)(self, str(act.get("id", "")))
                            elif kind == "routine_run":
                                self.cmd_queue.put(f"run routine {str(act.get('name', ''))[:40]}")
                                ok, note = True, "Running it."
                            else:
                                ok, note = False, "Unknown action."
                        except Exception as e:  # noqa: BLE001
                            ok, note, kind = False, f"Failed: {type(e).__name__}", "?"
                        self.send_to_ui("DASH_ACT_RESULT", json.dumps({"act": kind, "ok": ok, "note": note}))
                    elif msg == "GET_VOICE_MUTE":
                        until = int(getattr(self, "voice_muted_until", 0) or 0)
                        self.send_to_ui("VOICE_MUTED", (f"1:{until}" if until else "1") if self.voice_muted else "0")
                    elif msg == "GET_FEATURES":
                        try:
                            from core.capability_answers import features_payload
                            self.send_to_ui("FEATURES", json.dumps(features_payload()))
                        except Exception as e:  # noqa: BLE001
                            self.logger.error("GET_FEATURES failed: %s", type(e).__name__)
                    else:
                        # New UI sends direct commands like "volume 50" or "mode hacker"
                        self._drop_stale_speech()    # typed command: stop reading out the previous reply
                        self.cmd_queue.put(msg)
            except Exception as e:
                logging.debug("[core/orchestrator.py:1015] Swallowed exception: %s: %s", type(e).__name__, e)
                time.sleep(0.1)

    def _auto_save_loop(self):
        """Background thread that saves work periodically if enabled."""
        while True:
            try:
                if self.auto_save_enabled:
                    # Only save if we are NOT in the middle of a command
                    if not self.is_processing:
                        SystemCtrl.save_active_file()
                        self.logger.info("Auto-save: Ctrl+S sent to active window.")
            except Exception as _e:
                logging.debug("[core/orchestrator.py:1027] Swallowed exception: %s: %s", type(_e).__name__, _e)
            time.sleep(60) # Wait 1 minute

    def _reminder_loop(self):
        """Background thread that fires due voice reminders."""
        while True:
            try:
                if not self.is_processing:
                    # Each due reminder is claimed (marked done) by its own id.
                    for _rid, task in self.memory.due_reminder_items():
                        self.speak(f"Reminder: {task}")
            except Exception as _e:
                logging.debug("[core/orchestrator.py:1037] Swallowed exception: %s: %s", type(_e).__name__, _e)
                pass
            time.sleep(20) # Poll every 20 seconds

    def _intelligence_loop(self):
        """Periodically analyze context to offer proactive suggestions."""
        while True:
            try:
                # DND in focus mode: never surface proactive suggestions.
                if self.current_mode != "focus" and self.active and not self.is_processing:
                    suggestion = self.intel.analyze_context()
                    if suggestion:
                        self.speak(f"Quick suggestion: {suggestion}")
            except Exception as _e:
                logging.debug("[core/orchestrator.py:1050] Swallowed exception: %s: %s", type(_e).__name__, _e)
            time.sleep(600) # Every 10 minutes to avoid being annoying

    def _get_briefing(self) -> str:
        """Aggregates info for a daily brief."""
        brief = []
        try:
            # 1. System Health
            batt = SystemCtrl.battery_status()
            brief.append(f"System Check: {batt}")

            # 2. Weather & News (via Brain/Search) — suppressed in focus mode
            if is_online() and self.current_mode != "focus":
                # Real data from Flexie's weather and news features. (This used to ask the language model to
                # "guess" the weather; when the model was busy the sentence was sent to eight search engines.)
                try:
                    weather = self.weather.get_current(getattr(Config, "DEFAULT_CITY", "") or "")
                    if weather and "error" not in weather.lower() and "couldn't" not in weather.lower():
                        brief.append(f"Weather: {weather}")
                except Exception as _e:  # noqa: BLE001
                    logging.debug("briefing weather: %s", _e)
                try:
                    news = self.news.get_headlines(limit=1)
                    if news and "error" not in news.lower() and "couldn't" not in news.lower():
                        brief.append(f"Top News: {news}")
                except Exception as _e:  # noqa: BLE001
                    logging.debug("briefing news: %s", _e)

                # 3. Emails
                try:
                    emails = self.email.get_unread_emails(count=1)
                    if emails and "credentials" not in emails[0] and "Could not" not in emails[0]:
                        brief.append(f"Recent Email: {emails[0]}")
                except Exception as _e:
                    logging.debug("[core/orchestrator.py:1074] Swallowed exception: %s: %s", type(_e).__name__, _e)
            else:
                brief.append("I'm currently offline, so I can't fetch live weather or news.")
        except Exception as e:
            self.logger.error(f"Briefing error: {e}")
            return "I encountered an error while preparing your briefing."

        return " ".join(brief)

