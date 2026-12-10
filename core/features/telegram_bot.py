"""Telegram channel: talk to Flexie from your phone through a private Telegram bot.

No new dependency: plain Bot API long polling with ``requests`` (``getUpdates`` with a 25 s timeout, ``sendMessage``).
Allowlisted chat ids, a long-poll listener thread, replies sent back to the chat.

Configuration (.env, never committed):
    TELEGRAM_BOT_TOKEN               the token BotFather gives you. Unset = the channel stays off.
    TELEGRAM_ALLOWED_CHAT_IDS        comma list of chat ids allowed to command Flexie.
    FLEXIE_TELEGRAM_ALLOW_APPROVALS  "1" lets a Telegram message answer a pending dangerous confirmation (default: no).

Security model:
  * a chat that is not on the allowlist gets no reply (its id is logged, nothing else); a "/start" from such a chat
    gets ONE reply naming its chat id, so the owner can add it;
  * only text up to 500 characters, at most 10 messages a minute per chat;
  * messages older than two minutes (a backlog from while the PC was off) are dropped, never run late;
  * while Flexie waits for a "confirm" (or an email waits for "send it"), a Telegram message cannot answer it unless
    FLEXIE_TELEGRAM_ALLOW_APPROVALS=1; the chat is told "Approve that on the PC" instead;
  * the token is never logged: every error text is redacted before it is written.

Replies: for 20 s after a Telegram command, whatever Flexie says (orch.speak / send_to_ui "SAY") is also sent to that
chat, from a background sender thread, so a slow or failing network never delays or breaks speech.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from collections import deque

from core import feature_registry
from core.queue_item import tagged

logger = logging.getLogger("Flexie.Telegram")

API_BASE = "https://api.telegram.org"
POLL_TIMEOUT = 25
MAX_TEXT = 500
RATE_LIMIT = 10                 # messages ...
RATE_WINDOW = 60.0              # ... per this many seconds, per chat
RELAY_SECONDS = 20.0
MAX_MESSAGE_AGE = 120.0         # seconds; older updates are a backlog and are dropped
TELEGRAM_MAX_LEN = 4000
DEDUPE_SECONDS = 3.0

_SEND_IT = re.compile(r"^\s*(?:ok(?:ay)?[, ]+)?send(?: it| that| the (?:mail|email))?(?: now)?\s*[.!]*\s*$", re.I)


def _load_env() -> None:
    try:
        import utils.config  # noqa: F401  (loads .env into os.environ)
    except Exception as e:  # noqa: BLE001
        logger.debug("config import failed: %s", type(e).__name__)


def parse_chat_ids(raw: str) -> set[int]:
    out = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if re.fullmatch(r"-?\d{1,20}", part):
            out.add(int(part))
    return out


class TelegramBot:
    """One bot: a poll loop, an allowlist, a rate limiter and a reply relay. ``http`` is injectable for tests."""

    def __init__(self, token: str, allowed_ids, orch=None, http=None, clock=time.monotonic, wall=time.time,
                 allow_approvals: bool = False, background: bool = True):
        self._token = token or ""
        self.background = background
        self.allowed = set(allowed_ids or ())
        self.orch = orch
        self._http = http
        self._clock = clock
        self._wall = wall
        self.allow_approvals = bool(allow_approvals)
        self._offset = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._gen = 0
        self._lock = threading.RLock()
        self._rate: dict[int, deque] = {}
        self._rate_warned: dict[int, float] = {}
        self._start_notified: set[int] = set()
        self._relay_chat: int | None = None
        self._relay_until = 0.0
        self._recent: deque = deque()            # (time, text) already relayed, for de-duplication
        self._outbox: queue.Queue = queue.Queue(maxsize=200)
        self._sender: threading.Thread | None = None
        self.last_error = ""
        self.received = 0
        self.sent = 0

    # ---------------------------------------------------------------------------------------------- helpers
    @property
    def configured(self) -> bool:
        return bool(self._token)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _redact(self, text) -> str:
        s = str(text)
        if self._token:
            s = s.replace(self._token, "***")
        return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", s)

    def _session(self):
        if self._http is None:
            import requests
            self._http = requests.Session()
        return self._http

    def _url(self, method: str) -> str:
        return f"{API_BASE}/bot{self._token}/{method}"

    # ---------------------------------------------------------------------------------------------- Bot API
    def send(self, chat_id: int, text: str) -> bool:
        """Send now (blocking). Never raises."""
        if not self._token or not text:
            return False
        try:
            r = self._session().post(self._url("sendMessage"),
                                     json={"chat_id": int(chat_id), "text": str(text)[:TELEGRAM_MAX_LEN]}, timeout=15)
            ok = getattr(r, "status_code", 0) == 200
            if ok:
                self.sent += 1
            else:
                logger.warning("telegram sendMessage failed: HTTP %s", getattr(r, "status_code", "?"))
            return ok
        except Exception as e:  # noqa: BLE001
            self.last_error = self._redact(f"{type(e).__name__}: {e}")[:200]
            logger.warning("telegram send failed: %s", type(e).__name__)
            return False

    def get_updates(self) -> list:
        """One long poll. Returns the update list; raises on network/HTTP errors (the loop backs off)."""
        r = self._session().get(self._url("getUpdates"),
                                params={"offset": self._offset, "timeout": POLL_TIMEOUT,
                                        "allowed_updates": '["message"]'},
                                timeout=POLL_TIMEOUT + 10)
        code = getattr(r, "status_code", 0)
        if code != 200:
            raise RuntimeError(f"HTTP {code}")
        body = r.json()
        if not isinstance(body, dict) or not body.get("ok"):
            raise RuntimeError("getUpdates not ok")
        return list(body.get("result") or [])

    def poll_once(self) -> int:
        updates = self.get_updates()
        for upd in updates:
            try:
                uid = int(upd.get("update_id", 0))
                self._offset = max(self._offset, uid + 1)
            except (TypeError, ValueError):
                continue
            try:
                self.handle_update(upd)
            except Exception as e:  # noqa: BLE001
                logger.warning("telegram update failed: %s", type(e).__name__)
        return len(updates)

    # ---------------------------------------------------------------------------------------------- inbound
    def _rate_ok(self, chat_id: int) -> bool:
        now = self._clock()
        with self._lock:
            q = self._rate.setdefault(chat_id, deque())
            while q and now - q[0] > RATE_WINDOW:
                q.popleft()
            if len(q) >= RATE_LIMIT:
                return False
            q.append(now)
            return True

    def _approval_blocked(self, text: str) -> bool:
        """True when this message would answer an open confirmation that only the PC may answer."""
        if self.allow_approvals or self.orch is None:
            return False
        ctl = getattr(self.orch, "controller", None)
        if ctl is not None and getattr(ctl, "pending_confirmation", None):
            return True                                         # any reply would be taken as the answer
        if isinstance(getattr(self.orch, "mail_draft", None), dict):
            try:
                from core.danger_gate import DangerGate
                if DangerGate().is_confirmation(text):
                    return True
            except Exception:  # noqa: BLE001
                pass
            if _SEND_IT.match(text):
                return True
        return False

    def handle_update(self, upd: dict) -> str:
        """Process one update. Returns a short outcome label (used by tests)."""
        msg = upd.get("message")
        if not isinstance(msg, dict):
            return "ignored"
        chat = msg.get("chat") or {}
        try:
            chat_id = int(chat.get("id"))
        except (TypeError, ValueError):
            return "ignored"
        text = msg.get("text")
        if chat_id not in self.allowed:
            logger.warning("telegram message from chat id %s, which is not allowed", chat_id)
            if isinstance(text, str) and text.strip().split("@")[0].lower() == "/start" \
                    and chat_id not in self._start_notified and len(self._start_notified) < 1000:
                self._start_notified.add(chat_id)
                self._reply(chat_id, f"This chat isn't allowed. Ask the owner to add chat id {chat_id}")
                return "unknown_start"
            return "unknown"
        try:
            if self._wall() - float(msg.get("date", self._wall())) > MAX_MESSAGE_AGE:
                return "stale"
        except (TypeError, ValueError):
            pass
        if not self._rate_ok(chat_id):
            now = self._clock()
            if now - self._rate_warned.get(chat_id, -1e9) > RATE_WINDOW:
                self._rate_warned[chat_id] = now
                self._reply(chat_id, "Too many messages. Wait a minute and try again.")
            return "rate_limited"
        if not isinstance(text, str) or not text.strip():
            self._reply(chat_id, "I only accept text messages.")
            return "not_text"
        text = text.strip()
        if len(text) > MAX_TEXT:
            self._reply(chat_id, f"That message is too long. Keep it under {MAX_TEXT} characters.")
            return "too_long"
        head = text.split()[0].split("@")[0].lower()
        if head in ("/start", "/help"):
            self._reply(chat_id, "Hi, I'm Flexie. Send me a command, like 'what's the weather' or 'lock my screen'.")
            return "help"
        if text.startswith("/"):
            text = text[1:].strip()
            if not text:
                return "ignored"
        if self._approval_blocked(text):
            self._reply(chat_id, "Approve that on the PC.")
            return "approval_blocked"
        if self.orch is None or not hasattr(self.orch, "cmd_queue"):
            return "no_orch"
        with self._lock:
            self._relay_chat = chat_id
            self._relay_until = self._clock() + RELAY_SECONDS
        self.received += 1
        logger.info("telegram command from allowed chat %s (%d chars)", chat_id, len(text))
        self.orch.cmd_queue.put(tagged(text, "user"))
        return "queued"

    # ---------------------------------------------------------------------------------------------- outbound relay
    def _reply(self, chat_id: int, text: str) -> None:
        try:
            self._outbox.put_nowait((chat_id, text))
        except queue.Full:
            logger.debug("telegram outbox full; dropped a reply")
        self._ensure_sender()

    def relay(self, text) -> bool:
        """Called from speak / send_to_ui wrappers. Queues ``text`` for the last Telegram chat when inside its window.

        Never raises, never blocks; the same text twice within a few seconds is sent once.
        """
        try:
            if not text or not isinstance(text, str):
                return False
            now = self._clock()
            with self._lock:
                chat = self._relay_chat
                if chat is None or now > self._relay_until:
                    return False
                while self._recent and now - self._recent[0][0] > DEDUPE_SECONDS:
                    self._recent.popleft()
                if any(t == text for _, t in self._recent):
                    return False
                self._recent.append((now, text))
            self._reply(chat, text)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _ensure_sender(self) -> None:
        if not self.background:
            return                                              # tests: drain_outbox() sends
        with self._lock:
            if self._sender is not None and self._sender.is_alive():
                return
            self._sender = threading.Thread(target=self._send_loop, daemon=True, name="telegram_sender")
            self._sender.start()

    def _send_loop(self) -> None:
        while True:
            try:
                chat_id, text = self._outbox.get(timeout=30)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            self.send(chat_id, text)

    def drain_outbox(self) -> list:
        """Send everything queued, synchronously (tests and shutdown)."""
        sent = []
        while True:
            try:
                item = self._outbox.get_nowait()
            except queue.Empty:
                return sent
            self.send(*item)
            sent.append(item)

    # ---------------------------------------------------------------------------------------------- lifecycle
    def start(self) -> bool:
        with self._lock:
            if not self._token:
                return False
            if self.running:
                return True
            self._stop.clear()
            self._gen += 1                                      # an older loop still inside a long poll exits after it
            self._thread = threading.Thread(target=self._loop, args=(self._gen,), daemon=True, name="telegram_poll")
            self._thread.start()
        logger.info("telegram channel started (%d allowed chats)", len(self.allowed))
        return True

    def stop(self) -> None:
        self._stop.set()
        logger.info("telegram channel stopped")

    def _loop(self, gen: int = 0) -> None:
        delay = 2.0
        while not self._stop.is_set() and gen == self._gen:
            try:
                self.poll_once()
                delay = 2.0
                self.last_error = ""
            except Exception as e:  # noqa: BLE001
                self.last_error = self._redact(f"{type(e).__name__}: {e}")[:200]
                if "HTTP 401" in self.last_error or "HTTP 404" in self.last_error:
                    logger.warning("telegram token rejected; the channel is stopping. Check TELEGRAM_BOT_TOKEN.")
                    self._stop.set()
                    return
                logger.warning("telegram poll failed (%s); retrying in %.0fs", self.last_error[:80], delay)
                self._stop.wait(delay)
                delay = min(delay * 2, 60.0)

    def status_text(self) -> str:
        if not self._token:
            return "Telegram is off. Add TELEGRAM_BOT_TOKEN to your .env file to use it."
        state = "on" if self.running else "off"
        n = len(self.allowed)
        s = f"Telegram is {state}, with {n} allowed chat{'s' if n != 1 else ''}."
        if not n:
            s += " Add your chat id to TELEGRAM_ALLOWED_CHAT_IDS."
        if self.running and self.last_error:
            s += " The last connection attempt failed; I'm retrying."
        return s


# ------------------------------------------------------------------------------------------------- wiring
_BOT: TelegramBot | None = None
_bot_lock = threading.Lock()


def get_bot(orch=None) -> TelegramBot:
    global _BOT
    with _bot_lock:
        if _BOT is None:
            _load_env()
            _BOT = TelegramBot(os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
                               parse_chat_ids(os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "")), orch=orch,
                               allow_approvals=os.getenv("FLEXIE_TELEGRAM_ALLOW_APPROVALS", "") == "1")
        if orch is not None and _BOT.orch is None:
            _BOT.orch = orch
        return _BOT


def install_relay(orch, bot: TelegramBot) -> bool:
    """Wrap orch.speak and orch.send_to_ui so replies also reach the Telegram chat. Idempotent."""
    if getattr(orch, "_telegram_relay_installed", False):
        return False
    orig_speak = orch.speak
    orig_send = orch.send_to_ui

    def speak(text, *args, **kwargs):
        try:
            stopped = orch.stop_event.is_set() if getattr(orch, "stop_event", None) is not None else False
            if not stopped:
                bot.relay(text)
        except Exception:  # noqa: BLE001
            pass
        return orig_speak(text, *args, **kwargs)

    def send_to_ui(tag, value, *args, **kwargs):
        try:
            if tag == "SAY":
                bot.relay(value)
        except Exception:  # noqa: BLE001
            pass
        return orig_send(tag, value, *args, **kwargs)

    orch.speak = speak
    orch.send_to_ui = send_to_ui
    orch._telegram_relay_installed = True
    return True


def _startup(orch) -> None:
    bot = get_bot(orch)
    if not bot.configured:
        logger.info("telegram channel off (no TELEGRAM_BOT_TOKEN)")
        return
    install_relay(orch, bot)
    bot.start()


_ON = re.compile(r"\b(on|enable)\b")


def handle(orch, command: str) -> bool:
    bot = get_bot(orch)
    c = (command or "").lower()
    if "status" in c or c.startswith("is ") or not re.search(r"\b(on|off|enable|disable)\b", c):
        orch.speak(bot.status_text())
        return True
    if _ON.search(c.replace("telegram", "")):
        if not bot.configured:
            orch.speak("Telegram needs TELEGRAM_BOT_TOKEN in your .env file first.")
            return True
        install_relay(orch, bot)
        bot.start()
        orch.speak("Telegram is on." if bot.allowed else "Telegram is on, but no chat is allowed yet. "
                   "Add your chat id to TELEGRAM_ALLOWED_CHAT_IDS.")
        return True
    bot.stop()
    orch.speak("Telegram is off.")
    return True


PATTERNS = [
    (r"^(?:what(?:'s| is) (?:the )?)?telegram(?: bot)? status\??$", 0.97),
    (r"^(?:is )?(?:the )?telegram(?: bot)? (?:on|running|working)\??$", 0.95),
    (r"^(?:turn|switch) (?:on|off) (?:the )?telegram(?: bot)?$", 0.97),
    (r"^(?:turn|switch) (?:the )?telegram(?: bot)? (?:on|off)$", 0.97),
    (r"^(?:enable|disable) (?:the )?telegram(?: bot)?$", 0.97),
]

feature_registry.register(
    "telegram_bot", handle,
    patterns=PATTERNS,
    summary="Telegram channel: report its status, or turn it on or off",
    effect="write", online=True, example="telegram status")
feature_registry.on_startup("telegram_bot", _startup)
