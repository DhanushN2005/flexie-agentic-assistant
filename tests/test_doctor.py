import time

import pytest

from core import doctor
from core.doctor import FAIL, OK, WARN, Check


def test_python_check_ok():
    assert doctor.check_python().status == OK


def test_packages_required_missing_fails_optional_warns():
    assert doctor.check_packages(find=lambda m: True).status == OK
    c = doctor.check_packages(find=lambda m: m != "edge_tts")
    assert c.status == WARN and "edge-tts" in c.detail
    c = doctor.check_packages(find=lambda m: m != "PyQt6")
    assert c.status == FAIL and "PyQt6" in c.detail and c.fix


def test_api_keys_never_leak_values():
    secret = "gsk_SUPERSECRETVALUE123"
    c = doctor.check_api_keys(env={"GROQ_API_KEY": secret, "GEMINI_API_KEY": ""})
    assert c.status == OK and "Groq" in c.detail
    assert secret not in c.detail and secret not in c.fix and "SUPERSECRET" not in repr(c)
    assert doctor.check_api_keys(env={}).status == WARN


def test_ports_classification():
    free = doctor.check_ports(owners={}, bind_free=lambda p, n: True)
    assert free.status == OK and "free" in free.detail
    ours = doctor.check_ports(owners={("tcp", 8766): 111}, bind_free=lambda p, n: True, is_flexie=lambda pid: True)
    assert ours.status == OK and "8766" in ours.detail
    other = doctor.check_ports(owners={("tcp", 8770): 222}, bind_free=lambda p, n: True, is_flexie=lambda pid: False)
    assert other.status == FAIL and "8770" in other.detail
    unknown = doctor.check_ports(owners={}, bind_free=lambda p, n: n != 9887)
    assert unknown.status == WARN and "9887" in unknown.detail


def test_data_dir_and_disk(tmp_path):
    assert doctor.check_data_dir(str(tmp_path)).status == OK
    assert doctor.check_disk(str(tmp_path)).status in (OK, WARN, FAIL)


def test_laya_off_without_checkpoint_is_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_LAYA", "off")
    assert doctor.check_laya(str(tmp_path)).status == OK
    monkeypatch.setenv("FLEXIE_LAYA", "on")
    assert doctor.check_laya(str(tmp_path)).status == FAIL


def test_run_checks_is_fail_soft_and_bounded():
    def boom():
        raise RuntimeError("kaput")

    def slow():
        time.sleep(2)
        return Check("slow", OK)

    t0 = time.monotonic()
    out = doctor.run_checks([("good", lambda: Check("good", OK, "fine")), ("boom", boom), ("slow", slow)], timeout=0.5)
    assert time.monotonic() - t0 < 1.5
    by = {c.name: c for c in out}
    assert by["good"].status == OK
    assert by["boom"].status == WARN and "kaput" in by["boom"].detail
    assert by["slow"].status == WARN and "timed out" in by["slow"].detail


def test_summary_text_and_exit_code():
    good = [Check("a", OK), Check("b", OK)]
    assert doctor.summary_text(good).startswith("All 2 checks passed")
    assert doctor.exit_code(good) == 0
    mixed = [Check("a", OK), Check("Mic", FAIL, "no input device"), Check("Ollama", WARN, "down")]
    s = doctor.summary_text(mixed)
    assert s.startswith("1 problem:") and "Mic" in s and "warning" in s
    assert doctor.exit_code(mixed) == 1
    assert "1 warning" in doctor.summary_text([Check("a", OK), Check("x", WARN)])


def test_format_report_lists_every_check():
    rep = doctor.format_report([Check("Alpha", OK, "fine"), Check("Beta", FAIL, "bad", "do X")])
    assert "Alpha" in rep and "Beta" in rep and "fix: do X" in rep


class _Orch:
    def __init__(self):
        self.spoken, self.ui = [], []

    def speak(self, t, **k):
        self.spoken.append(t)

    def send_to_ui(self, *a):
        self.ui.append(a)


def test_handler_speaks_summary(monkeypatch):
    monkeypatch.setattr(doctor, "run_checks", lambda: [Check("a", OK), Check("b", OK)])
    from core.handlers.doctor import handle_doctor
    o = _Orch()
    assert handle_doctor(o, "run diagnostics") is True
    assert o.spoken and o.spoken[-1].startswith("All 2 checks passed")


@pytest.mark.parametrize("phrase", ["run diagnostics", "health check", "check yourself", "flexie doctor",
                                    "are you working properly", "run a self test"])
def test_doctor_phrases_route(phrase):
    from core.router import IntentRouter
    assert IntentRouter().route(phrase)[0] == "doctor"
