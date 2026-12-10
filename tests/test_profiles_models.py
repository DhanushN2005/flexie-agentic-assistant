"""Hardware detection, model catalog / recommendation, runtime profiles and their voice commands - all with fakes.

No real nvidia-smi, psutil, Ollama or data files: every probe is injected or monkeypatched.
"""
import json
import subprocess
import sys
import types

import pytest

from core import doctor
from core import feature_registry as fr
from core import model_catalog as mc
from core import profiles
from core.inference import hardware

RTX3050 = {"platform": "Windows", "cpu_count": 12, "cpu_physical": 6, "ram_gb": 15.3, "ram_available_gb": 6.0,
           "disk_free_gb": 100.0, "gpu": {"name": "NVIDIA GeForce RTX 3050 Laptop GPU", "vram_gb": 4.0,
                                          "vram_free_gb": 3.9, "source": "nvidia-smi"}}
CPU_ONLY_8GB = {"platform": "Windows", "cpu_count": 8, "ram_gb": 8.0, "gpu": {}}
INSTALLED = [{"name": "gemma4:e4b", "size_gb": 6.58, "params_b": 7.5, "quant": "Q4_K_M"},
             {"name": "qwen3:4b-instruct-2507-q4_K_M", "size_gb": 2.5, "params_b": 4.0, "quant": "Q4_K_M"}]
QWEN = "qwen3:4b-instruct-2507-q4_K_M"

ENV_KEYS = ("FLEXIE_STT", "FLEXIE_TTS", "FLEXIE_TTS_MODE", "FLEXIE_LOCAL_FIRST", "FLEXIE_AGENT_LOCAL_FIRST",
            "TELEGRAM_BOT_TOKEN", "OLLAMA_MODEL", "ACTIVE_PROVIDER", "FLEXIE_ENGINE", "FLEXIE_OFFLINE",
            "FLEXIE_CHEAP_FIRST_ENABLED", "FLEXIE_CONVERSATION_HISTORY_TURNS", "FLEXIE_LLM_REQUEST_TIMEOUT",
            "FLEXIE_PREWARM_BROWSER")


# ------------------------------------------------------------------------------------------------------ hardware
class FakeRun:
    def __init__(self, stdout="", exc=None):
        self.stdout, self.exc, self.calls = stdout, exc, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.exc:
            raise self.exc
        return types.SimpleNamespace(stdout=self.stdout, returncode=0)


def test_nvidia_smi_parsed_with_3s_timeout():
    run = FakeRun("NVIDIA GeForce RTX 3050 Laptop GPU, 4096, 3962\n")
    gpu = hardware._nvidia_gpu(run)
    assert gpu == {"name": "NVIDIA GeForce RTX 3050 Laptop GPU", "vram_gb": 4.0, "vram_free_gb": 3.9,
                   "source": "nvidia-smi"}
    cmd, kw = run.calls[0]
    assert cmd[0] == "nvidia-smi" and cmd[1].startswith("--query-gpu=") and kw["timeout"] == 3.0


def test_nvidia_smi_missing_falls_back_to_pynvml():
    class Nvml:
        def nvmlInit(self): pass
        def nvmlShutdown(self): pass
        def nvmlDeviceGetHandleByIndex(self, i): return "h"
        def nvmlDeviceGetName(self, h): return b"RTX Fake"
        def nvmlDeviceGetMemoryInfo(self, h): return types.SimpleNamespace(total=8 * 1024 ** 3, free=6 * 1024 ** 3)

    class Ps:
        def virtual_memory(self): return types.SimpleNamespace(total=16 * 1024 ** 3, available=9 * 1024 ** 3)
        def cpu_count(self, logical=True): return 6

    hw = hardware.probe(run=FakeRun(exc=FileNotFoundError()), ps=Ps(), nvml=Nvml(), disk_path=".")
    assert hw["gpu"] == {"name": "RTX Fake", "vram_gb": 8.0, "vram_free_gb": 6.0, "source": "pynvml"}
    assert hw["ram_gb"] == 16.0 and hw["ram_available_gb"] == 9.0 and hw["cpu_physical"] == 6
    assert hw["disk_free_gb"] > 0


def test_no_gpu_at_all_and_timeout_never_raise():
    hw = hardware.probe(run=FakeRun(exc=subprocess.TimeoutExpired("nvidia-smi", 3)), ps=None,
                        nvml=types.SimpleNamespace(), disk_path=".")
    assert hw["gpu"] == {} and hw["cpu_count"] >= 1


def test_hardware_is_cached_for_the_session(monkeypatch):
    calls = []
    monkeypatch.setattr(hardware, "probe", lambda: calls.append(1) or dict(RTX3050))
    hardware.set_hardware_for_tests(None)
    try:
        assert hardware.get_hardware()["ram_gb"] == 15.3
        hardware.get_hardware()
        assert len(calls) == 1
        hardware.get_hardware(refresh=True)
        assert len(calls) == 2
    finally:
        hardware.set_hardware_for_tests(None)
    assert "RTX 3050 Laptop GPU with 4 GB VRAM" in hardware.describe(RTX3050)


# ------------------------------------------------------------------------------------------------------- catalog
def test_catalog_has_this_machines_models_and_task_strengths():
    assert QWEN in mc.BY_NAME and "gemma4:e4b" in mc.BY_NAME
    assert mc.BY_NAME["gemma4:e4b"].can("vision") and not mc.BY_NAME[QWEN].can("vision")
    for m in mc.CATALOG:
        assert 0.5 <= m.params_b <= 9 and m.vram_gb >= m.size_gb and m.ram_gb > 0 and m.scores


def test_installed_models_parses_tags_and_handles_ollama_down():
    payload = {"models": [{"name": "gemma4:e4b", "size": 6583656505,
                           "details": {"parameter_size": "7.5B", "quantization_level": "Q4_K_M"}},
                          {"name": "tiny:latest", "size": 600000000, "details": {"parameter_size": "500M"}}]}
    seen = []
    got = mc.installed_models(fetch=lambda url, t: seen.append((url, t)) or payload)
    assert got[0] == {"name": "gemma4:e4b", "size_gb": 6.58, "params_b": 7.5, "quant": "Q4_K_M"}
    assert got[1]["params_b"] == 0.5 and seen[0][0].endswith("/api/tags") and seen[0][1] == 2.0

    def down(url, t):
        raise OSError("refused")
    assert mc.installed_models(fetch=down) is None


def test_ollama_base_url_strips_api_path(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11434/api/generate")
    assert mc.ollama_base_url() == "http://localhost:11434"


def test_recommend_on_rtx3050_prefers_installed_qwen_on_gpu():
    rec = mc.recommend(RTX3050, "tools", INSTALLED)
    assert rec.model == QWEN and rec.installed and rec.where == "gpu" and rec.need_gb <= rec.budget_gb
    assert rec.pull_command == ""
    assert mc.recommended_ollama_model("chat", RTX3050, INSTALLED) == QWEN


def test_recommend_vision_uses_installed_gemma_from_ram_instead_of_a_download():
    rec = mc.recommend(RTX3050, "vision", INSTALLED)
    assert rec.model == "gemma4:e4b" and rec.where == "cpu"


def test_recommend_with_nothing_installed_suggests_a_pull():
    rec = mc.recommend(RTX3050, "tools", [])
    assert not rec.installed and rec.pull_command.startswith("ollama pull ") and rec.need_gb <= 3.6
    assert mc.recommended_ollama_model("tools", RTX3050, []) == ""          # installed_only
    assert "Pull it with" in mc.describe_recommendation(rec)


def test_recommend_cpu_only_and_light_budget():
    rec = mc.recommend(CPU_ONLY_8GB, "chat", [])
    assert rec.where == "cpu" and mc.BY_NAME[rec.model].ram_gb <= (8 - 4) * 0.8
    light = mc.recommend(RTX3050, "tools", [], light=True)
    assert mc.BY_NAME[light.model].vram_gb <= 4.0 * 0.9 * mc.LIGHT_FACTOR
    # battery: nothing small is pulled, so the normal installed pick is used
    assert mc.recommended_ollama_model("tools", RTX3050, INSTALLED, light=True) == QWEN
    assert mc.recommend({"ram_gb": 2, "gpu": {}}, "chat", []) is None


def test_unknown_installed_model_gets_an_estimate():
    inst = INSTALLED + [{"name": "mystery-coder:3b", "size_gb": 1.9, "params_b": 3.0, "quant": "Q4_K_M"}]
    spec = mc.spec_for("mystery-coder:3b", inst)
    assert spec is not None and spec.can("coding") and spec.vram_gb > spec.size_gb


def test_fit_report_statuses():
    assert mc.fit_report("tinyllama:latest", RTX3050, INSTALLED)["status"] == "missing"
    assert mc.fit_report("tinyllama:latest", RTX3050, INSTALLED)["better"] == QWEN
    assert mc.fit_report(QWEN, RTX3050, INSTALLED)["status"] == "good"
    gem = mc.fit_report("gemma4:e4b", RTX3050, INSTALLED)
    assert gem["status"] == "weak" and gem["better"] == QWEN
    assert mc.fit_report("gemma4:e4b", {"ram_gb": 8, "gpu": {}}, INSTALLED)["status"] == "too_big"
    assert mc.fit_report(QWEN, RTX3050, None)["status"] == "no_ollama"


# ------------------------------------------------------------------------------------------------------ profiles
class Cfg:
    LOCAL_FIRST = True
    ACTIVE_PROVIDER = "auto"
    ENGINE = "auto"
    OLLAMA_MODEL = "tinyllama:latest"
    CHEAP_FIRST_ENABLED = True
    CONVERSATION_HISTORY_TURNS = 8
    LLM_REQUEST_TIMEOUT = 7.0
    MODE_MAX_TOKENS = {"professional": None, "developer": 1024, "minimal": 64}


class Brain:
    def __init__(self, cfg):
        self.cfg, self.reloads = cfg, 0

    def reload_providers(self):              # like Config.reload(): .env wins again
        self.reloads += 1
        self.cfg.OLLAMA_MODEL = "tinyllama:latest"
        self.cfg.ACTIVE_PROVIDER = "auto"


class Orch:
    def __init__(self, cfg=None):
        self.spoken = []
        self.brain = Brain(cfg or Cfg)
        self.voice = types.SimpleNamespace(speech_mode="neural")

    def speak(self, text, **kw):
        self.spoken.append(text)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(profiles, "state_path", lambda: str(tmp_path / "flexie_profile.json"))
    monkeypatch.setattr(profiles, "_kokoro_ok", lambda: False)
    monkeypatch.setattr(profiles, "_pick_local_model", lambda light: "qwen-light" if light else QWEN)
    c = type("Cfg", (Cfg,), {"MODE_MAX_TOKENS": dict(Cfg.MODE_MAX_TOKENS)})
    monkeypatch.setattr(profiles, "_config", lambda: c)
    profiles._reset_for_tests(c)
    yield c
    profiles._reset_for_tests(c)


def test_resolve_names_and_aliases():
    assert profiles.resolve("Privacy") == "privacy" and profiles.resolve("power saver") == "battery"
    assert profiles.resolve("fast profile") == "fast" and profiles.resolve("developer") is None
    assert set(profiles.PROFILES) == {"balanced", "privacy", "fast", "offline", "battery"}


def test_privacy_applies_env_config_voice_and_persists(cfg, tmp_path):
    import os
    orch = Orch(cfg)
    res = profiles.apply("privacy", orch=orch, config=cfg)
    assert os.environ["FLEXIE_STT"] == "local" and os.environ["FLEXIE_AGENT_LOCAL_FIRST"] == "1"
    assert os.environ["FLEXIE_TTS_MODE"] == "sapi" and orch.voice.speech_mode == "sapi"   # no Kokoro
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "" and os.environ["OLLAMA_MODEL"] == QWEN
    assert cfg.LOCAL_FIRST is True and cfg.OLLAMA_MODEL == QWEN       # re-asserted after reload_providers
    assert orch.brain.reloads == 1 and cfg.ACTIVE_PROVIDER == "auto"
    saved = json.loads((tmp_path / "flexie_profile.json").read_text())
    assert saved["profile"] == "privacy" and saved["ollama_model"] == QWEN
    text = profiles.describe_result(res)
    assert "privacy profile" in text and "speech recognition runs locally" in text
    assert profiles.current() == "privacy"


def test_privacy_with_kokoro_uses_local_tts(cfg):
    ovs = profiles.build("privacy", kokoro=True, local_model="", config=cfg)
    keys = {o.key: o.value for o in ovs}
    assert keys["FLEXIE_TTS"] == "local" and "FLEXIE_TTS_MODE" not in keys and "OLLAMA_MODEL" not in keys


def test_switching_back_to_balanced_restores_everything(cfg):
    import os
    orch = Orch(cfg)
    profiles.apply("offline", orch=orch, config=cfg)
    assert cfg.ACTIVE_PROVIDER == "ollama" and cfg.ENGINE == "ollama" and os.environ["FLEXIE_OFFLINE"] == "1"
    res = profiles.apply("balanced", orch=orch, config=cfg)
    assert cfg.ACTIVE_PROVIDER == "auto" and cfg.ENGINE == "auto" and cfg.OLLAMA_MODEL == "tinyllama:latest"
    assert "FLEXIE_OFFLINE" not in os.environ and "FLEXIE_STT" not in os.environ
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "123:abc" and orch.voice.speech_mode == "neural"
    assert any("Telegram" in x for x in res.restart)
    assert "back to balanced" in profiles.describe_result(res)


def test_profiles_do_not_pile_up(cfg):
    import os
    profiles.apply("privacy", config=cfg)
    profiles.apply("fast", config=cfg)
    assert "FLEXIE_STT" not in os.environ and os.environ["TELEGRAM_BOT_TOKEN"] == "123:abc"
    assert cfg.LOCAL_FIRST is False and cfg.CONVERSATION_HISTORY_TURNS == 4 and cfg.LLM_REQUEST_TIMEOUT == 5.0
    assert cfg.MODE_MAX_TOKENS == {"professional": 400, "developer": 400, "minimal": 64}
    profiles.apply("balanced", config=cfg)
    assert cfg.LOCAL_FIRST is True and cfg.MODE_MAX_TOKENS["professional"] is None


def test_battery_doubles_background_intervals_and_restores(cfg):
    import os
    from core.features import monitors, proactive
    tick, mail, loop = proactive.TICK_SECONDS, proactive.MAIL_EVERY_SECONDS, monitors.LOOP_TICK_S
    res = profiles.apply("battery", config=cfg)
    try:
        assert proactive.TICK_SECONDS == tick * 2 and proactive.MAIL_EVERY_SECONDS == mail * 2
        assert monitors.LOOP_TICK_S == loop * 2 and cfg.OLLAMA_MODEL == "qwen-light"
        assert os.environ["FLEXIE_PREWARM_BROWSER"] == "0" and res.restart
    finally:
        profiles.apply("balanced", config=cfg)
    assert proactive.TICK_SECONDS == tick and monitors.LOOP_TICK_S == loop


def test_privacy_stops_a_running_telegram_bot(cfg, monkeypatch):
    stopped = []
    fake = types.ModuleType("core.features.telegram_bot")
    fake._BOT = types.SimpleNamespace(stop=lambda: stopped.append(1))
    monkeypatch.setitem(sys.modules, "core.features.telegram_bot", fake)
    res = profiles.apply("privacy", config=cfg)
    assert stopped == [1] and fake._BOT is None and "Telegram channel stopped" in res.changed


def test_restore_reuses_saved_model_without_probing(cfg, monkeypatch, tmp_path):
    (tmp_path / "flexie_profile.json").write_text(json.dumps({"profile": "privacy", "ollama_model": "saved:1b"}))

    def boom(light):
        raise AssertionError("restore must not probe Ollama")
    monkeypatch.setattr(profiles, "_pick_local_model", boom)
    assert profiles.restore(config=cfg) == "privacy" and cfg.OLLAMA_MODEL == "saved:1b"
    assert profiles.saved_profile() == "privacy"
    (tmp_path / "flexie_profile.json").write_text("{broken")
    profiles._reset_for_tests(cfg)
    assert profiles.restore(config=cfg) == "balanced"


def test_unknown_profile_raises(cfg):
    with pytest.raises(ValueError):
        profiles.apply("turbo", config=cfg)


def test_describe_current_profile(cfg):
    assert "balanced profile" in profiles.describe()
    profiles.apply("privacy", config=cfg)
    text = profiles.describe()
    assert "privacy profile" in text and "Telegram channel off" in text


# ---------------------------------------------------------------------------------------------- voice commands
@pytest.fixture
def feats():
    fr.load_all()
    from core.features import profiles as feat
    if fr.get("profile_switch") is None:
        import importlib
        importlib.reload(feat)
    return feat


@pytest.mark.parametrize("text,intent", [
    ("switch to privacy profile", "profile_switch"),
    ("use fast profile", "profile_switch"),
    ("please switch to the offline profile", "profile_switch"),
    ("go back to balanced profile", "profile_switch"),
    ("change my profile to battery", "profile_switch"),
    ("what profile am i using", "profile_status"),
    ("which profile is active", "profile_status"),
    ("list profiles", "profile_status"),
    ("which local model should i use", "local_model_advice"),
    ("recommend a local model", "local_model_advice"),
    ("what's my gpu", "local_model_advice"),
])
def test_feature_patterns(feats, text, intent):
    assert fr.match(text)[0] == intent


@pytest.mark.parametrize("text", ["switch to developer mode", "switch to hacker mode", "use minimal mode",
                                  "open my profile picture", "update my linkedin profile"])
def test_modes_and_other_phrases_are_not_profiles(feats, text):
    hit = fr.match(text)
    assert hit is None or not hit[0].startswith(("profile_", "local_model"))


def test_switch_handler_speaks_changes(feats, cfg):
    orch = Orch(cfg)
    assert fr.dispatch(orch, "profile_switch", "switch to privacy profile") is True
    assert "Switched to the privacy profile" in orch.spoken[-1] and profiles.current() == "privacy"
    fr.dispatch(orch, "profile_status", "what profile am i using")
    assert "privacy profile" in orch.spoken[-1]


def test_advice_text_with_fakes(feats):
    text = feats.advice_text(hw=RTX3050, installed=INSTALLED)
    assert QWEN in text and "RTX 3050" in text


# ------------------------------------------------------------------------------------------------------- doctor
def test_doctor_hardware_and_model_fit(monkeypatch):
    assert doctor.check_hardware(RTX3050).status == doctor.OK
    assert doctor.check_hardware({"ram_gb": 6, "cpu_count": 4, "gpu": {}}).status == doctor.WARN
    c = doctor.check_local_model_fit(RTX3050, INSTALLED, model="tinyllama:latest")
    assert c.status == doctor.WARN and QWEN in c.fix
    assert doctor.check_local_model_fit(RTX3050, INSTALLED, model=QWEN).status == doctor.OK
    assert doctor.check_local_model_fit(RTX3050, None, model=QWEN).status == doctor.WARN
    names = [n for n, _ in doctor.CHECKS]
    assert "Hardware" in names and "Local model fit" in names
