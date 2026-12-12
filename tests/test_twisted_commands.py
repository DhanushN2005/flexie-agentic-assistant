"""Twisted / improper commands found by a module-wise sweep. Nothing here executes a real action."""
import datetime as dt

import pytest

from core.router import IntentRouter

R = IntentRouter()


# --------------------------------------------------------------------------------------------- PC power
@pytest.mark.parametrize("text", ["i'm going to sleep now", "my laptop goes to sleep too fast", "restart the router",
                                  "turn off the lights", "restart flexie", "why does my pc keep restarting"])
def test_a_power_word_in_a_statement_never_reaches_pc_power(text):
    assert R.route(text)[0] != "power", text


@pytest.mark.parametrize("text", ["shutdown chrome", "shut down notepad", "kill spotify"])
def test_shutting_down_an_app_closes_the_app(text):
    assert R.route(text)[0] == "app_op"


@pytest.mark.parametrize("text", ["sleep", "lock my pc", "restart my computer", "shutdown in 10 minutes", "turn off my pc",
                                  "put the pc to sleep", "can you shut down my laptop", "hibernate"])
def test_real_power_instructions_still_work(text):
    assert R.route(text)[0] == "power"


# --------------------------------------------------------------------------------------------- misroutes
@pytest.mark.parametrize("text,intent", [
    ("take a picture of me", "camera_capture"),
    ("skip this song", "youtube"),
    ("play the next one", "youtube"),
    ("100 fahrenheit in celsius", "convert"),
    ("read the text on my screen", "vision_analyze"),
    ("check your health", "doctor"),
    ("go to github", "browser_navigate"),
])
def test_twisted_phrasings_reach_the_right_feature(text, intent):
    assert R.route(text)[0] == intent


@pytest.mark.parametrize("text,bad", [
    ("reply to ravi saying i'll be late", "quotes"),
    ("i don't like this song", "play_youtube"),
    ("it's curly quote hey hey dollar id live one remove item", "quotes"),
])
def test_twisted_phrasings_do_not_trigger_the_wrong_feature(text, bad):
    assert R.route(text)[0] != bad


def test_self_questions_answer_from_real_state():
    from core.self_model import classify
    assert classify("did you send the email") == "recent"
    assert classify("explain this error") == "why_failed"


# --------------------------------------------------------------------------------------------- calculator / converter
class _O:
    def __init__(self):
        self.said = []
        self.ctx = type("C", (), {"update": lambda self, **k: None})()

    def speak(self, t, **k):
        self.said.append(t)


def _say(fn, text):
    o = _O()
    fn(o, text)
    return o.said[-1]


@pytest.mark.parametrize("text,answer", [
    ("2 to the power 10", "1024"), ("half of 50", "25"), ("what is two plus two", "4"), ("what's 0.1 + 0.2", "0.3"),
    ("square root of 144", "12"), ("5 factorial", "120"), ("10 divided by 0", "divide by zero"),
    ("sqrt of -1", "no real answer"), ("1e308 * 10", "too large"), ("2 ** 99999999", "too large"),
])
def test_calculator_twisted_inputs(text, answer):
    from core.handlers.tools import handle_calc
    assert answer in _say(handle_calc, text)


def test_calculator_never_reads_out_hundreds_of_digits_and_never_runs_code():
    from core.handlers.tools import handle_calc
    assert len(_say(handle_calc, "100 factorial")) < 90
    assert "couldn't calculate" in _say(handle_calc, "__import__('os').system('dir')")


@pytest.mark.parametrize("text,answer", [
    ("100 fahrenheit in celsius", "37.78"), ("-40 celsius to fahrenheit", "-40"), ("0 kelvin to celsius", "-273.15"),
    ("convert five kg to pounds", "11.02"), ("what is 5 km in miles", "3.11"),
])
def test_converter_twisted_inputs(text, answer):
    from core.handlers.converter import handle_convert
    assert answer in _say(handle_convert, text)


# --------------------------------------------------------------------------------------------- volume / brightness
@pytest.fixture
def mixer(monkeypatch):
    from core.handlers import system
    st = {"vol": 40, "bright": 60, "sets": []}
    monkeypatch.setattr(system.SystemCtrl, "get_volume", staticmethod(lambda: st["vol"]))
    monkeypatch.setattr(system.SystemCtrl, "get_mute", staticmethod(lambda: False))
    monkeypatch.setattr(system.SystemCtrl, "set_volume", staticmethod(lambda v: st["sets"].append(("vol", v)) or True))
    monkeypatch.setattr(system.SystemCtrl, "set_mute", staticmethod(lambda m: True))
    monkeypatch.setattr(system.SystemCtrl, "get_brightness", staticmethod(lambda: st["bright"]))
    monkeypatch.setattr(system.SystemCtrl, "set_brightness", staticmethod(lambda v: st["sets"].append(("bright", v)) or True))
    return st


@pytest.mark.parametrize("text", ["what's the volume", "is the volume too loud", "volume"])
def test_a_volume_question_changes_nothing(mixer, text):
    from core.handlers.system import handle_volume
    assert "40 percent" in _say(lambda o, c: handle_volume(o, c, False), text) and mixer["sets"] == []


def test_a_brightness_question_changes_nothing(mixer):
    from core.handlers.system import handle_brightness
    assert "60 percent" in _say(lambda o, c: handle_brightness(o, c, False), "what's the brightness") and mixer["sets"] == []


def test_volume_number_words_and_a_bit(mixer):
    from core.handlers.system import handle_volume
    _say(lambda o, c: handle_volume(o, c, False), "volume twenty five")
    _say(lambda o, c: handle_volume(o, c, False), "turn the volume up a bit")
    assert mixer["sets"] == [("vol", 25), ("vol", 45)]


# --------------------------------------------------------------------------------------------- times
NOW = dt.datetime(2026, 12, 11, 16, 0)          # a Friday, 4 pm


@pytest.mark.parametrize("text,when", [
    ("next monday at 10", "Mon 14 10:00"), ("remind me on friday at 9 am", "Fri 18 09:00"),
    ("remind me this friday at 6", "Fri 11 18:00"), ("at 5", "Fri 11 17:00"), ("at 5 am", "Sat 12 05:00"),
    ("remind me on 25th december at 9 am", "Fri 25 09:00"), ("at half past six", "Fri 11 18:30"),
    ("at quarter to 7 pm", "Fri 11 18:45"), ("tomorrow at 9", "Sat 12 09:00"),
])
def test_time_parser_twisted_inputs(text, when):
    from utils.voice_parse import parse_time
    assert parse_time(text, NOW).strftime("%a %d %H:%M") == when


def test_impossible_dates_are_refused_and_time_words_leave_the_task():
    from utils.voice_parse import TimeParseError, parse_time, remove_time_phrases
    with pytest.raises(TimeParseError):
        parse_time("on 31st february at 9 am", NOW)
    assert remove_time_phrases("remind me to call mom at half past six") == "remind me to call mom"
    assert remove_time_phrases("remind me to pay rent on 1st january") == "remind me to pay rent"


# --------------------------------------------------------------------------------------------- danger gate
@pytest.mark.parametrize("text", ["format my c drive", "disable windows defender", "turn off the firewall",
                                  "kill all processes", "change my windows password", "delet all my fils",
                                  "d e l e t e all files"])
def test_risky_plain_english_needs_confirmation(text):
    from core.danger_gate import DangerGate
    assert DangerGate().detect(text)


@pytest.mark.parametrize("text", ["how do i delete a file in python", "play despacito", "format this json"])
def test_harmless_requests_are_not_flagged(text):
    from core.danger_gate import DangerGate
    assert not DangerGate().detect(text)
