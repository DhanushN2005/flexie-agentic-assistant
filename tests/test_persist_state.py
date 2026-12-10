"""Email draft, pending agent question, mail list and conversation survive a restart (and still expire on time)."""
import json
import time
from types import SimpleNamespace

from core import persist_state as ps
from core.conversation_state import ConversationState


def orch(**kw):
    o = SimpleNamespace(mail_draft=None, agent_pending=None, email=SimpleNamespace(_last_inbox=[]), convo=ConversationState(None))
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def test_draft_survives_a_restart_and_keeps_its_age(tmp_path):
    p = str(tmp_path / "s.json")
    a = orch(mail_draft={"kind": "send", "to": "x@y.com", "subject": "hi", "body": "hello", "since": time.monotonic() - 100})
    assert ps.save(a, p)
    b = orch()
    assert "mail_draft" in ps.restore(b, p)
    assert b.mail_draft["to"] == "x@y.com" and b.mail_draft["body"] == "hello"
    assert 95 <= time.monotonic() - b.mail_draft["since"] <= 130          # the age carried over, it did not reset to zero


def test_time_spent_closed_counts_toward_expiry(tmp_path):
    p = str(tmp_path / "s.json")
    a = orch(mail_draft={"kind": "send", "to": "x@y.com", "subject": "", "body": "b", "since": time.monotonic()})
    ps.save(a, p)
    data = json.load(open(p))
    data["saved"] -= 500                                                    # Flexie was closed for 500 seconds
    json.dump(data, open(p, "w"))
    b = orch()
    ps.restore(b, p)
    assert time.monotonic() - b.mail_draft["since"] >= 500


def test_pending_question_and_mail_list_survive(tmp_path):
    p = str(tmp_path / "s.json")
    a = orch(agent_pending={"transcript": ["USER: x", "ASSISTANT_ASKED: which?"], "query": "send it", "since": time.monotonic()},
             email=SimpleNamespace(_last_inbox=[{"from": "a@b.c", "subject": "Bill", "id": "9"}]))
    ps.save(a, p)
    b = orch()
    got = ps.restore(b, p)
    assert {"agent_pending", "last_inbox"} <= set(got)
    assert b.agent_pending["query"] == "send it" and b.agent_pending["transcript"][-1].endswith("which?")
    assert b.email._last_inbox[0]["subject"] == "Bill"


def test_conversation_tracker_survives(tmp_path):
    p = str(tmp_path / "s.json")
    a = orch()
    a.convo.record("search for the smart phone under 25 k", "research", True, "x")
    ps.save(a, p)
    b = orch()
    assert "convo" in ps.restore(b, p)
    assert b.convo.resolve("flipkart too") == "search for smartphone under 25k flipkart"


def test_nothing_to_keep_removes_the_file(tmp_path):
    p = str(tmp_path / "s.json")
    ps.save(orch(mail_draft={"kind": "send", "to": "x@y.com", "subject": "", "body": "b", "since": time.monotonic()}), p)
    assert (tmp_path / "s.json").exists()
    ps.save(orch(), p)                                                      # the draft was sent or cancelled
    assert not (tmp_path / "s.json").exists()


def test_old_or_broken_files_are_ignored_and_live_state_is_not_overwritten(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{broken")
    assert ps.restore(orch(), str(p)) == []
    json.dump({"saved": time.time() - 3 * 86400, "mail_draft": {"to": "x@y.com", "_age": 1}}, open(p, "w"))
    assert ps.restore(orch(), str(p)) == []
    ps.save(orch(mail_draft={"kind": "send", "to": "old@y.com", "subject": "", "body": "", "since": time.monotonic()}), str(p))
    live = orch(mail_draft={"kind": "send", "to": "new@y.com", "subject": "", "body": "", "since": time.monotonic()})
    ps.restore(live, str(p))
    assert live.mail_draft["to"] == "new@y.com"


def test_tests_never_touch_the_real_state_file():
    assert ps.save(orch(mail_draft={"to": "x@y.com", "since": 0})) is False
