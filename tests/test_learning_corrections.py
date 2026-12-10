import time

from learning_helpers import make_orch

from core.learning import corrections, policy
from core.learning.corrections import Detector, Turn


def T(cmd, intent, ok=True, dt=0.0, tainted=False, source="user", base=1000.0):
    return Turn(cmd, intent, ok, base + dt, tainted, source)


def test_rephrase_after_failure_is_a_correction():
    d = Detector()
    assert d.observe(T("gimme some tunes", "unknown", ok=False, dt=0)) is None
    c = d.observe(T("play some music", "play_music", ok=True, dt=10))
    assert c and c.capability == "play_music" and c.phrase == "gimme some tunes" and c.source == "rephrase"


def test_a_slow_rephrase_is_not_a_correction():
    d = Detector()
    d.observe(T("gimme some tunes", "unknown", ok=False, dt=0))
    assert d.observe(T("play some music", "play_music", dt=45)) is None


def test_an_unrelated_next_command_is_only_a_candidate_and_is_never_used_until_seen_twice(tmp_path):
    d = Detector()
    d.observe(T("gimme some tunes", "unknown", ok=False, dt=0))
    c = d.observe(T("what time is it", "time", dt=5))
    assert c is not None                                   # a first sighting is recorded, but unconfirmed ...
    s = make_orch(tmp_path).learning.store
    s.add_correction(c.phrase, c.capability, None, c.source)
    assert corrections.retrieve(s, "gimme some tunes") == []     # ... so it is never used


def test_undo_then_working_command_is_a_correction():
    d = Detector()
    d.observe(T("lower it a bit", "volume", ok=True, dt=0))
    assert d.observe(T("undo", "undo", dt=5)) is None
    c = d.observe(T("dim the screen", "brightness", dt=12))
    assert c and c.capability == "brightness" and c.source == "undo"


def test_explicit_correction_sets_up_the_next_turn():
    assert corrections.parse_explicit("no, I meant open chrome") == "open chrome"
    assert corrections.parse_explicit("not that, play the song") == "play the song"
    assert corrections.parse_explicit("no thanks") is None
    d = Detector()
    d.observe(T("open the thing", "unknown", ok=False, dt=0))
    assert d.start_explicit("open chrome", now=1005.0)
    c = d.observe(T("open chrome", "open_app", dt=6))
    assert c and c.source == "explicit" and c.phrase == "open the thing"


def test_tainted_turns_never_make_corrections():
    d = Detector()
    d.observe(T("read that mail", "unknown", ok=False, dt=0, tainted=True))
    assert d.observe(T("open chrome", "open_app", dt=3)) is None
    d = Detector()
    d.observe(T("gimme tunes", "unknown", ok=False, dt=0))
    assert d.observe(T("play music", "play_music", dt=3, tainted=True)) is None


def test_non_user_sources_are_ignored():
    d = Detector()
    d.observe(T("gimme tunes", "unknown", ok=False, dt=0))
    assert d.observe(T("play music", "play_music", dt=3, source="planner")) is None


def test_safety_capabilities_are_never_the_target():
    d = Detector()
    d.observe(T("do the thing", "unknown", ok=False, dt=0))
    assert d.observe(T("do the thing now", "confirm", dt=3)) is None


def test_promotion_needs_two_sightings(tmp_path):
    o = make_orch(tmp_path)
    s = o.learning.store
    r1 = s.add_correction("gimme some tunes", "play_music", None, "rephrase")
    assert not r1["confirmed"] and corrections.retrieve(s, "gimme some tunes") == []
    r2 = s.add_correction("gimme some tunes", "play_music", None, "rephrase")
    assert r2["confirmed"]
    hits = corrections.retrieve(s, "gimme some tunes")
    assert hits and hits[0]["capability"] == "play_music"


def test_explicit_yes_confirms_after_one(tmp_path):
    o = make_orch(tmp_path)
    s = o.learning.store
    row = s.add_correction("open the thing", "open_app", None, "explicit")
    assert not row["confirmed"]
    o.learning._ask_yes = (row["id"], time.monotonic())
    assert o.learning.intercept("yes, always") is True
    assert corrections.retrieve(s, "open the thing")


def test_similarity_threshold(tmp_path):
    o = make_orch(tmp_path)
    s = o.learning.store
    for _ in range(2):
        s.add_correction("gimme some tunes please", "play_music", None, "rephrase")
    assert corrections.retrieve(s, "gimme some tunes")
    assert corrections.retrieve(s, "open the calendar") == []


def test_route_hint_is_capped_and_never_authoritative(tmp_path):
    o = make_orch(tmp_path)
    for _ in range(2):
        o.learning.store.add_correction("gimme some tunes", "play_music", None, "rephrase")
    intent, conf = o.learning.route_hint("gimme some tunes")
    assert intent == "play_music" and conf <= 0.9 < 0.95


def test_a_learned_route_to_a_confirmation_capability_is_never_used_as_a_route(tmp_path):
    o = make_orch(tmp_path)
    for _ in range(2):
        o.learning.store.add_correction("get rid of it all", "power", None, "rephrase")
    assert o.learning.route_hint("get rid of it all") is None            # the agent may see it as a hint, the router never acts on it


def test_hint_block_is_quoted_data(tmp_path):
    o = make_orch(tmp_path)
    for _ in range(2):
        o.learning.store.add_correction("gimme some tunes", "play_music", None, "rephrase")
    block = o.learning.prompt_hint("gimme some tunes")
    assert "gimme some tunes" in block and "advisory" in block and "never change what needs confirmation" in block


def test_a_new_correction_for_the_same_phrase_replaces_the_old(tmp_path):
    s = make_orch(tmp_path).learning.store
    s.add_correction("tunes", "play_music", None, "rephrase")
    s.add_correction("tunes", "youtube", None, "rephrase")
    rows = s.snapshot()["corrections"]
    assert len(rows) == 1 and rows[0]["capability"] == "youtube"


def test_cap_keeps_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "MAX_CORRECTIONS", 5)
    s = make_orch(tmp_path).learning.store
    for i in range(9):
        s.add_correction(f"phrase number {i}", "open_app", None, "rephrase")
    assert s.counts()["corrections"] == 5


def test_unconfirmed_corrections_expire_but_confirmed_stay(tmp_path):
    s = make_orch(tmp_path).learning.store
    s.add_correction("old unconfirmed", "open_app", None, "rephrase")
    s.add_correction("old confirmed", "open_app", None, "rephrase", confirmed=True)
    far = time.time() + (policy.EXPIRY_DAYS + 1) * 86400
    assert s.expire(now=far) == 1
    assert [r["phrase"] for r in s.snapshot()["corrections"]] == ["old confirmed"]
