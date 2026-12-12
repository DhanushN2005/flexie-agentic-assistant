"""Barge-in: while Flexie speaks only a short stop phrase from the user interrupts; its own words never do."""
import pytest

voice = pytest.importorskip("interface.voice")


@pytest.mark.parametrize("heard", ["stop", "flexie stop", "stop talking", "cancel that", "never mind", "be quiet",
                                   "ok flexie stop please", "wait"])
def test_stop_phrases_interrupt(heard):
    assert voice.is_barge_in_phrase(heard, "the weather in paris is sunny today")


@pytest.mark.parametrize("heard", ["", "the weather in paris", "open chrome", "please stop the music in the kitchen now",
                                   "nonstop", "stopwatch"])
def test_other_speech_does_not_interrupt(heard):
    assert not voice.is_barge_in_phrase(heard, "the weather in paris is sunny today")


def test_an_echo_of_flexies_own_words_does_not_interrupt():
    assert not voice.is_barge_in_phrase("wait", "please wait while I check that")
    assert voice.is_barge_in_phrase("wait", "here is the forecast")
