"""training/mine_traces.py on small fake logs: labels, corrections, failures, privacy, dedupe, holdout."""
from __future__ import annotations

import json
from pathlib import Path

from training import mine_traces as mt


def _write(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((json.dumps(x) if isinstance(x, dict) else x) + "\n" for x in lines), encoding="utf-8")
    return path


def routing(t: str, text: str, intent: str, conf: float) -> str:
    return f"2026-12-08 {t},123 [INFO] [ROUTING] Input: '{text}' | Intent: {intent} | Confidence: {conf:.2f} | Silent: False"


def setup_world(tmp_path: Path):
    act = _write(tmp_path / "flexie_activity.log", [
        "2026-12-08 10:00:00,000 [INFO] HybridRouter wired",
        routing("10:00:01", "play lofi beats on youtube", "play_youtube", 0.97),
        routing("10:01:00", "open the spotify app", "app_op", 0.95),
        routing("10:01:10", "no I meant play spotify music", "media", 0.5),
        routing("10:02:00", "send an email to john@example.com about lunch", "mail_send", 0.97),
        routing("10:03:00", "call Priya now", "comm", 0.96),
        routing("10:04:00", "my password is hunter22", "memory_system", 0.97),
        routing("10:05:00", "set volume to 40", "media", 0.97),                  # already in the training data
        routing("10:06:00", "play next song", "youtube", 0.97),                  # a holdout phrase
        routing("10:07:00", "zip my project folder", "file_op", 0.97),           # fails below
        routing("10:08:00", "play lofi beats on youtube", "play_youtube", 0.97), # repeat
        routing("10:09:00", "what's the capital of peru", "conversational", 0.4),
    ])
    tel = _write(tmp_path / "flexie_telemetry.log", [
        {"ts": "2026-12-08T10:00:01.500000", "cmd": "play lofi beats on youtube", "latency_ms": 900, "status": "success", "error": None},
        {"ts": "2026-12-08T10:07:00.800000", "cmd": "zip my project folder", "latency_ms": 50, "status": "failed", "error": "boom"},
        {"ts": "2026-12-08T11:00:00", "cmd": "dim the screen a bit", "latency_ms": 20, "status": "success", "error": None},
    ])
    perf = _write(tmp_path / "flexie_perf.jsonl", [
        {"ts": mt._parse_ts("2026-12-08T10:01:00.200"), "cmd": "open the spotify app", "intent": "app_op", "ok": True},
    ])
    troot = tmp_path / "training"
    _write(troot / "data_clean" / "train.jsonl", [{"text": "set volume to 40", "intent": "media", "command": "",
                                                   "exact": False, "translator": False}])
    _write(troot / "data" / "extras.jsonl", [{"intent": "chat", "command": "hello", "paraphrases": ["hi there"]}])
    hold = _write(troot / "data_private" / "real_holdout.jsonl", [{"text": "\"play next song\"", "intent": "youtube"}])
    return act, tel, perf, troot, hold


def run(tmp_path, *extra):
    act, tel, perf, troot, hold = setup_world(tmp_path)
    out = tmp_path / "training" / "data_candidates"
    rc = mt.main(["--activity", str(act), "--telemetry", str(tel), "--perf", str(perf), "--training-root", str(troot),
                  "--holdout", str(hold), "--out-dir", str(out), "--date", "2026-12-08", "--no-route", *extra])
    return rc, out / "mined_2026-12-08.jsonl"


def test_mines_candidates_with_label_hints(tmp_path, capsys):
    rc, path = run(tmp_path)
    assert rc == 0 and path.is_file()
    rows = {r["text"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}
    lofi = rows["play lofi beats on youtube"]
    assert lofi["intent"] == "play_youtube" and not lofi["needs_review"] and lofi["seen"] == 2
    assert lofi["label_hint"]["outcome"] == "ok" and set(lofi) >= {"text", "intent", "command", "exact", "translator"}
    spotify = rows["open the spotify app"]                                   # corrected by "no I meant ..."
    assert spotify["intent"] == "" and spotify["needs_review"]
    assert spotify["label_hint"]["corrected"] and spotify["label_hint"]["corrected_by"] == "play spotify music"
    zipped = rows["zip my project folder"]                                   # failed: router label is only a hint
    assert zipped["intent"] == "" and zipped["label_hint"]["outcome"] == "failed"
    assert zipped["label_hint"]["router_intent"] == "file_op"
    assert rows["what's the capital of peru"]["intent"] == ""               # low confidence / fallback intent
    assert rows["dim the screen a bit"]["needs_review"]                      # telemetry only, not routed (--no-route)
    out = capsys.readouterr().out
    assert "candidates:" in out and "holdout 1" in out


def test_privacy_placeholders_and_secret_rows_dropped(tmp_path):
    _, path = run(tmp_path)
    texts = [json.loads(x)["text"] for x in path.read_text(encoding="utf-8").splitlines()]
    assert "send an email to {email} about lunch" in texts
    assert "call {name} now" in texts
    assert not any("hunter22" in t or "password" in t for t in texts)
    assert not any("@" in t or "Priya" in t for t in texts)


def test_never_emits_known_or_holdout_phrases_and_never_writes_splits(tmp_path):
    _, path = run(tmp_path)
    texts = {json.loads(x)["text"].lower() for x in path.read_text(encoding="utf-8").splitlines()}
    assert "set volume to 40" not in texts and "play next song" not in texts
    assert not any(t.startswith("no i meant") for t in texts)
    assert (tmp_path / "training" / "data_clean" / "train.jsonl").read_text(encoding="utf-8").count("\n") == 1
    rc = mt.main(["--out-dir", str(tmp_path / "training" / "data_clean"), "--training-root", str(tmp_path / "training"),
                  "--activity", str(tmp_path / "nope.log"), "--no-route"])
    assert rc == 2


def test_earlier_candidate_files_are_deduped_and_router_can_label(tmp_path):
    rc, path = run(tmp_path)
    first = path.read_text(encoding="utf-8")
    act, tel, perf, troot, hold = setup_world(tmp_path / "again")
    out = tmp_path / "training" / "data_candidates"
    mt.main(["--activity", str(act), "--telemetry", str(tel), "--perf", str(perf), "--training-root", str(troot),
             "--holdout", str(hold), "--out-dir", str(out), "--date", "2026-12-09", "--no-route"])
    assert (out / "mined_2026-12-09.jsonl").read_text(encoding="utf-8") == ""     # all seen in the 12-08 file
    assert path.read_text(encoding="utf-8") == first
    ev = [mt.Event(1.0, "dim the screen a bit", outcome="ok")]
    rows, _ = mt.mine(ev, set(), set(), route=lambda t: ("media", 0.95))
    assert rows[0]["intent"] == "media" and not rows[0]["needs_review"]


def test_dry_run_writes_nothing(tmp_path):
    rc, path = run(tmp_path, "--dry-run")
    assert rc == 0 and not path.exists()
