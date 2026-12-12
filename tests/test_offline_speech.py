"""Offline speech: faster-whisper STT tier, Kokoro TTS tier, doctor checks.

Fakes only: no model download, no microphone, no audio playback, no network.
"""
import os
import queue
import struct
import sys
import threading
import time
import types
import wave

import numpy as np
import pytest
from test_voice_vad import FakeRecognizer, frame, make_voice, silence_frame

import interface.offline_speech as osp
import interface.voice as voice_module
from core import doctor
from core.doctor import OK, WARN
from interface.voice import SpeakResult, VoiceInterface


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    for k in ("FLEXIE_STT", "FLEXIE_TTS", "FLEXIE_TTS_MODE", "FLEXIE_WHISPER_MODEL", "FLEXIE_WHISPER_DEVICE",
              "FLEXIE_KOKORO_MODEL", "FLEXIE_KOKORO_VOICES", "FLEXIE_KOKORO_VOICE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(osp._W, "model", None)
    monkeypatch.setattr(osp._W, "device", "")
    monkeypatch.setattr(osp._W, "load_error", "")
    monkeypatch.setattr(osp._W, "load_failed_at", 0.0)
    monkeypatch.setattr(osp._K, "engine", None)
    monkeypatch.setattr(osp._K, "load_failed_at", 0.0)
    yield


# ------------------------------------------------------------------------------------------------ fakes
class FakeSeg:
    def __init__(self, text):
        self.text = text


class FakeWhisper:
    def __init__(self, device, text=" Open Chrome.", fail=False, fail_after_warmup=False):
        self.device, self.text, self.fail, self.calls = device, text, fail, []
        self.fail_after_warmup = fail_after_warmup

    def transcribe(self, audio, **kw):
        self.calls.append((audio, kw))
        if self.fail or (self.fail_after_warmup and kw.get("vad_filter")):
            raise RuntimeError("Library cublas64_12.dll is not found")
        return iter([FakeSeg(self.text)]), types.SimpleNamespace(language="en")


def _fake_builder(monkeypatch, *, cuda_load_fails=False, cuda_run_fails=False, cuda_late_fail=False):
    built = []

    def build(device):
        if device == "cuda" and cuda_load_fails:
            raise RuntimeError("CUDA driver version is insufficient")
        m = FakeWhisper(device, fail=(device == "cuda" and cuda_run_fails),
                        fail_after_warmup=(device == "cuda" and cuda_late_fail))
        built.append(m)
        return m

    monkeypatch.setattr(osp, "_build_model", build)
    monkeypatch.setattr(osp, "faster_whisper_available", lambda: True)
    return built


def _pcm(seconds=0.5, rate=16000, amp=3000):
    n = int(rate * seconds)
    return struct.pack(f"<{n}h", *([amp, -amp] * (n // 2)))


# ------------------------------------------------------------------------------------------------ STT
def test_pcm_to_float32_scale_and_resample():
    a = osp.pcm16_to_float32(_pcm(1.0, 16000, 16384), 16000)
    assert a.dtype == np.float32 and a.size == 16000
    assert abs(float(np.max(a)) - 0.5) < 1e-3
    b = osp.pcm16_to_float32(_pcm(1.0, 44100), 44100)
    assert b.dtype == np.float32 and abs(b.size - 16000) <= 1
    assert osp.pcm16_to_float32(b"\x01", 16000).size == 0   # odd trailing byte is ignored


def test_transcribe_pcm_passes_array_and_fast_options(monkeypatch):
    built = _fake_builder(monkeypatch)
    monkeypatch.setattr(osp, "detect_device", lambda: "cpu")
    assert osp.transcribe_pcm(_pcm(), 16000) == "open chrome"
    audio, kw = built[0].calls[0]
    assert isinstance(audio, np.ndarray) and audio.dtype == np.float32
    assert kw == {"language": "en", "beam_size": 1, "vad_filter": True, "temperature": 0.0,
                  "condition_on_previous_text": False, "without_timestamps": True}   # one pass, no retry ladder
    # singleton: a second call reuses the same model
    osp.transcribe_pcm(_pcm(), 16000)
    assert len(built) == 1


def test_transcribe_pcm_caps_long_clips_and_never_queues(monkeypatch):
    built = _fake_builder(monkeypatch)
    monkeypatch.setattr(osp, "detect_device", lambda: "cpu")
    long_clip = b"\x00\x01" * (16000 * 40)                       # 40 s of audio
    osp.transcribe_pcm(long_clip, 16000)
    audio, _kw = built[0].calls[-1]
    assert audio.size == int(osp.WHISPER_MAX_SECONDS * 16000)     # only the last 15 s
    osp._W.run_lock.acquire()                                     # an older clip is still being transcribed
    try:
        t0 = time.perf_counter()
        assert osp.transcribe_pcm(_pcm(), 16000) == ""             # skipped, not queued behind it
        assert time.perf_counter() - t0 < 3
    finally:
        osp._W.run_lock.release()


def test_model_name_env_default_and_override(monkeypatch):
    assert osp.whisper_model_name() == "base.en"
    monkeypatch.setenv("FLEXIE_WHISPER_MODEL", "small.en")
    assert osp.whisper_model_name() == "small.en"


def test_compute_types():
    assert osp._compute_type("cpu") == "int8"
    assert osp._compute_type("cuda") == "float16"


def test_cuda_load_error_falls_back_to_cpu(monkeypatch):
    built = _fake_builder(monkeypatch, cuda_load_fails=True)
    monkeypatch.setattr(osp, "detect_device", lambda: "cuda")
    assert osp.transcribe_pcm(_pcm(), 16000) == "open chrome"
    assert [m.device for m in built] == ["cpu"] and osp._W.device == "cpu"


def test_cuda_missing_dll_caught_by_warmup_at_load(monkeypatch):
    built = _fake_builder(monkeypatch, cuda_run_fails=True)
    monkeypatch.setattr(osp, "detect_device", lambda: "cuda")
    assert osp.get_whisper_model() is built[-1]
    assert [m.device for m in built] == ["cuda", "cpu"] and osp._W.device == "cpu"
    assert built[0].calls[0][1]["vad_filter"] is False       # the warm-up ran on the GPU model


def test_cuda_inference_error_retries_on_cpu(monkeypatch):
    built = _fake_builder(monkeypatch, cuda_late_fail=True)
    monkeypatch.setattr(osp, "detect_device", lambda: "cuda")
    assert osp.transcribe_pcm(_pcm(), 16000) == "open chrome"
    assert [m.device for m in built] == ["cuda", "cpu"] and osp._W.device == "cpu"


def test_transcribe_returns_empty_when_not_installed(monkeypatch):
    monkeypatch.setattr(osp, "faster_whisper_available", lambda: False)
    assert osp.transcribe_pcm(_pcm(), 16000) == ""
    assert osp.transcribe_pcm(b"", 16000) == ""


def test_transcribe_failure_returns_empty(monkeypatch):
    _fake_builder(monkeypatch)
    monkeypatch.setattr(osp, "detect_device", lambda: "cpu")
    osp.get_whisper_model().fail = True
    assert osp.transcribe_pcm(_pcm(), 16000) == ""


def test_load_failure_is_not_retried_every_utterance(monkeypatch):
    calls = []

    def boom(device):
        calls.append(device)
        raise OSError("model not found and offline")

    monkeypatch.setattr(osp, "_build_model", boom)
    monkeypatch.setattr(osp, "faster_whisper_available", lambda: True)
    monkeypatch.setattr(osp, "detect_device", lambda: "cpu")
    assert osp.transcribe_pcm(_pcm(), 16000) == ""
    assert osp.transcribe_pcm(_pcm(), 16000) == ""
    assert calls == ["cpu"]


def test_preload_runs_in_background(monkeypatch):
    built = _fake_builder(monkeypatch)
    monkeypatch.setattr(osp, "detect_device", lambda: "cpu")
    t = osp.preload_in_background()
    assert t is not None
    t.join(2)
    assert osp._W.model is built[0]
    assert osp.preload_in_background() is None     # already loaded


def test_clean_transcript_drops_silence_hallucinations():
    assert osp.clean_transcript(" Thank you. ") == ""
    assert osp.clean_transcript("You") == ""
    assert osp.clean_transcript(" Open Notepad! ") == "open notepad"


def test_is_model_cached_reads_hf_layout(monkeypatch, tmp_path):
    snap = tmp_path / "models--Systran--faster-whisper-tiny.en" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(osp, "_hf_cache_dirs", lambda: [str(tmp_path)])
    assert not osp.is_model_cached("tiny.en")
    (snap / "model.bin").write_bytes(b"x")
    assert osp.is_model_cached("tiny.en")


def test_recognize_offline_tries_faster_whisper_first(monkeypatch):
    v = object.__new__(VoiceInterface)
    v._whisper_available = True
    monkeypatch.setattr(osp, "transcribe_pcm", lambda raw, rate: "open chrome")
    monkeypatch.setitem(sys.modules, "whisper", None)   # would raise ImportError if reached
    assert v._recognize_offline(None, _pcm(), 16000) == "open chrome"
    assert v._whisper_available is True                  # tier 0 was never touched


def test_recognize_offline_falls_through_when_faster_whisper_empty(monkeypatch):
    v = object.__new__(VoiceInterface)
    v._whisper_available = False
    v._vosk_init_done = True
    v.vosk_model = None
    rec = FakeRecognizer()
    rec.recognize_sphinx = lambda audio, language=None: "Next Tier"
    v.recognizer = rec
    monkeypatch.setattr(osp, "transcribe_pcm", lambda raw, rate: "")
    assert v._recognize_offline(None, _pcm(), 16000) == "next tier"


def test_stt_local_never_calls_google(monkeypatch):
    """FLEXIE_STT=local while online: no Google final, no Google partials, offline chain used."""
    monkeypatch.setenv("FLEXIE_STT", "local")
    monkeypatch.setattr(voice_module, "is_online", lambda: True)
    frames = [silence_frame() for _ in range(10)] + [frame(1500) for _ in range(90)]   # 2.7 s: partials eligible
    v = make_voice(frames, tail=silence_frame())
    seen = []
    v._recognize_offline = lambda audio, raw, rate: seen.append(len(raw)) or "open notepad"
    assert v.listen_adaptive(mode="normal") == "open notepad"
    assert v.recognizer.google_calls == 0 and seen


# ------------------------------------------------------------------------------------------------ Kokoro
class FakeKokoro:
    created = []

    def __init__(self, model, voices):
        self.model, self.voices = model, voices

    def create(self, text, voice, speed=1.0, lang="en-us"):
        FakeKokoro.created.append((text, voice, lang))
        return np.zeros(2400, dtype=np.float32) + 0.1, 24000


@pytest.fixture
def kokoro_files(monkeypatch, tmp_path):
    m, vb = tmp_path / "kokoro-v1.0.onnx", tmp_path / "voices-v1.0.bin"
    m.write_bytes(b"x")
    vb.write_bytes(b"x")
    monkeypatch.setenv("FLEXIE_KOKORO_MODEL", str(m))
    monkeypatch.setenv("FLEXIE_KOKORO_VOICES", str(vb))
    monkeypatch.setitem(sys.modules, "kokoro_onnx", types.SimpleNamespace(Kokoro=FakeKokoro))
    monkeypatch.setattr(osp, "kokoro_installed", lambda: True)
    FakeKokoro.created = []
    return tmp_path


def test_kokoro_unavailable_without_files(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEXIE_KOKORO_MODEL", str(tmp_path / "missing.onnx"))
    monkeypatch.setattr(osp, "kokoro_installed", lambda: True)
    assert not osp.kokoro_available()
    assert osp.get_kokoro() is None


def test_kokoro_default_paths_use_data_file(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEXIE_DATA_DIR", str(tmp_path))
    model, voices = osp.kokoro_paths()
    assert model == os.path.join(str(tmp_path), "kokoro-v1.0.onnx")
    assert voices == os.path.join(str(tmp_path), "voices-v1.0.bin")


def test_kokoro_synthesizes_wav(kokoro_files):
    out = str(kokoro_files / "out.wav")
    assert osp.kokoro_available()
    assert osp.synthesize_to_wav("Good evening.", out)
    with wave.open(out) as wf:
        assert wf.getframerate() == 24000 and wf.getnframes() == 2400 and wf.getsampwidth() == 2
    assert FakeKokoro.created == [("Good evening.", "bm_george", "en-gb")]


class FakeMusic:
    def __init__(self, busy_forever=False):
        self.busy_forever, self.loaded, self.stopped, self._busy = busy_forever, None, False, 0

    def load(self, path):
        assert os.path.getsize(path) > 0
        self.loaded = path

    def play(self):
        self._busy = 3

    def get_busy(self):
        if self.busy_forever:
            return True
        self._busy -= 1
        return self._busy > 0

    def stop(self):
        self.stopped = True

    def unload(self):
        pass


def _fake_pygame(monkeypatch, music):
    mixer = types.SimpleNamespace(get_init=lambda: True, init=lambda: None, music=music)
    monkeypatch.setitem(sys.modules, "pygame", types.SimpleNamespace(mixer=mixer))


def test_speak_kokoro_plays_through_pygame(monkeypatch, kokoro_files):
    music = FakeMusic()
    _fake_pygame(monkeypatch, music)
    v = object.__new__(VoiceInterface)
    assert v._speak_kokoro("Hello there.") == SpeakResult.SPOKEN
    assert music.loaded and music.loaded.endswith(".wav")
    assert not os.path.exists(music.loaded)          # temp wav cleaned up


def test_speak_kokoro_is_interruptible(monkeypatch, kokoro_files):
    music = FakeMusic(busy_forever=True)
    _fake_pygame(monkeypatch, music)
    v = object.__new__(VoiceInterface)
    v._gen = 0
    threading.Timer(0.1, lambda: setattr(v, "interrupt_speech", True)).start()
    assert v._speak_kokoro("A long reply.") == SpeakResult.INTERRUPTED
    assert music.stopped


def _run_worker(v, text="Hello."):
    v.speech_queue = queue.Queue()
    v.stop_speech = False
    v.speech_queue.put((v._gen, text))
    t = threading.Thread(target=v._speech_worker, daemon=True)
    t.start()
    v.speech_queue.join()
    v.stop_speech = True
    t.join(2)


def _worker_voice(monkeypatch, *, kokoro, online, neural=SpeakResult.FAILED):
    v = object.__new__(VoiceInterface)
    v.speech_mode = "neural"
    v._neural_disabled = False
    v._neural_fail_count = 0
    v.calls = []
    v._speak_neural = lambda t: v.calls.append("neural") or neural
    v._speak_kokoro = lambda t: v.calls.append("kokoro") or SpeakResult.SPOKEN
    v._speak_sapi = lambda t: v.calls.append("sapi") or SpeakResult.SPOKEN
    monkeypatch.setattr(osp, "kokoro_available", lambda: kokoro)
    monkeypatch.setattr(voice_module, "is_online", lambda: online)
    return v


def test_worker_without_kokoro_is_unchanged(monkeypatch):
    v = _worker_voice(monkeypatch, kokoro=False, online=True)
    _run_worker(v)
    assert v.calls == ["neural", "sapi"]
    v = _worker_voice(monkeypatch, kokoro=False, online=False)
    _run_worker(v)
    assert v.calls == ["sapi"]


def test_worker_offline_uses_kokoro_before_sapi(monkeypatch):
    v = _worker_voice(monkeypatch, kokoro=True, online=False)
    _run_worker(v)
    assert v.calls == ["kokoro"]


def test_worker_online_edge_still_first(monkeypatch):
    v = _worker_voice(monkeypatch, kokoro=True, online=True, neural=SpeakResult.SPOKEN)
    _run_worker(v)
    assert v.calls == ["neural"]


def test_worker_tts_local_prefers_kokoro(monkeypatch):
    monkeypatch.setenv("FLEXIE_TTS", "local")
    v = _worker_voice(monkeypatch, kokoro=True, online=True, neural=SpeakResult.SPOKEN)
    _run_worker(v)
    assert v.calls == ["kokoro"]


def test_worker_explicit_sapi_mode_skips_kokoro(monkeypatch):
    monkeypatch.setenv("FLEXIE_TTS_MODE", "sapi")
    v = _worker_voice(monkeypatch, kokoro=True, online=False)
    _run_worker(v)
    assert v.calls == ["sapi"]


# ------------------------------------------------------------------------------------------------ doctor
def test_doctor_offline_stt_check():
    c = doctor.check_offline_stt(find=lambda m: False)
    assert c.status == WARN and "pip install faster-whisper" in c.fix
    c = doctor.check_offline_stt(find=lambda m: True, cached=lambda: True, device=lambda: "cuda")
    assert c.status == OK and "cuda" in c.detail and "base.en" in c.detail
    c = doctor.check_offline_stt(find=lambda m: True, cached=lambda: False, device=lambda: "cpu")
    assert c.status == WARN and "not cached" in c.detail


def test_doctor_offline_voice_check():
    c = doctor.check_offline_voice(find=lambda m: False, files_present=lambda: False)
    assert c.status == WARN and "pip install kokoro-onnx" in c.fix
    assert osp.KOKORO_MODEL_URL in c.fix and osp.KOKORO_VOICES_URL in c.fix
    assert doctor.check_offline_voice(find=lambda m: True, files_present=lambda: True).status == OK


def test_doctor_registers_both_checks():
    names = [n for n, _ in doctor.CHECKS]
    assert "Offline speech-to-text" in names and "Offline voice" in names
    for name in ("Offline speech-to-text", "Offline voice"):
        fn = dict(doctor.CHECKS)[name]
        t0 = time.monotonic()
        assert fn().status in (OK, WARN)          # never a failure, and fast
        assert time.monotonic() - t0 < 3.0


def test_no_speech_from_faster_whisper_never_loads_pytorch_whisper(monkeypatch):
    """Noise -> faster-whisper returns "" -> stop there. The openai-whisper tier imported torch (+370 MB, ~19 s)."""
    import builtins
    monkeypatch.setattr(osp, "transcribe_pcm", lambda raw, rate: "")
    monkeypatch.setattr(osp, "whisper_ready", lambda: True)
    real_import = builtins.__import__

    def guard(name, *a, **k):
        assert name not in ("whisper", "torch", "vosk"), f"{name} must not be imported"
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", guard)
    v = VoiceInterface.__new__(VoiceInterface)
    assert v._recognize_offline(None, b"\x00\x00" * 1600, 16000) == ""


def test_older_tiers_still_run_when_faster_whisper_is_unavailable(monkeypatch):
    monkeypatch.setattr(osp, "transcribe_pcm", lambda raw, rate: "")
    monkeypatch.setattr(osp, "whisper_ready", lambda: False)
    v = VoiceInterface.__new__(VoiceInterface)
    v._whisper_available = False                       # tier 0 off: falls through to the remaining tiers, no crash
    assert isinstance(v._recognize_offline(None, b"\x00\x00" * 1600, 16000), str)
