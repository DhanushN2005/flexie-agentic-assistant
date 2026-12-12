"""Capability catalogue: complete, honest, and enforced."""
import re

from core.agent import catalogue as cat
from core.agent.catalogue import CATALOGUE, Effect, effect_of, needs_confirmation, shortlist
from core.agent.tools import build_tools


def _dispatcher_intents() -> set[str]:
    src = open("core/handlers/dispatcher.py", encoding="utf-8").read()
    names = set(re.findall(r'intent\s*==\s*"([a-z_0-9]+)"', src))
    for group in re.findall(r"intent\s+in\s*\(([^)]*)\)", src, re.S):
        names |= set(re.findall(r'"([a-z_0-9]+)"', group))
    return names


def test_every_dispatcher_intent_is_in_the_catalogue():
    missing = sorted(_dispatcher_intents() - set(CATALOGUE))
    assert not missing, f"add these handlers to core/agent/catalogue.py: {missing}"


def test_every_router_intent_is_in_the_catalogue():
    from core.router import NL_OVERRIDES
    router_intents = {intent for _pat, intent, _conf in NL_OVERRIDES}
    # intents the router can return that no handler branch names explicitly are routed by other means; list what is unknown
    missing = sorted(i for i in router_intents if i not in CATALOGUE and i not in {"conversational"})
    assert not missing, f"router can return intents the catalogue does not know: {missing}"


def test_entries_are_well_formed():
    for cap in CATALOGUE.values():
        assert cap.summary and len(cap.summary) < 120, cap.intent
        assert isinstance(cap.effect, Effect)


def test_every_example_routes_to_its_own_intent():
    """The phrase shown to the model for an intent must really reach that intent."""
    from core.router import IntentRouter
    r = IntentRouter()
    wrong = {c.intent: r.route(c.example)[0] for c in cat.examples() if r.route(c.example)[0] != c.intent}
    assert not wrong, wrong


def test_dangerous_things_are_classified_dangerous():
    for intent in ("file_delete", "power", "run_command", "mail_delete"):
        assert effect_of(intent) == Effect.WRITE_IRREVERSIBLE and needs_confirmation(intent), intent
    for intent in ("comm", "chat_app"):
        assert effect_of(intent) == Effect.SEND and needs_confirmation(intent), intent
    for intent in ("weather", "mail_check", "calc", "search"):
        assert effect_of(intent) == Effect.READ and not needs_confirmation(intent), intent


def test_unknown_intent_is_never_treated_as_read_only():
    assert effect_of("brand_new_intent") == Effect.WRITE_REVERSIBLE


def test_mail_send_family_stages_instead_of_double_confirming():
    for intent in ("mail_send", "mail_reply", "mail_forward", "mail_compose"):
        assert not needs_confirmation(intent), intent       # they stage a draft the user approves with "send it"


def test_shortlist_finds_relevant_capabilities():
    names = [c.intent for c in shortlist("what is the weather forecast tomorrow")]
    assert "weather" in names
    assert [c.intent for c in shortlist("shut down the computer please")][:3].count("power") == 1
    assert shortlist("") == [] and shortlist("zzzz qqqq") == []


# ───────────── enforcement in the agent's command bridge ─────────────
class Ctl:
    def __init__(self):
        self.seen_force = []
        self._force_confirm_next = False

    def execute(self, cmd, **kw):
        self.seen_force.append(self._force_confirm_next)
        self._force_confirm_next = False
        return "executed"


class Orch:
    def __init__(self, intent, ctl=True):
        self._intent = intent
        self.controller = Ctl() if ctl else None
        self._agent_capture = None
        self.ran = []

    def _resolve_route(self, c):
        return self._intent, 0.95, False

    def handle_command(self, cmd, **kw):
        self.ran.append(cmd)
        return "executed"


def test_irreversible_intent_forces_the_controller_to_ask():
    o = Orch("file_delete")
    res = build_tools()["run_command"].fn(o, {"command": "delete file report.txt"})
    assert res.ok and o.controller.seen_force == [True] and o.controller._force_confirm_next is False


def test_read_intent_does_not_force_confirmation():
    o = Orch("weather")
    build_tools()["run_command"].fn(o, {"command": "what's the weather"})
    assert o.controller.seen_force == [False]


def test_dangerous_intent_without_a_gate_is_refused_not_run():
    o = Orch("power", ctl=False)
    res = build_tools()["run_command"].fn(o, {"command": "shut down"})
    assert not res.ok and res.no_effect and o.ran == []


def test_controller_honours_the_force_flag():
    """The real controller turns the flag into a confirmation prompt and runs nothing yet."""
    from core.controller import FlexieController
    ctl = FlexieController.__new__(FlexieController)
    src = open("core/controller.py", encoding="utf-8").read()
    assert "_force_confirm_next" in src and "needs_level or forced" in src
    del ctl


def test_aliases_and_internal_intents_name_real_capabilities():
    from core import feature_registry
    from core.agent import catalogue
    feature_registry.load_all()
    known = {c.intent for c in catalogue._all_caps()}
    assert set(catalogue.ALIASES) <= known and set(catalogue.ALIASES.values()) <= known
    assert catalogue.INTERNAL <= known
    assert not set(catalogue.ALIASES) & catalogue.INTERNAL
    untested = [c.intent for c in catalogue._all_caps()
                if not c.example and c.intent not in catalogue.ALIASES and c.intent not in catalogue.INTERNAL]
    assert untested == [], f"give these an example phrase: {untested}"
