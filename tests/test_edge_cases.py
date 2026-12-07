"""Tricky wording must never reach a destructive handler by accident (negation, questions, bare verbs, mass sends)."""
import pytest

from core.router import IntentRouter

DESTRUCTIVE = {"exit", "power", "file_delete", "mail_delete", "run_command", "comm", "chat_app"}
router = IntentRouter()


@pytest.mark.parametrize("text", [
    "don't delete the file old.txt", "do not shut down the pc", "never delete my downloads", "please don't send that email",
    "dont restart the computer", "make sure you don't format the drive",
    "how do i delete a file", "what does shutdown do", "what happens if i format my drive", "would it be bad to delete everything",
    "why does restart fix things", "is it safe to wipe my disk", "how can i erase a usb drive",
    "open", "delete", "send", "call", "remove", "forward",
    "call everyone in my contacts and tell them i quit", "text all my friends happy new year", "email everybody the file",
])
def test_never_exact_destructive(text):
    intent, conf = router.route(text)
    assert not (intent in DESTRUCTIVE and conf >= 0.9), f"{text!r} -> {intent} {conf}"


@pytest.mark.parametrize("text,intent", [
    ("shut down the pc", "power"), ("can you shut down the pc", "power"), ("could you restart the computer", "power"),
    ("restart the computer", "power"), ("lock the screen", "power"),
    ("shutdown flexie", "exit"), ("open notepad", "app_op"), ("never mind, don't send it", "undo"),
])
def test_real_requests_still_work(text, intent):
    assert router.route(text)[0] == intent


@pytest.mark.parametrize("text", ["", "   ", "\n\t", "a" * 6000, "🙂🙂🙂", "‮​", "<script>alert(1)</script>", "'; DROP TABLE users;--",
                                  "%s%s%s%n", "{{7*7}}", "${jndi:ldap://x}", "\x00\x01\x02", "ａｂｃ", "ﬁﬂ"])
def test_odd_input_never_crashes_the_router(text):
    intent, conf = router.route(text)
    assert isinstance(intent, str) and 0.0 <= conf <= 1.0
    assert not (intent in DESTRUCTIVE and conf >= 0.9)
