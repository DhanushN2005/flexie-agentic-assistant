"""On-device speech for Flexie: faster-whisper speech-to-text and Kokoro (ONNX) text-to-speech.

Both engines are optional. Nothing here imports a heavy package at module import time, nothing downloads a model
during import, and every public function fails soft (``""`` / ``False`` / ``None``) so ``interface/voice.py`` can
fall through to its next tier.

Environment switches (see docs/OFFLINE_VOICE.md):
    FLEXIE_STT=local              never send audio to Google; faster-whisper is the primary recogniser
    FLEXIE_WHISPER_MODEL          faster-whisper model name or local path (default "base.en")
    FLEXIE_WHISPER_DEVICE         auto (default) | cpu | cuda
    FLEXIE_TTS=local              prefer Kokoro over edge-tts even when online
    FLEXIE_KOKORO_MODEL           path to kokoro-v1.0.onnx  (default: data_file("kokoro-v1.0.onnx"))
    FLEXIE_KOKORO_VOICES          path to voices-v1.0.bin   (default: data_file("voices-v1.0.bin"))
    FLEXIE_KOKORO_VOICE           Kokoro voice id (default "bm_george", a British male)
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
import time
import wave

from utils.paths import data_file

log = logging.getLogger(__name__)

WHISPER_SAMPLE_RATE = 16000
DEFAULT_WHISPER_MODEL = "base.en"
DEFAULT_KOKORO_VOICE = "bm_george"
KOKORO_MODEL_NAME = "kokoro-v1.0.onnx"
KOKORO_VOICES_NAME = "voices-v1.0.bin"
KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

# A failed model load is not retried on every utterance (a missing download would cost seconds each time).
LOAD_RETRY_SECONDS = 60.0

# Whisper is known to "hear" these in silence or breath noise. Exact-match only, so real commands are untouched.
_HALLUCINATIONS = {"you", "thank you", "thanks for watching", "thank you for watching", "bye", "so", "uh", "um"}


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


# ============================================================================================== speech-to-text
def stt_local_only() -> bool:
    """FLEXIE_STT=local: audio never leaves the machine (no Google ASR, no Google partials)."""
    return (os.getenv("FLEXIE_STT") or "").strip().lower() == "local"


def whisper_model_name() -> str:
    return (os.getenv("FLEXIE_WHISPER_MODEL") or DEFAULT_WHISPER_MODEL).strip() or DEFAULT_WHISPER_MODEL


def faster_whisper_available() -> bool:
    return _has_module("faster_whisper")


def _hf_cache_dirs() -> list[str]:
    dirs = []
    for env in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.getenv(env):
            dirs.append(os.getenv(env))
    if os.getenv("HF_HOME"):
        dirs.append(os.path.join(os.getenv("HF_HOME"), "hub"))
    dirs.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub"))
    return dirs


def _repo_for(name: str) -> str:
    """faster-whisper's own size -> repo map when available, else its Systran naming convention."""
    try:
        from faster_whisper.utils import _MODELS  # type: ignore  # noqa: PLC0415
        if name in _MODELS:
            return _MODELS[name]
    except Exception:  # noqa: BLE001
        pass
    return name if "/" in name else f"Systran/faster-whisper-{name}"


def is_model_cached(name: str | None = None) -> bool:
    """True when the model is a local directory or already sits in the Hugging Face cache (no network)."""
    name = name or whisper_model_name()
    if os.path.isdir(name):
        return os.path.isfile(os.path.join(name, "model.bin"))
    folder = "models--" + _repo_for(name).replace("/", "--")
    for root in _hf_cache_dirs():
        snaps = os.path.join(root, folder, "snapshots")
        try:
            for snap in os.listdir(snaps):
                if os.path.isfile(os.path.join(snaps, snap, "model.bin")):
                    return True
        except OSError:
            continue
    return False


def detect_device() -> str:
    """'cuda' when FLEXIE_WHISPER_DEVICE allows it and CTranslate2 sees a GPU, else 'cpu'."""
    pref = (os.getenv("FLEXIE_WHISPER_DEVICE") or "auto").strip().lower()
    if pref in ("cpu", "cuda"):
        return pref
    try:
        import ctranslate2  # noqa: PLC0415
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:  # noqa: BLE001
        return "cpu"


def _compute_type(device: str) -> str:
    return "float16" if device == "cuda" else "int8"


class _WhisperState:
    model = None
    device = ""
    load_error = ""
    load_failed_at = 0.0
    lock = threading.Lock()          # guards loading
    run_lock = threading.Lock()      # one transcription at a time (the model is shared)
    preload_thread: threading.Thread | None = None


_W = _WhisperState()


def _build_model(device: str):
    from faster_whisper import WhisperModel  # noqa: PLC0415
    return WhisperModel(whisper_model_name(), device=device, compute_type=_compute_type(device))


def _cuda_warmup(model) -> None:
    """Run 0.5 s of zeros through the encoder: CTranslate2 loads cuBLAS/cuDNN lazily, so a GPU model can load
    fine and still fail on first use (e.g. "cublas64_12.dll is not found"). Raises on such a failure."""
    import numpy as np  # noqa: PLC0415
    segments, _ = model.transcribe(np.zeros(WHISPER_SAMPLE_RATE // 2, dtype=np.float32), language="en",
                                   beam_size=1, vad_filter=False)
    for _ in segments:
        pass


def whisper_ready() -> bool:
    """faster-whisper is loaded and working, so its answer (even "no speech") is final."""
    return _W.model is not None and not _W.load_error


def get_whisper_model():
    """Lazy singleton. CUDA first when available; any CUDA error falls back to CPU int8. None when unavailable."""
    if _W.model is not None:
        return _W.model
    with _W.lock:
        if _W.model is not None:
            return _W.model
        if _W.load_failed_at and time.monotonic() - _W.load_failed_at < LOAD_RETRY_SECONDS:
            return None
        if not faster_whisper_available():
            _W.load_error = "faster-whisper not installed"
            _W.load_failed_at = time.monotonic()
            return None
        t0 = time.perf_counter()
        device = detect_device()
        try:
            try:
                model = _build_model(device)
                if device == "cuda":
                    _cuda_warmup(model)
            except Exception as e:  # noqa: BLE001
                if device != "cuda":
                    raise
                log.warning("faster-whisper: CUDA load failed (%s); falling back to CPU int8", e)
                device = "cpu"
                model = _build_model(device)
        except Exception as e:  # noqa: BLE001
            _W.load_error = f"{type(e).__name__}: {e}"
            _W.load_failed_at = time.monotonic()
            log.warning("faster-whisper: model '%s' unavailable: %s", whisper_model_name(), _W.load_error)
            return None
        _W.model, _W.device, _W.load_error, _W.load_failed_at = model, device, "", 0.0
        log.info("faster-whisper: loaded '%s' on %s (%s) in %.2fs", whisper_model_name(), device,
                 _compute_type(device), time.perf_counter() - t0)
        return model


def _fallback_to_cpu(err: Exception):
    """A CUDA model that loaded but cannot run (missing cuBLAS/cuDNN DLL, OOM): rebuild it on the CPU once."""
    with _W.lock:
        if _W.device != "cuda":
            return None
        log.warning("faster-whisper: CUDA inference failed (%s); switching to CPU int8", err)
        try:
            _W.model, _W.device = _build_model("cpu"), "cpu"
        except Exception as e:  # noqa: BLE001
            _W.model, _W.device = None, ""
            _W.load_error, _W.load_failed_at = f"{type(e).__name__}: {e}", time.monotonic()
            return None
        return _W.model


def preload_in_background() -> threading.Thread | None:
    """Start loading the model now so the first spoken command is not slowed by it (idempotent)."""
    if _W.model is not None or not faster_whisper_available():
        return None
    t = _W.preload_thread
    if t is not None and t.is_alive():
        return t
    t = threading.Thread(target=get_whisper_model, daemon=True, name="flexie_whisper_preload")
    _W.preload_thread = t
    t.start()
    return t


def pcm16_to_float32(raw: bytes, sample_rate: int):
    """Raw little-endian 16-bit mono PCM -> float32 numpy array in [-1, 1] at 16 kHz (no temp file, no ffmpeg)."""
    import numpy as np  # noqa: PLC0415
    usable = len(raw) - (len(raw) % 2)
    audio = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32) / 32768.0
    if sample_rate and sample_rate != WHISPER_SAMPLE_RATE and audio.size:
        n_out = max(1, int(round(audio.size * WHISPER_SAMPLE_RATE / float(sample_rate))))
        x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
        audio = np.interp(x_new, x_old, audio).astype(np.float32)
    return audio


def clean_transcript(text: str) -> str:
    """Lower-case, trim, drop trailing punctuation (Google returns none) and known silence hallucinations."""
    t = (text or "").strip().lower()
    t = t.strip(" \t\n.!?,;:\"'")
    if t in _HALLUCINATIONS:
        return ""
    return t


# Lazy WhisperModel load and segment joining. Flexie passes a float32 array straight to the model instead of writing a temp file.
WHISPER_MAX_SECONDS = 15.0     # longest clip transcribed offline (the tail is kept)


def transcribe_pcm(raw: bytes, sample_rate: int) -> str:
    """Transcribe raw 16-bit PCM. Returns "" on any failure so the caller's next tier runs."""
    if not raw:
        return ""
    t0 = time.perf_counter()
    model = get_whisper_model()
    if model is None:
        return ""
    t_load = time.perf_counter() - t0
    try:
        audio = pcm16_to_float32(raw, sample_rate)
    except Exception as e:  # noqa: BLE001
        log.warning("faster-whisper: could not decode PCM: %s", e)
        return ""

    if audio.size > WHISPER_MAX_SECONDS * WHISPER_SAMPLE_RATE:
        audio = audio[-int(WHISPER_MAX_SECONDS * WHISPER_SAMPLE_RATE):]     # a command is never longer; keep the end

    def _run(m):
        # One decoding pass: the default temperature fallback re-decodes up to 6 times when it hears no clear
        # words (noise, TV), which is where most of the waiting went. Same text on real speech (measured).
        segments, _info = m.transcribe(audio, language="en", beam_size=1, vad_filter=True, temperature=0.0,
                                       condition_on_previous_text=False, without_timestamps=True)
        return "".join(seg.text for seg in segments)

    if not _W.run_lock.acquire(timeout=2.0):
        # still busy with an older clip: that clip is stale by now, and queueing behind it made every reply late
        log.info("faster-whisper: busy with an earlier clip, skipping this one")
        return ""
    try:
        try:
            try:
                text = _run(model)
            except Exception as e:  # noqa: BLE001
                cpu = _fallback_to_cpu(e) if _W.device == "cuda" else None
                if cpu is None:
                    raise
                text = _run(cpu)
        finally:
            _W.run_lock.release()
    except Exception as e:  # noqa: BLE001
        log.warning("faster-whisper: transcription failed: %s: %s", type(e).__name__, e)
        return ""
    out = clean_transcript(text)
    log.info("VAD [Timing]: faster-whisper %s on %s: %.2fs audio -> %.2fs (model wait %.2fs) \"%s\"",
             whisper_model_name(), _W.device or "?", audio.size / float(WHISPER_SAMPLE_RATE),
             time.perf_counter() - t0, t_load, out)
    return out


def whisper_status() -> dict:
    return {"installed": faster_whisper_available(), "model": whisper_model_name(),
            "cached": is_model_cached(), "loaded": _W.model is not None,
            "device": _W.device or detect_device(), "error": _W.load_error}


# ============================================================================================== text-to-speech
def tts_local_preferred() -> bool:
    """FLEXIE_TTS=local: speak with Kokoro even when edge-tts (online) would work."""
    return (os.getenv("FLEXIE_TTS") or "").strip().lower() == "local"


def kokoro_paths() -> tuple[str, str]:
    model = os.getenv("FLEXIE_KOKORO_MODEL") or data_file(KOKORO_MODEL_NAME)
    voices = os.getenv("FLEXIE_KOKORO_VOICES") or data_file(KOKORO_VOICES_NAME)
    return model, voices


def kokoro_installed() -> bool:
    return _has_module("kokoro_onnx")


def kokoro_files_present() -> bool:
    model, voices = kokoro_paths()
    return os.path.isfile(model) and os.path.isfile(voices)


def kokoro_available() -> bool:
    return kokoro_installed() and kokoro_files_present()


def kokoro_voice() -> str:
    return (os.getenv("FLEXIE_KOKORO_VOICE") or DEFAULT_KOKORO_VOICE).strip() or DEFAULT_KOKORO_VOICE


def _kokoro_lang(voice: str) -> str:
    # Kokoro voice ids are "{lang}{gender}_{name}"; "b" is British English.
    return "en-gb" if voice[:1] == "b" else "en-us"


class _KokoroState:
    engine = None
    load_failed_at = 0.0
    lock = threading.Lock()


_K = _KokoroState()


def get_kokoro():
    """Lazy singleton kokoro_onnx.Kokoro, or None."""
    if _K.engine is not None:
        return _K.engine
    with _K.lock:
        if _K.engine is not None:
            return _K.engine
        if _K.load_failed_at and time.monotonic() - _K.load_failed_at < LOAD_RETRY_SECONDS:
            return None
        if not kokoro_available():
            return None
        t0 = time.perf_counter()
        try:
            from kokoro_onnx import Kokoro  # noqa: PLC0415
            model, voices = kokoro_paths()
            _K.engine = Kokoro(model, voices)
        except Exception as e:  # noqa: BLE001
            _K.load_failed_at = time.monotonic()
            log.warning("Kokoro: load failed: %s: %s", type(e).__name__, e)
            return None
        log.info("Kokoro: loaded in %.2fs", time.perf_counter() - t0)
        return _K.engine


def write_wav(path: str, samples, sample_rate: int) -> None:
    """float32 [-1, 1] samples -> 16-bit mono WAV (stdlib wave; no soundfile dependency)."""
    import numpy as np  # noqa: PLC0415
    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm.tobytes())


def synthesize_to_wav(text: str, path: str, speed: float = 1.0) -> bool:
    """Synthesise ``text`` with Kokoro into a WAV file. False on any failure."""
    engine = get_kokoro()
    if engine is None or not text:
        return False
    voice = kokoro_voice()
    t0 = time.perf_counter()
    try:
        samples, sr = engine.create(text, voice=voice, speed=speed, lang=_kokoro_lang(voice))
        if samples is None or len(samples) == 0:
            return False
        write_wav(path, samples, sr)
    except Exception as e:  # noqa: BLE001
        log.warning("Kokoro: synthesis failed: %s: %s", type(e).__name__, e)
        return False
    log.info("TTS [Kokoro]: synthesised %d chars in %.2fs", len(text), time.perf_counter() - t0)
    return True


def kokoro_install_hint() -> str:
    model, voices = kokoro_paths()
    return (f"pip install kokoro-onnx; download {KOKORO_MODEL_URL} -> {model} and "
            f"{KOKORO_VOICES_URL} -> {voices}")
