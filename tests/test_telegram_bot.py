"""Telegram channel: allowlist, limits, approval guard, reply relay, voice intent. No network (fake HTTP)."""
import queue

import pytest

from core.features import telegram_bot as tg

TOKEN = "123456:SECRET-token_value"


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._body = body or {"ok": True, "result": []}

    def json(self):
        return self._body


class FakeHTTP:
    def __init__(self, updates=None, fail=None):
        self.posts = []
        self.updates = updates or []
        self.fail = fail

    def post(self, url, json=None, timeout=None):
        if self.fail:
            raise self.fail
        self.posts.append((url, json))
        return Resp()

    def get(self, url, params=None, timeout=None):
        if self.fail:
            raise self.fail
        ups, self.updates = self.updates, []
        return Resp(body={"ok": True, "result": ups})


class Ctl:
    pending_confirmation = None


class Orch:
    def __init__(self):
        self.cmd_queue = queue.Queue()
        self.controller = Ctl()
        self.mail_draft = None
        self.said = []
        self.ui = []

    def speak(self, text, silent=False, record_chat=True):
        self.said.append(text)
        self.send_to_ui("SAY", text)

    def send_to_ui(self, tag, value):
        self.ui.append((tag, value))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(orch=None, allowed=(42,), **kw):
    http = FakeHTTP()
    clock = Clock()
    bot = tg.TelegramBot(TOKEN, set(allowed), orch=orch or Orch(), http=http, clock=clock,
                         wall=lambda: 5000.0, background=False, **kw)
    return bot, http, clock


def upd(chat, text="hi", uid=1, date=5000):
    m = {"chat": {"id": chat}, "date": date}
    if text is not None:
        m["text"] = text
    return {"update_id": uid, "message": m}


def texts(http):
    return [j["text"] for _, j in http.posts]


def test_parse_chat_ids():
    assert tg.parse_chat_ids(" 1, -100200, abc,,") == {1, -100200}


def test_allowed_text_is_queued_as_user():
    bot, http, _ = make()
    assert bot.handle_update(upd(42, "what's the weather")) == "queued"
    item = bot.orch.cmd_queue.get_nowait()
    assert item == "what's the weather" and item.source == "user"


def test_unknown_chat_gets_nothing_and_start_once(caplog):
    bot, http, _ = make()
    assert bot.handle_update(upd(7, "delete everything")) == "unknown"
    assert bot.orch.cmd_queue.empty()
    assert bot.handle_update(upd(7, "/start")) == "unknown_start"
    assert bot.handle_update(upd(7, "/start")) == "unknown"
    bot.drain_outbox()
    assert texts(http) == ["This chat isn't allowed. Ask the owner to add chat id 7"]
    assert "delete everything" not in caplog.text


def test_limits_length_non_text_and_rate():
    bot, http, clock = make()
    assert bot.handle_update(upd(42, "x" * 501)) == "too_long"
    assert bot.handle_update(upd(42, None)) == "not_text"
    n = sum(bot.handle_update(upd(42, f"hi {i}")) == "queued" for i in range(12))
    assert n == tg.RATE_LIMIT - 2               # the two rejected ones above count too
    assert bot.handle_update(upd(42, "more")) == "rate_limited"
    clock.t += 61
    assert bot.handle_update(upd(42, "later")) == "queued"


def test_stale_backlog_is_dropped():
    bot, _, _ = make()
    assert bot.handle_update(upd(42, "lock screen", date=5000 - 600)) == "stale"
    assert bot.orch.cmd_queue.empty()


def test_cannot_approve_pending_confirmation_unless_allowed():
    bot, http, _ = make()
    bot.orch.controller.pending_confirmation = "delete file x"
    assert bot.handle_update(upd(42, "confirm")) == "approval_blocked"
    assert bot.orch.cmd_queue.empty()
    bot.drain_outbox()
    assert texts(http) == ["Approve that on the PC."]
    bot2, _, _ = make(allow_approvals=True)
    bot2.orch.controller.pending_confirmation = "delete file x"
    assert bot2.handle_update(upd(42, "confirm")) == "queued"


def test_cannot_send_mail_draft_remotely():
    bot, _, _ = make()
    bot.orch.mail_draft = {"to": "a@b.c"}
    assert bot.handle_update(upd(42, "send it")) == "approval_blocked"
    assert bot.handle_update(upd(42, "what's the time")) == "queued"


def test_relay_window_and_no_double_send():
    orch = Orch()
    bot, http, clock = make(orch)
    tg.install_relay(orch, bot)
    assert tg.install_relay(orch, bot) is False                # idempotent
    orch.speak("not for telegram")                             # no command from telegram yet
    bot.handle_update(upd(42, "weather"))
    orch.speak("It's sunny.")                                  # speak + SAY: sent once
    orch.send_to_ui("STATE", "SPEAKING")
    clock.t += 21
    orch.speak("Too late.")
    bot.drain_outbox()
    assert texts(http) == ["It's sunny."]
    assert orch.said == ["not for telegram", "It's sunny.", "Too late."]


def test_send_failure_never_breaks_speech():
    orch = Orch()
    bot, http, _ = make(orch)
    http.fail = OSError(f"connection to https://api.telegram.org/bot{TOKEN}/sendMessage failed")
    tg.install_relay(orch, bot)
    bot.handle_update(upd(42, "weather"))
    orch.speak("Rain.")
    bot.drain_outbox()
    assert orch.said == ["Rain."]
    assert TOKEN not in bot.last_error and "***" in bot.last_error


def test_poll_once_advances_offset_and_errors_redacted(caplog):
    bot, http, _ = make()
    http.updates = [upd(42, "a", uid=5), upd(42, "b", uid=6)]
    assert bot.poll_once() == 2 and bot._offset == 7
    assert bot.orch.cmd_queue.qsize() == 2
    http.fail = ConnectionError(f"bot{TOKEN} unreachable")
    with pytest.raises(ConnectionError):
        bot.poll_once()
    assert TOKEN not in caplog.text


def _matches(phrase):
    import re
    return any(re.search(p, phrase, re.I) for p, _ in tg.PATTERNS)


def test_voice_intent_patterns_are_specific():
    for phrase in ("telegram status", "turn telegram off", "turn on telegram", "disable telegram", "is telegram running"):
        assert _matches(phrase), phrase
    for phrase in ("send a telegram to mom", "what is telegram", "open telegram", "turn off the lights"):
        assert not _matches(phrase), phrase


def test_router_sends_telegram_status_to_feature():
    from core import feature_registry as fr
    from core.router import IntentRouter
    fr.register("telegram_bot", tg.handle, patterns=tg.PATTERNS)      # survive other tests resetting the registry
    assert IntentRouter().route("telegram status")[0] == "telegram_bot"


def test_handle_without_token(monkeypatch):
    monkeypatch.setattr(tg, "_BOT", tg.TelegramBot("", set(), background=False))
    o = Orch()
    tg.handle(o, "telegram status")
    tg.handle(o, "turn telegram on")
    assert "TELEGRAM_BOT_TOKEN" in o.said[0] and "TELEGRAM_BOT_TOKEN" in o.said[1]


def test_handle_on_off(monkeypatch):
    bot, _, _ = make()
    started = []
    monkeypatch.setattr(bot, "start", lambda: started.append(1) or True)
    monkeypatch.setattr(tg, "_BOT", bot)
    o = Orch()
    tg.handle(o, "turn telegram on")
    tg.handle(o, "turn telegram off")
    assert started and o.said[0].startswith("Telegram is on") and o.said[-1] == "Telegram is off."
    assert bot._stop.is_set()
