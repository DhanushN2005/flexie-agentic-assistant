"""The orchestrator routes in the same order as IntentRouter: add-on features before the generic overrides."""
import logging
import types

import pytest

from core import feature_registry
from core.orchestrator import FlexieOrchestrator
from core.router import IntentRouter


@pytest.fixture(scope="module")
def orch():
    feature_registry.load_all()
    o = FlexieOrchestrator.__new__(FlexieOrchestrator)
    o._route_cache, o._route_cache_max, o.logger = {}, 100, logging.getLogger("test")
    o.router, o.semantic_router, o.learning = IntentRouter(), None, None
    o.adaptive_router = types.SimpleNamespace(suggest=lambda c: None)
    return o


@pytest.mark.parametrize("text, intent", [
    ("add mute notifications to routine work mode", "routine_add_step"),   # used to mute the PC
    ("mute", "media"),
    ("set volume to 40", "media"),
    ("shut down the pc", "power"),
])
def test_feature_phrases_win_over_generic_overrides(orch, text, intent):
    assert FlexieOrchestrator._resolve_route(orch, text)[0] == intent


def test_negation_guard_still_applies(orch):
    assert FlexieOrchestrator._resolve_route(orch, "do not shut down the pc")[0] != "power"
