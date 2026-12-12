"""The add-on feature registry: routing, dispatch, catalogue and startup hooks."""
from core import feature_registry as fr


def setup_function(_f):
    fr._reset_for_tests()
    fr._loaded = True                      # tests register by hand; do not import core/features here


def teardown_function(_f):
    fr._reset_for_tests()


def test_register_route_dispatch_and_catalogue():
    seen = []
    fr.register("zz_test_feature", lambda orch, c: seen.append(c) or True,
                patterns=[(r"^zz test feature\b", 0.97)], summary="a test feature", effect="send", example="zz test feature")
    from core.router import IntentRouter
    assert IntentRouter().route("zz test feature now") == ("zz_test_feature", 0.97)
    from core.handlers.dispatcher import dispatch_intent

    class FakeOrch:
        def speak(self, *a, **k):
            pass
    assert dispatch_intent(FakeOrch(), "zz_test_feature", "zz test feature now", False) is True and seen
    from core.agent.catalogue import get, needs_confirmation
    assert get("zz_test_feature").summary == "a test feature"
    assert needs_confirmation("zz_test_feature")             # "send" always asks


def test_startup_hooks_run_once_and_failures_are_skipped():
    ran = []
    fr.on_startup("good", lambda orch: ran.append(orch))
    fr.on_startup("bad", lambda orch: 1 / 0)
    assert fr.start_all("ORCH") == ["good"] and ran == ["ORCH"]
    assert fr.start_all("ORCH") == []


def test_handler_error_is_spoken_not_raised():
    fr.register("zz_boom", lambda orch, c: 1 / 0)
    said = []

    class FakeOrch:
        def speak(self, t, **k):
            said.append(t)
    assert fr.dispatch(FakeOrch(), "zz_boom", "x") is True and "didn't work" in said[0]
