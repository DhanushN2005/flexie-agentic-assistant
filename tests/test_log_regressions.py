"""Bugs found by reading real usage logs (stop song, close tab, now playing, 'remain me')."""
import pytest

from core.handlers.media import handle_youtube
from core.router import IntentRouter

ROUTER = IntentRouter()


@pytest.mark.parametrize("phrase,intent", [
    ("what is the song name u re playing now", "youtube"), ("what song is this", "youtube"), ("which song is playing", "youtube"),
    ("now playing", "youtube"), ("stop song", "youtube"), ("stop music", "youtube"), ("pause music", "youtube"),
    ("play song name from jailer", "play_youtube"), ("play song from jailer 2", "play_youtube"),
    ("remain me after 10 min to ask rishi about stnix", "remind_me"), ("remind me after 10 min to call mom", "remind_me"),
])
def test_routes(phrase, intent):
    assert ROUTER.route(phrase)[0] == intent


class _Voice:
    suppress_asr = True


class _Ctx:
    active_engine = None
    last_query = None


class _Orch:
    def __init__(self, yt):
        self.yt, self.spoken, self.navigated = yt, [], []
        self.ctx, self.voice = _Ctx(), _Voice()
        self.browser = type("B", (), {"navigate": lambda s, u: self.navigated.append(u)})()

    def speak(self, t, **k):
        self.spoken.append(t)


class _YT:
    def __init__(self, active=True):
        self.active = active

    def is_session_active(self):
        return self.active

    def get_video_info(self):
        return "Now playing Putaapu Gang Song - Jailer 2"


def test_now_playing_question_is_answered_from_the_player_and_never_searched():
    o = _Orch(_YT())
    assert handle_youtube(o, "what is the song name u re playing now") is True
    assert o.spoken == ["Now playing Putaapu Gang Song - Jailer 2"] and not o.navigated


def test_now_playing_without_a_session_says_so():
    o = _Orch(_YT(active=False))
    assert handle_youtube(o, "what song is this") is True
    assert "nothing" in o.spoken[0].lower() and not o.navigated


@pytest.mark.parametrize("phrase,intent", [("close u tube", "youtube"), ("close the youtube tab", "youtube"), ("close youtube", "youtube")])
def test_close_youtube_tab_routes_to_the_player_not_an_app_called_u_tube(phrase, intent):
    assert ROUTER.route(phrase)[0] == intent


@pytest.mark.parametrize("phrase,intent", [
    ("set volume to 30%", "media"), ("set volume by 20", "media"), ("down volume by 20", "media"), ("stop song", "youtube"),
    ("pause the music", "youtube"), ("next song", "youtube"), ("what song is this", "youtube"), ("mute", "media"),
])
def test_one_plain_control_runs_directly_without_the_cloud_agent(phrase, intent):
    from core.agent.gate import should_use_agent
    use, why = should_use_agent(phrase, intent, ROUTER.route(phrase)[1], False, 0, "user", mode="on", have_brain=True)
    assert use is False and "exact" in why


@pytest.mark.parametrize("phrase", ["play something relaxing and set the volume to 30", "set the volume to 30 and open spotify"])
def test_several_actions_still_go_to_the_agent(phrase):
    from core.agent.gate import should_use_agent
    use, _ = should_use_agent(phrase, "media", 0.99, False, 0, "user", mode="on", have_brain=True)
    assert use is True


# ── second log ──────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("phrase,intent", [
    ("close the song", "youtube"), ("end the music", "youtube"), ("play iin full screen", "youtube"), ("full screen", "youtube"),
    ("what u send", "mail_sent"), ("what did you send", "mail_sent"), ("show my sent mails", "mail_sent"),
])
def test_second_log_routes(phrase, intent):
    assert ROUTER.route(phrase)[0] == intent


@pytest.mark.parametrize("phrase,action", [("close the song", "pause"), ("end the music", "pause"), ("play iin full screen", "fullscreen")])
def test_close_the_song_pauses_and_full_screen_is_a_player_control(phrase, action):
    o = _Orch(type("Y", (), {"calls": [], "is_session_active": lambda s: True,
                              "control_player": lambda s, a: (s.calls.append(a), "ok")[1]})())
    assert handle_youtube(o, phrase) is True
    assert o.yt.calls == [action] and not o.navigated


@pytest.mark.parametrize("word", ["yes", "yeah", "okay", "go on", "no", "thanks", "continue"])
def test_a_lone_yes_or_okay_is_never_searched(word):
    from core.handlers.dispatcher import handle_conversational

    class FakeOrch:
        def __init__(self):
            self.spoken, self.ctx = [], type("C", (), {"last_spoken": ""})()
            self.brain = type("B", (), {"ask": lambda *a, **k: (_ for _ in ()).throw(AssertionError("model/search must not be called"))})()

        def speak(self, t, **k):
            self.spoken.append(t)

    o = FakeOrch()
    assert handle_conversational(o, word) is True and len(o.spoken) == 1 and "web search" not in o.spoken[0].lower()


def test_a_lone_yes_after_an_expired_question_says_so():
    from core.handlers.dispatcher import handle_conversational

    class FakeOrch:
        spoken = []
        ctx = type("C", (), {"last_spoken": "Do you want to cancel the ongoing project build?"})()

        def speak(self, t, **k):
            self.spoken.append(t)

    o = FakeOrch()
    handle_conversational(o, "yes")
    assert "expired" in o.spoken[0]


def test_closing_sentence_that_only_repeats_the_command_is_dropped():
    from core.agent.loop import _restates
    assert _restates("Done, volume is set to 30 percent.", ["Volume is 30 percent."])
    assert not _restates("There are no action items, dates, or amounts for you.", ["It is a Zoho newsletter, not a request for you."])


def test_list_numbers_are_not_sentence_ends_for_speech():
    import re
    pat = r"(?<=[!?])\s+|(?<=[^\d\s][.])\s+"
    parts = re.split(pat, "I found several matches: 1. script.py in Desktop; 2. scripts in ZAP. Please tell me which number you mean.")
    assert len(parts) == 2 and parts[0].endswith("ZAP.")


def test_opencode_may_run_harmless_version_checks_and_out_null():
    from core.coding_agents import _OPENCODE_ALLOW
    for rule in ("Out-Null*", "pip --version*", "python --version*", "npm --version*"):
        assert rule in _OPENCODE_ALLOW


# ── failures that were silent: the model call failing must be spoken, never swallowed ──────────────────────────
class _FailBrain:
    def translate(self, *a, **k):
        raise RuntimeError("429 rate limited")

    def ask(self, *a, **k):
        raise RuntimeError("429 rate limited")


class _SpeakOrch:
    def __init__(self, brain):
        self.brain, self.spoken = brain, []
        self.ctx = type("C", (), {"update": lambda s, **k: None, "browser_open": False, "last_query": None,
                                  "current_topic": None, "last_search": None})()

    def speak(self, t, **k):
        self.spoken.append(t)

    def send_to_ui(self, *a, **k):
        pass


def test_translate_says_so_when_the_model_fails():
    from core.handlers.tools import handle_translate
    o = _SpeakOrch(_FailBrain())
    assert handle_translate(o, "translate hello to french") is True
    assert any("couldn't translate" in s for s in o.spoken)


def test_translate_with_an_empty_answer_says_so():
    from core.handlers.tools import handle_translate
    o = _SpeakOrch(type("B", (), {"translate": lambda s, *a: ""})())
    assert handle_translate(o, "translate hello to french") is True
    assert any("couldn't translate" in s for s in o.spoken)


def test_knowledge_search_says_so_when_the_model_fails(monkeypatch):
    import core.handlers.search as s
    monkeypatch.setattr(s, "open_url_in_chrome", lambda url: True)
    monkeypatch.setattr(s, "_wants_browser_search", lambda c, o: False)
    o = _SpeakOrch(_FailBrain())
    assert s.handle_search(o, "what is photosynthesis") is True
    assert any("couldn't get an answer" in x for x in o.spoken)


@pytest.mark.parametrize("phrase", ["go ahead and send it", "send it please", "just send it", "please send the mail now"])
def test_more_ways_to_say_send_it_are_understood(phrase):
    from core.handlers.mail import _SEND_RE
    assert _SEND_RE.match(phrase)


def test_unclear_reply_with_a_waiting_draft_asks_instead_of_failing():
    import time

    from core.handlers.mail import handle_mail_send_pending
    o = _SpeakOrch(None)
    o.mail_draft = {"kind": "send", "to": "bob@example.com", "subject": "s", "body": "b", "since": time.monotonic()}
    assert handle_mail_send_pending(o, "send the mail to the usual people") is True
    assert any("send it" in x and "cancel" in x for x in o.spoken) and o.mail_draft is not None       # asked, did not send


def test_media_filter_hears_commands_not_lyrics():
    from interface.voice import VoiceInterface
    f = VoiceInterface._is_command_while_media
    for ok in ["stop the music", "set volume to 20 percent", "flexie play something else", "next", "pause"]:
        assert f(ok), ok
    for bad in ["i been waiting for you all night long baby", "oh oh oh yeah yeah", "kannala kannala"]:
        assert not f(bad), bad


def test_confirmation_vocabulary_is_wide_but_still_fails_closed():
    from core.danger_gate import DangerGate
    g = DangerGate()
    for t in ["okay", "alright then", "approve it", "sounds good", "go on", "yes please"]:
        assert g.is_confirmation(t) and not g.is_cancellation(t), t
    for t in ["no thanks", "reject", "not now", "hold on", "cancel it", "deny"]:
        assert g.is_cancellation(t) and not g.is_confirmation(t), t
    assert not g.is_confirmation("okay but delete everything")


def test_heard_bye_flexie_is_not_a_purchase():
    from core.danger_gate import DangerGate
    from core.router import IntentRouter
    assert not DangerGate().detect("buy flexi")
    assert IntentRouter().route("buy flexi")[0] == "exit"
    assert DangerGate().detect("buy a laptop")


def test_approval_card_closes_when_voice_resolves_it():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest = __import__("pytest")
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from interface import ui
    app = QApplication.instance() or QApplication([])
    sent = []

    host = [c for c in vars(ui).values() if isinstance(c, type) and hasattr(c, "_show_approval_popup")]
    if not host:
        pytest.skip("UI class not found")
    cls = host[0]
    from PyQt6.QtWidgets import QWidget
    w = QWidget()
    w._send_udp = lambda m: sent.append(m)
    w._approval_dialog = None
    w._pending_approval_id = None
    w._close_approval_popup = lambda o="": cls._close_approval_popup(w, o)
    cls._show_approval_popup(w, '{"action": "delete file x", "id": "r1"}')
    dlg = w._approval_dialog
    assert dlg is not None and dlg.isVisible()
    w._close_approval_popup("rejected")            # what APPROVAL_RESOLVED does
    app.processEvents()
    assert w._approval_dialog is None and sent == []        # closed, and no duplicate REJECT sent back


def test_vision_mode_says_it_was_removed():
    from core.handlers.vision_mode import handle_vision_mode
    said = []

    class FakeOrch:
        def speak(self, t, **k):
            said.append(t)
    assert handle_vision_mode(FakeOrch(), "open vision mode") is True
    assert "removed" in said[0] and "check my screen" in said[0]
