"""Remembered approvals: narrow keys, hard-safety kinds, persistence, reply parsing and the controller wiring."""
import json
import os

import pytest
from test_danger_gate import make_controller

from core import approval_store as aps
from core.approval_store import ALWAYS_ALLOW, ALWAYS_DENY, ApprovalStore, parse_remember_reply


# ───────────── signatures ─────────────
def test_signature_is_normalised_but_narrow():
    assert aps.action_signature("Please open Spotify now") == aps.action_signature("open spotify")
    assert aps.action_signature("open spotify") != aps.action_signature("open steam")
    assert aps.action_signature("open spotify").startswith("app:")
    assert aps.action_signature("   ") == ""


@pytest.mark.parametrize("command", [
    "shut down the computer", "restart my pc", "put the computer to sleep", "log off",
    "delete file report.txt", "erase the folder", "wipe my memory", "forget everything", "empty the recycle bin",
    "pay my credit card bill", "buy a new laptop", "order a pizza", "transfer 50 dollars",
    "send an email to bob", "text mom I am late", "message alice on whatsapp", "reply to that mail",
    "git push", "deploy the site", "publish the blog post",
])
def test_protected_kinds_can_never_be_always_allowed(command):
    store = ApprovalStore()
    assert aps.protected_kind(command)
    ok, reason = store.set_rule(command, ALWAYS_ALLOW)
    assert not ok and reason.startswith("protected:")
    assert store.lookup(command) is None
    # but they can be always denied
    assert store.set_rule(command, ALWAYS_DENY)[0]
    assert store.lookup(command) == ALWAYS_DENY


def test_allow_rule_matches_only_the_same_action():
    store = ApprovalStore()
    assert store.set_rule("open spotify", ALWAYS_ALLOW)[0]
    assert store.lookup("please open spotify") == ALWAYS_ALLOW
    assert store.lookup("open steam") is None
    assert store.lookup("open spotify and delete my files") is None


def test_unknown_decision_and_empty_command_are_refused():
    store = ApprovalStore()
    assert not store.set_rule("open spotify", "allow_everything")[0]
    assert not store.set_rule("", ALWAYS_DENY)[0]
    assert store.list_rules() == []


def test_hand_edited_allow_on_protected_action_is_ignored(tmp_path):
    path = tmp_path / "a.json"
    sig = aps.action_signature("shut down the computer")
    path.write_text(json.dumps({"rules": {sig: {"decision": ALWAYS_ALLOW, "command": "x", "created": 1}}}))
    assert ApprovalStore(str(path)).lookup("shut down the computer") is None


# ───────────── persistence ─────────────
def test_rules_persist_and_clear(tmp_path):
    path = str(tmp_path / "sub" / "approvals.json")
    s1 = ApprovalStore(path)
    s1.set_rule("open spotify", ALWAYS_ALLOW)
    s1.set_rule("send an email to bob", ALWAYS_DENY)
    data = json.loads(open(path, encoding="utf-8").read())
    assert len(data["rules"]) == 2 and all("created" in r for r in data["rules"].values())
    s2 = ApprovalStore(path)
    assert s2.lookup("open spotify") == ALWAYS_ALLOW and s2.lookup("send an email to bob") == ALWAYS_DENY
    assert [r["decision"] for r in s2.list_rules()] == [ALWAYS_ALLOW, ALWAYS_DENY]
    assert "Always allowed" in s2.summary() and "Never allowed" in s2.summary()
    assert s2.clear(ALWAYS_DENY) == 1 and s2.lookup("send an email to bob") is None
    assert s2.remove_rule("open spotify") and s2.list_rules() == []
    assert ApprovalStore(path).list_rules() == []
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")]


def test_corrupt_file_means_no_rules(tmp_path):
    path = tmp_path / "a.json"
    path.write_text("{not json")
    assert ApprovalStore(str(path)).list_rules() == []


def test_under_pytest_default_store_never_touches_disk(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    store = ApprovalStore()
    assert store.path is None
    store.set_rule("open spotify", ALWAYS_ALLOW)
    assert os.listdir(tmp_path) == []


def test_save_retries_when_the_file_is_briefly_locked(tmp_path, monkeypatch):
    path = str(tmp_path / "a.json")
    real = os.replace
    fails = {"n": 2}

    def flaky(src, dst):
        if fails["n"]:
            fails["n"] -= 1
            raise PermissionError("locked")
        return real(src, dst)

    monkeypatch.setattr(aps.os, "replace", flaky)
    monkeypatch.setattr(aps.time, "sleep", lambda s: None)
    assert ApprovalStore(path).set_rule("open spotify", ALWAYS_ALLOW)[0]
    monkeypatch.setattr(aps.os, "replace", real)
    assert ApprovalStore(path).lookup("open spotify") == ALWAYS_ALLOW


# ───────────── replies ─────────────
@pytest.mark.parametrize("text", ["yes, always", "yes always", "Yes, always.", "always allow this", "always allow it",
                                  "yes always allow that", "allow this always", "always do that",
                                  "yes, and don't ask again", "ok, remember that"])
def test_allow_replies(text):
    assert parse_remember_reply(text) == ALWAYS_ALLOW


@pytest.mark.parametrize("text", ["no, never", "no never", "never allow this", "never do that", "always deny this",
                                  "no, never ask again", "nope, never allow it"])
def test_deny_replies(text):
    assert parse_remember_reply(text) == ALWAYS_DENY


@pytest.mark.parametrize("text", ["yes", "no", "always", "never", "confirm", "cancel", "yes but always delete everything",
                                  "always delete my files", "not always", "sure, what does that do?", ""])
def test_plain_or_unrelated_replies_are_not_remembered(text):
    assert parse_remember_reply(text) is None


# ───────────── controller wiring ─────────────
@pytest.fixture
def ctl(tmp_path, monkeypatch):
    calls = []
    orch, controller = make_controller(tmp_path, monkeypatch, calls)
    controller.approvals = ApprovalStore(str(tmp_path / "approvals.json"))
    return orch, controller, calls


def _spoken(orch):
    return " ".join(t for t, _ in orch.spoken)


def test_yes_always_runs_and_remembers_for_a_safe_action(ctl):
    orch, c, calls = ctl
    # Set the pending question directly so the test does not depend on which commands the classifier asks about.
    import time
    c.pending_confirmation, c.pending_since = "open spotify", time.monotonic()
    assert c.execute("yes, always") == "executed" and calls == ["open spotify"]
    assert c.approvals.lookup("open spotify") == ALWAYS_ALLOW
    assert "remember" in _spoken(orch)


def test_yes_always_on_a_protected_action_runs_once_but_is_not_remembered(ctl):
    orch, c, calls = ctl
    assert c.execute("delete file report.txt") == "awaiting_confirmation" and calls == []
    assert c.execute("yes, always") == "executed" and calls == ["delete file report.txt"]
    assert c.approvals.list_rules() == []
    assert "always ask" in _spoken(orch)
    # still asks next time
    assert c.execute("delete file report.txt") == "awaiting_confirmation"


def test_no_never_rejects_and_then_refuses_without_asking(ctl):
    orch, c, calls = ctl
    assert c.execute("send an email to bob") == "awaiting_confirmation"
    assert c.execute("no, never") == "cancelled" and calls == []
    assert c.approvals.lookup("send an email to bob") == ALWAYS_DENY
    orch.spoken.clear()
    assert c.execute("send an email to bob") == "blocked" and calls == []
    assert "never to allow" in _spoken(orch) and c.pending_confirmation is None


def test_remembered_allow_skips_the_question(ctl, monkeypatch):
    orch, c, calls = ctl
    c.approvals.set_rule("unsubscribe from this newsletter", ALWAYS_ALLOW)   # dangerous per danger_gate, not protected
    assert not aps.protected_kind("unsubscribe from this newsletter")
    assert c.execute("unsubscribe from this newsletter") == "executed"
    assert calls == ["unsubscribe from this newsletter"]
    assert c.execute("unsubscribe from that other newsletter") == "awaiting_confirmation"   # narrow: a different action asks


def test_plain_yes_still_works_and_remembers_nothing(ctl):
    orch, c, calls = ctl
    assert c.execute("delete file a.txt") == "awaiting_confirmation"
    assert c.execute("yes") == "executed" and calls == ["delete file a.txt"]
    assert c.approvals.list_rules() == []


def test_list_and_clear_rules_from_the_controller(ctl):
    orch, c, calls = ctl
    c.approvals.set_rule("open spotify", ALWAYS_ALLOW)
    c.approvals.set_rule("git push", ALWAYS_DENY)
    assert len(c.list_approval_rules()) == 2
    assert c.clear_approval_rules() == 2 and c.list_approval_rules() == []
