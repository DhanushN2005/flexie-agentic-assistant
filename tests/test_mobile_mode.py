"""'Mobile mode' voice/text command: routing, handler behaviour, process supervision, certificate upkeep."""
import re
import types

import pytest

from core.handlers import mobile
from core.router import IntentRouter
from interface import mobile_gateway as mg

R = IntentRouter()
CODE_RE = re.compile(r"[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}")


# ── routing ──
@pytest.mark.parametrize("q", [
    "mobile mode", "mobile control mode", "start mobile mode", "turn on phone mode", "enable mobile control",
    "stop mobile mode", "turn off mobile mode", "pair my phone", "connect my phone", "connect to my mobile",
    "give me a pairing code", "mobile status", "control my pc from my phone", "activate phone control",
    "switch on mobile mode", "flexie mobile mode please", "open mobile mode"])
def test_mobile_phrases_route_to_mobile_mode(q):
    assert R.route(q) == ("mobile_mode", 0.98)


@pytest.mark.parametrize("q", [
    "build a mobile app", "open chrome", "open web ui", "how do i enable dark mode", "call my phone",
    "what's my phone number", "open whatsapp on mobile", "mobile data usage", "set phone volume",
    "close the dashboard", "connect to wifi", "turn off the computer"])
def test_lookalike_commands_are_not_hijacked(q):
    assert R.route(q)[0] != "mobile_mode"


def test_dispatcher_reaches_the_handler(monkeypatch):
    from core.handlers import dispatcher
    seen = []
    monkeypatch.setattr(mobile, "handle_mobile_mode", lambda o, c: seen.append(c) or True)
    orch = types.SimpleNamespace(speak=lambda *a, **k: None, send_to_ui=lambda *a, **k: None,
                                 capability_registry=types.SimpleNamespace(get_capability_for_intent=lambda i: None),
                                 logger=types.SimpleNamespace(info=lambda *a, **k: None, error=lambda *a, **k: None,
                                                              exception=lambda *a, **k: None, warning=lambda *a, **k: None))
    assert dispatcher.dispatch_intent(orch, "mobile_mode", "mobile mode", False) is True
    assert seen == ["mobile mode"]


# ── handler ──
class FakeOrch:
    def __init__(self):
        self.said = []          # (text, silent, record_chat)   -> spoken aloud and logged by Flexie
        self.ui = []            # (tag, value)                   -> screen only

    def speak(self, text, silent=False, record_chat=True):
        self.said.append((text, silent, record_chat))

    def send_to_ui(self, tag, value):
        self.ui.append((tag, value))


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = types.SimpleNamespace(ips=["192.168.1.8"], made=None, gateway_ok=True, started=0, stopped=0,
                                  stop_result=True, alive=False, api_up=True, folder_opened=[])
    store = mg.DeviceStore(str(tmp_path / "store.json"))
    monkeypatch.setattr(mg, "lan_ips", lambda: state.ips)
    monkeypatch.setattr(mg, "DeviceStore", lambda *a, **k: store)
    monkeypatch.setattr(mobile, "prepare_https", lambda ips: state.made)
    monkeypatch.setattr(mobile, "ensure_gateway", lambda *a, **k: (setattr(state, "started", state.started + 1) or state.gateway_ok))
    monkeypatch.setattr(mobile, "stop_gateway", lambda: (setattr(state, "stopped", state.stopped + 1) or state.stop_result))
    monkeypatch.setattr(mobile, "gateway_alive", lambda: state.alive)
    monkeypatch.setattr(mobile, "_alive", lambda *a, **k: state.api_up)
    monkeypatch.setattr(mobile, "_open_folder", lambda p: state.folder_opened.append(p))
    return types.SimpleNamespace(state=state, store=store, orch=FakeOrch())


def test_mobile_mode_on_shows_code_on_screen_only(world):
    assert mobile.handle_mobile_mode(world.orch, "mobile mode") is True
    assert world.state.started == 1
    (tag, text), = world.orch.ui
    assert tag == "SAY"                                        # screen only: not spoken, not logged, not in chat memory
    spoken, = world.orch.said
    assert "https://192.168.1.8:8770" in text
    code = CODE_RE.search(text).group(0)
    assert world.store.redeem(code, "phone") is not None       # the code shown really pairs a phone
    assert not CODE_RE.search(spoken[0]) and spoken[1] is False and "screen" in spoken[0]
    assert "First time" not in text                            # CA already exists: no setup lecture


def test_first_time_run_explains_certificate_and_opens_folder(world, tmp_path):
    world.state.made = {"ca_created": True, "ca_crt": str(tmp_path / "certs" / "ca.crt")}
    mobile.handle_mobile_mode(world.orch, "start mobile mode")
    text = world.orch.ui[0][1]
    assert "First time only" in text and "ca.crt" in text and "Install a certificate" in text
    assert world.state.folder_opened == [str(tmp_path / "certs")]


def test_reissued_server_cert_does_not_repeat_first_time_steps(world, tmp_path):
    world.state.made = {"ca_created": False, "ca_crt": str(tmp_path / "ca.crt")}
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    assert "First time" not in world.orch.ui[0][1] and world.state.folder_opened == []


def test_pair_my_phone_makes_a_fresh_code_each_time(world):
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    mobile.handle_mobile_mode(world.orch, "pair my phone")
    codes = [CODE_RE.search(t).group(0) for _tag, t in world.orch.ui]
    assert len(codes) == 2 and codes[0] != codes[1]
    assert world.store.redeem(codes[0], "x") is None            # the older code was replaced
    assert world.store.redeem(codes[1], "x") is not None


def test_no_wifi_address_means_nothing_is_started(world):
    world.state.ips = []
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    assert world.state.started == 0 and "Wi-Fi" in world.orch.said[0][0]


def test_gateway_that_will_not_start_is_reported(world):
    world.state.gateway_ok = False
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    assert "couldn't start" in world.orch.said[0][0] and len(world.orch.said) == 1
    assert world.store.list_devices() == [] and world.store._load()["pairing"] is None   # no code issued


def test_warns_when_flexie_api_is_not_running(world):
    world.state.api_up = False
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    assert "REST API isn't running" in world.orch.ui[0][1]


@pytest.mark.parametrize("cmd", ["stop mobile mode", "turn off mobile mode", "disable phone control"])
def test_turning_off(world, cmd):
    mobile.handle_mobile_mode(world.orch, cmd)
    assert world.state.stopped == 1 and world.state.started == 0
    assert "off" in world.orch.said[0][0].lower()


def test_turning_off_when_not_running(world):
    world.state.stop_result = False
    mobile.handle_mobile_mode(world.orch, "stop mobile mode")
    assert "isn't running" in world.orch.said[0][0]


def test_status_off_and_on(world):
    mobile.handle_mobile_mode(world.orch, "mobile status")
    assert "off" in world.orch.said[-1][0] and world.state.started == 0       # status never starts anything
    world.state.alive = True
    code = world.store.new_pairing_code("view")
    world.store.redeem(code, "Pixel")
    mobile.handle_mobile_mode(world.orch, "mobile status")
    assert "Pixel (view)" in world.orch.said[-1][0] and world.state.started == 0


def test_packaged_build_is_refused_politely(world, monkeypatch):
    monkeypatch.setattr(mobile.sys, "frozen", True, raising=False)
    mobile.handle_mobile_mode(world.orch, "mobile mode")
    assert "isn't available in the packaged app" in world.orch.said[0][0] and world.state.started == 0


def test_handler_never_raises(world, monkeypatch):
    monkeypatch.setattr(mg, "lan_ips", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert mobile.handle_mobile_mode(world.orch, "mobile mode") is True
    assert "failed" in world.orch.said[0][0]


# ── process supervision ──
class FakeProc:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


@pytest.fixture
def proc_env(monkeypatch):
    mobile._proc = None
    popen_calls = []
    monkeypatch.setattr(mobile.subprocess, "Popen", lambda cmd, **kw: popen_calls.append((cmd, kw)) or FakeProc())
    monkeypatch.setattr(mobile.atexit, "register", lambda *a, **k: None)
    # A private clock for the mobile module only: patching the shared `time` module (as before) also froze the
    # background threads left by earlier tests, which then spun on a no-op sleep and used up the fake clock.
    monkeypatch.setattr(mobile, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=__import__("time").monotonic,
                                                              time=__import__("time").time))
    yield popen_calls
    mobile._proc = None


def test_ensure_gateway_starts_it_once_with_lan_and_token(proc_env, monkeypatch):
    up = {"v": False}
    monkeypatch.setattr(mobile, "gateway_alive", lambda: up["v"])
    monkeypatch.setattr(mobile.time, "monotonic", iter(range(0, 1000)).__next__)

    def came_up(*a, **k):
        up["v"] = True
    monkeypatch.setattr(mobile.time, "sleep", came_up)          # mobile.time is the private clock from proc_env
    assert mobile.ensure_gateway(wait=5) is True
    (cmd, kw), = proc_env
    assert cmd[1:] == ["-m", "interface.mobile_gateway", "serve", "--lan", "--port", "8770"]
    assert kw["env"]["FLEXIE_UDP_TOKEN"] and kw["stdin"] is mobile.subprocess.DEVNULL
    assert mobile.ensure_gateway(wait=5) is True and len(proc_env) == 1        # already up: nothing new is launched


def test_ensure_gateway_reports_a_child_that_dies(proc_env, monkeypatch):
    monkeypatch.setattr(mobile, "gateway_alive", lambda: False)
    monkeypatch.setattr(mobile.time, "monotonic", iter(range(0, 1000)).__next__)
    monkeypatch.setattr(mobile.subprocess, "Popen", lambda cmd, **kw: (lambda p: (p.terminate(), p)[1])(FakeProc()))
    assert mobile.ensure_gateway(wait=5) is False


def test_stop_gateway_terminates_the_child_and_forgets_it(proc_env, monkeypatch):
    from utils import udp_auth
    monkeypatch.setattr(udp_auth, "unregister_ui_port", lambda p: None)
    proc = FakeProc()
    mobile._proc = proc
    assert mobile.stop_gateway() is True and proc.terminated and mobile._proc is None


# ── certificate upkeep when the PC's IP changes ──
def test_cert_covers_and_reissue_keeps_the_ca(tmp_path, monkeypatch):
    d = str(tmp_path / "certs")
    monkeypatch.setattr(mg, "CERT_DIR", d)
    monkeypatch.setattr(mg, "generate_certs", lambda ips=None, new_ca=False, _g=mg.generate_certs: _g(d, ips, new_ca))
    monkeypatch.setattr(mg, "cert_covers", lambda ips, _c=mg.cert_covers: _c(ips, d))
    assert mg.cert_covers(["192.168.1.8"]) is False                        # nothing yet
    first = mobile.prepare_https(["192.168.1.8"])
    assert first["ca_created"] is True
    assert mobile.prepare_https(["192.168.1.8"]) is None                    # still valid: untouched
    second = mobile.prepare_https(["192.168.1.99"])                         # DHCP gave a new address
    assert second["ca_created"] is False and second["ca_fingerprint"] == first["ca_fingerprint"]
    assert "192.168.1.99" in second["ips"]


# ── pairing codes never reach a phone through the stream ──
def test_stream_redacts_pairing_codes_but_not_normal_text():
    hub = mg.StateHub()
    hub.publish("SAY", "Pairing code: ABCD-EF23 (works once)")
    hub.publish("STREAM", "code ABCD-EF23")
    hub.publish("SAY", "Meeting at 10:30, room A-12 and ref ABC-123")
    values = [e["value"] for e in hub.history]
    assert values[0] == "Pairing code: ****-**** (works once)"
    assert values[1] == "code ****-****"
    assert values[2] == "Meeting at 10:30, room A-12 and ref ABC-123"


# ── interpreter choice: a newer Python (OpenSSL 3.5+) enables post-quantum key exchange ──
def test_gateway_python_prefers_env_then_project_venv_then_own(tmp_path, monkeypatch):
    fake = tmp_path / "py.exe"
    fake.write_text("x")
    monkeypatch.delenv("FLEXIE_MOBILE_PYTHON", raising=False)
    monkeypatch.setattr(mobile, "_ROOT", str(tmp_path))
    assert mobile.gateway_python() == mobile.sys.executable                      # nothing configured
    sub = ("Scripts", "python.exe") if mobile.os.name == "nt" else ("bin", "python")
    venv = tmp_path / ".venv-gateway" / sub[0] / sub[1]
    venv.parent.mkdir(parents=True)
    venv.write_text("x")
    assert mobile.gateway_python() == str(venv)                                  # project venv
    monkeypatch.setenv("FLEXIE_MOBILE_PYTHON", str(fake))
    assert mobile.gateway_python() == str(fake)                                  # explicit override wins
    monkeypatch.setenv("FLEXIE_MOBILE_PYTHON", str(tmp_path / "missing.exe"))
    assert mobile.gateway_python() == str(venv)                                  # a bad override is ignored, not trusted


def test_gateway_command_uses_that_interpreter(monkeypatch, tmp_path):
    fake = tmp_path / "py.exe"
    fake.write_text("x")
    monkeypatch.setenv("FLEXIE_MOBILE_PYTHON", str(fake))
    assert mobile._gateway_command()[0] == str(fake)
