import enum
import logging
import os
import queue
import re
import socket
import tempfile
import threading
import time

import speech_recognition as sr

from interface import offline_speech
from utils.config import Config
from utils.helpers import is_online

try:  # audioop is C-speed; it was removed from the stdlib in Python 3.13
    import audioop as _audioop
except ImportError:  # pragma: no cover
    _audioop = None


class SpeakResult(enum.IntEnum):
    """Outcome of one TTS attempt. FAILED is falsy; INTERRUPTED must NOT trigger a fallback."""
    FAILED = 0
    SPOKEN = 1
    INTERRUPTED = 2


SAPI_TEXT_ENV = "FLEXIE_TTS_TEXT"


def build_sapi_command(rate, volume) -> list:
    """argv for the PowerShell SAPI fallback.

    The spoken text is NEVER part of the command line: the script reads it from
    the ``FLEXIE_TTS_TEXT`` environment variable, so quotes (ASCII or curly),
    ``;``, ``$()``, backticks and newlines cannot alter what PowerShell executes.
    Rate/volume are coerced to bounded ints for the same reason.
    """
    try:
        rate_i = max(-10, min(10, int(rate)))
    except (TypeError, ValueError):
        rate_i = 0
    try:
        vol_i = max(0, min(100, int(volume)))
    except (TypeError, ValueError):
        vol_i = 100
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$synth.Rate = {rate_i}; "
        f"$synth.Volume = {vol_i}; "
        f"$synth.Speak($env:{SAPI_TEXT_ENV})"
    )
    return ["powershell", "-NoProfile", "-Command", script]


def _frame_rms_peak(raw_chunk: bytes, count: int):
    """Raw int16 RMS and peak of one frame (audioop when available)."""
    if _audioop is not None:
        return float(_audioop.rms(raw_chunk, 2)), int(_audioop.max(raw_chunk, 2))
    import math
    import struct
    shorts = struct.unpack(f"{count}h", raw_chunk)
    rms = math.sqrt(sum(float(x) * float(x) for x in shorts) / count)
    return rms, max(max(shorts), -min(shorts))

# ---------------------------------------------------------------------------
# Speech text preparation — turns LLM/UI text into natural spoken prose.
# ---------------------------------------------------------------------------
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0001F900-\U0001F9FF\U0000FE0F\U0000200D]+",
    flags=re.UNICODE,
)


def prepare_speech_text(text: str) -> str:
    """Clean markdown/code/emoji noise into natural, speakable prose."""
    if not text:
        return ""
    t = text
    # Code fences: keep the code content, drop the fence + language tag
    t = re.sub(r"```[\w-]*\n(.*?)```", r"\1", t, flags=re.DOTALL)
    # Inline code spans
    t = re.sub(r"`([^`]+)`", r"\1", t)
    # Links/images -> just the label
    t = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", t)
    # Headers
    t = re.sub(r"^\s{0,3}#{1,6}\s+", "", t, flags=re.MULTILINE)
    # Bold/italic/strikethrough markers
    t = re.sub(r"(\*\*\*|\*\*|\*|__|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", t)
    # List markers -> spoken prose (numbers often read better than '1 point')
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*\d+[.)]\s+", "", t, flags=re.MULTILINE)
    # Table pipes and bullet glyphs -> spoken pause
    t = t.replace("|", " ")
    t = t.replace("\u2022", ",")
    # Emojis and decorative symbols
    t = _EMOJI_RE.sub("", t)
    # Symbols a person would speak as words
    t = t.replace("&", " and ").replace("%", " percent")
    # Ellipses read as pauses
    t = re.sub(r"\.{3,}", ".", t)
    # Any leftover markdown punctuation that TTS would mangle
    t = re.sub(r"[*_#~<>{}\[\]\\]+", " ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


# ---------------------------------------------------------------------------
# VAD tuning.
#
# IMPORTANT: every energy value below is in RAW 16-bit RMS units — the exact
# scale used by speech_recognition's `energy_threshold` (audioop.rms). The old
# code mixed two scales: the ambient floor came from `energy_threshold`
# (raw RMS, e.g. ~70-500) while the frame level was divided by 32768 and
# multiplied by 1000 (~33x smaller), so the `80.0` floor silently meant
# raw RMS ~2620 (-22 dBFS) and normal speech never crossed it.
# ---------------------------------------------------------------------------
def _env_number(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


VAD_MIN_ENERGY = _env_number("FLEXIE_VAD_MIN_ENERGY", 120.0)      # ~ -48 dBFS floor
VAD_ENERGY_RATIO = _env_number("FLEXIE_VAD_ENERGY_RATIO", 1.5)    # above ambient
VAD_FRAME_MS = 30          # webrtcvad accepts ONLY 10/20/30 ms frames
VAD_MIN_ONSET_FRAMES = 3        # ~90 ms of sustained level -> a real word, not a click
VAD_MIN_UTTERANCE_SECONDS = 0.24   # shorter blips are never sent to ASR
VAD_PRE_ROLL_SECONDS = 0.3         # audio kept before the detected onset
VAD_STUCK_MUTE_SECONDS = 30.0   # long TTS replies may legitimately run 10-25s
VAD_MIC_SAMPLE_RATE = 16000     # preferred rate: Google ASR + webrtcvad optimum
# Google found no words: a short clip may be a command it misheard (retry offline), a long one is background talk.
OFFLINE_RETRY_MAX_SECONDS = _env_number("FLEXIE_OFFLINE_RETRY_MAX_SECONDS", 6.0)


_BARGE_IN = re.compile(r"^(?:(?:hey |ok |okay )?flexie[ ,]*)?(?:please )?(?:stop(?: it| talking| that)?|cancel(?: that| it)?|"
                       r"never ?mind|quiet|be quiet|shut up|enough|pause|wait|hold on)(?: please| flexie)?[.!]?$", re.I)


def is_barge_in_phrase(heard: str, speaking: str = "") -> bool:
    """True when ``heard`` is a short stop phrase from the user and not an echo of what Flexie is saying."""
    h = re.sub(r"\s+", " ", (heard or "").lower()).strip()
    if not h or len(h.split()) > 4 or not _BARGE_IN.match(h):
        return False
    return h.rstrip(".!") not in re.sub(r"\s+", " ", (speaking or "").lower())


class VoiceInterface:
    # Class-level defaults so partially-constructed instances (tests) stay safe.
    interrupt_speech = False
    _gen = 0                 # bumped by stop(); queued items carry the generation they were queued in
    _playing_gen = 0
    _buffer_lock = threading.Lock()
    _asr_inflight = False
    _last_partial_sent = ""
    _udp_sock = None
    _udp_lock = threading.Lock()
    _ui_ports_cache = ([9886], 0.0)
    _mic_ready = None
    _kokoro_disabled = False
    _kokoro_fail_count = 0
    muted = False            # Flexie's voice is off: nothing is spoken (orchestrator.set_voice_muted)

    def __init__(self):
        self.recognizer = sr.Recognizer()
        self.recognizer.energy_threshold = 150 # Lowered from 300 - fixes quiet voice not detected
        self.recognizer.pause_threshold = 0.45 # Ultra-fast endpoint detection
        self.recognizer.non_speaking_duration = 0.25
        self.recognizer.operation_timeout = 8  # never let Google ASR hang the voice thread
        self.recognizer.dynamic_energy_threshold = False  # we manage noise_floor ourselves via _noise_floor_persist

        self.speech_queue = queue.Queue()
        self.stop_speech = False
        self.is_speaking = False
        self.last_spoken_text = None
        self.last_spoken_time = 0
        self.lang = "en-IN" # Default to Indian English
        # Serializes Google ASR calls so the live partial recognizer and the
        # final recognizer never hit the API at once (that caused dropped words).
        self._asr_lock = threading.Lock()

        # TTS dynamic parameters (modulatable by orchestrator commands)
        self.speech_rate = 1
        self.speech_volume = 100

        # Speech buffering for natural chunked playback
        self._speech_buffer = ""

        # TTS engine selection: neural (Edge, natural) vs sapi (offline SAPI).
        self.speech_mode = os.getenv("FLEXIE_TTS_MODE", "neural").lower()
        import importlib.util
        has_edge = importlib.util.find_spec("edge_tts") is not None
        if self.speech_mode == "neural" and not has_edge:
            logging.warning("FLEXIE_TTS_MODE=neural but edge-tts not installed — using SAPI")
            self.speech_mode = "sapi"
        # Neural failure counter: after 3 consecutive 403s skip neural for the session
        self._neural_fail_count = 0
        self._neural_disabled = False
        # suppress_asr: set True externally (e.g. YouTube playing) to skip ASR on VAD hits
        self.suppress_asr = False
        # Optional full-duplex barge-in: allow stop/wake words to interrupt active TTS
        self.barge_in_enabled = os.getenv("FLEXIE_VOICE_BARGE_IN", "0").strip().lower() in ("1", "true", "yes", "on")
        # post-TTS silence buffer end time: keep VAD muted briefly after speech finishes
        self._speak_end_time = 0.0

        # Shared TTS Engine
        self.engine_lock = threading.Lock()
        self._engine = None

        # Report TTS configuration (no pyttsx3 voice enumeration: it cost seconds at startup)
        print("\n[Voice Setup]")
        if self.speech_mode == "neural":
            print(f" - TTS: Edge neural (natural) | voice: {self.EDGE_VOICE}")
        else:
            print(" - TTS: Windows SAPI (offline fallback)")
        if offline_speech.kokoro_available():
            print(f" - Offline neural TTS: Kokoro | voice: {offline_speech.kokoro_voice()}"
                  + (" (preferred: FLEXIE_TTS=local)" if offline_speech.tts_local_preferred() else ""))
        if offline_speech.stt_local_only():
            print(f" - STT: local only (FLEXIE_STT=local) | faster-whisper {offline_speech.whisper_model_name()}")
            # Load the model now, off the startup path, so the first command is not slow.
            offline_speech.preload_in_background()

        # Start speech thread
        self.speech_thread = threading.Thread(target=self._speech_worker, daemon=True)
        self.speech_thread.start()

        # 1. Establish persistent open microphone stream context to avoid device locking failures
        self._mic = None
        self._mic_context = None
        self._mic_sample_rate = None
        # Mic open + 1.5 s ambient calibration run in the background so startup is
        # not blocked; listen_adaptive() waits on _mic_ready before using the stream.
        self._mic_ready = threading.Event()
        threading.Thread(target=self._init_mic_background, daemon=True, name="flexie_mic_init").start()

    def _init_mic_background(self):
        try:
            logging.info("Voice: Initializing persistent microphone stream...")
            self._mic, self._mic_sample_rate = self._open_mic_stream()
            logging.info(f"Voice: Mic stream live @ {self._mic_sample_rate} Hz.")
            logging.info("Voice: Calibrating microphone for ambient noise floor...")
            self.recognizer.adjust_for_ambient_noise(self._mic, duration=1.5)
            logging.info(f"Voice: Calibration complete. Dynamic threshold baseline set to {self.recognizer.energy_threshold:.1f} (raw RMS)")
        except Exception as ce:
            logging.error(f"Voice: Persistent mic initialization/calibration failed: {ce}")
        finally:
            self._mic_ready.set()

    def _interrupted(self) -> bool:
        """True when stop() was called after the current utterance began."""
        return self.interrupt_speech or self._gen != self._playing_gen

    # ------------------------------------------------------------------
    # TTS engines
    # ------------------------------------------------------------------
    # Voice selection (env-overridable):
    #   FLEXIE_VOICE   — Edge neural voice name. Defaults to a warm British
    #                    male, the closest free match to a polished butler voice.
    #   FLEXIE_TTS_MODE — "neural" (default) | "sapi" (offline robotic fallback)
    EDGE_VOICE = os.getenv("FLEXIE_VOICE", "en-GB-RyanNeural")

    def _speak_neural(self, text: str) -> SpeakResult:
        """Speak via Edge neural TTS (natural, high quality).

        Streams audio chunks from edge-tts into an in-memory buffer and plays
        the first chunk as soon as it arrives, cutting perceived latency by
        ~400 ms vs the old save-full-mp3-then-play approach.
        Returns SPOKEN / INTERRUPTED (user stop: do NOT fall back) / FAILED (fall back to SAPI).
        """
        try:
            import edge_tts
            import pygame
        except Exception as e:
            logging.info(f"TTS [Neural]: unavailable ({e}); will use SAPI fallback")
            return SpeakResult.FAILED

        self._playing_gen = self._gen
        fd, tmp_path = tempfile.mkstemp(prefix="flexie_tts_", suffix=".mp3")
        os.close(fd)
        try:
            async def _synth_stream():
                """Stream edge-tts chunks and write to file as they arrive."""
                communicate = edge_tts.Communicate(text, self.EDGE_VOICE)
                with open(tmp_path, "wb") as fp:
                    async for chunk in communicate.stream():
                        if chunk["type"] == "audio":
                            fp.write(chunk["data"])

            import asyncio
            try:
                loop = asyncio.get_event_loop()
                if loop.is_closed():
                    raise RuntimeError
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
            loop.run_until_complete(_synth_stream())

            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                raise RuntimeError("edge-tts produced no audio")

            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.load(tmp_path)
            pygame.mixer.music.play()

            self._active_music_channel = True
            while pygame.mixer.music.get_busy():
                if self._interrupted():
                    logging.info("TTS [Neural]: interruption detected — stopping playback")
                    pygame.mixer.music.stop()
                    self._active_music_channel = False
                    return SpeakResult.INTERRUPTED
                time.sleep(0.02)

            self._active_music_channel = False
            return SpeakResult.SPOKEN
        except Exception as e:
            logging.warning(f"TTS [Neural]: synthesis/playback failed: {e}")
            self._active_music_channel = False
            try:
                pygame.mixer.music.stop()
            except Exception as _e:
                logging.debug("[interface/voice.py:230] Swallowed exception: %s: %s", type(_e).__name__, _e)
        finally:
            try:
                os.remove(tmp_path)
            except OSError as _e:
                logging.debug("[interface/voice.py:235] Swallowed exception: %s: %s", type(_e).__name__, _e)
        return SpeakResult.FAILED

    _sp_voice = None
    _sp_failed = False

    def _sapi_voice(self):
        """One SAPI voice kept alive in the speech thread (COM, in-process).

        Starting PowerShell for every sentence cost 1-2 s each, so replies fell a
        whole turn behind. Must only be called from the speech worker thread.
        """
        if os.getenv("FLEXIE_TTS_INPROC", "1").strip().lower() in ("0", "off", "false", "no"):
            return None                       # PowerShell path only (tests set this so nothing is spoken aloud)
        if self._sp_voice is None and not self._sp_failed:
            try:
                import pythoncom
                import win32com.client
                pythoncom.CoInitialize()
                self._sp_voice = win32com.client.Dispatch("SAPI.SpVoice")
                logging.info("TTS [SAPI]: in-process voice ready")
            except Exception as e:  # noqa: BLE001 - no pywin32 / no SAPI: use PowerShell
                self._sp_failed = True
                logging.info("TTS [SAPI]: in-process voice unavailable (%s); using PowerShell", e)
        return self._sp_voice

    def _speak_sapi_inproc(self, text: str) -> SpeakResult:
        v = self._sapi_voice()
        if v is None:
            return SpeakResult.FAILED
        SVSF_ASYNC, SVSF_PURGE, SVSF_NOT_XML = 1, 2, 16      # text is never parsed as SAPI XML
        try:
            try:
                v.Rate = max(-10, min(10, int(self.speech_rate)))
                v.Volume = max(0, min(100, int(self.speech_volume)))
            except (TypeError, ValueError):
                pass
            v.Speak(text.replace("\x00", ""), SVSF_ASYNC | SVSF_NOT_XML)
            while not v.WaitUntilDone(20):
                if self._interrupted():
                    logging.info("TTS [SAPI]: interruption detected - purging speech")
                    v.Speak("", SVSF_ASYNC | SVSF_PURGE)
                    return SpeakResult.INTERRUPTED
            return SpeakResult.SPOKEN
        except Exception as e:  # noqa: BLE001
            logging.warning("TTS [SAPI]: in-process speech failed (%s); using PowerShell", e)
            self._sp_voice = None
            self._sp_failed = True
            return SpeakResult.FAILED

    def _speak_sapi(self, text: str) -> SpeakResult:
        """Offline SAPI: in-process voice first (fast), PowerShell System.Speech as the fallback."""
        logging.info(f"TTS [SAPI]: Speaking: '{text}'")
        self._playing_gen = self._gen
        result = self._speak_sapi_inproc(text)
        if result != SpeakResult.FAILED:
            return result
        try:
            import subprocess
            env = dict(os.environ)
            # Text travels in the environment, never in the command line.
            env[SAPI_TEXT_ENV] = text.replace("\x00", "")

            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            self._active_speech_proc = subprocess.Popen(
                build_sapi_command(self.speech_rate, self.speech_volume),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                startupinfo=startupinfo,
                env=env,
            )

            while self._active_speech_proc.poll() is None:
                if self._interrupted():
                    logging.info("TTS [SAPI]: interruption detected. Terminating speech process.")
                    try:
                        self._active_speech_proc.terminate()
                        self._active_speech_proc.wait(timeout=1.0)
                    except Exception as _e:
                        logging.debug("[interface/voice.py:292] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    self._active_speech_proc = None
                    return SpeakResult.INTERRUPTED
                time.sleep(0.02)

            self._active_speech_proc = None
            return SpeakResult.SPOKEN
        except Exception as e:
            logging.error(f"SAPI TTS Exception: {e}")
            self._active_speech_proc = None
            return SpeakResult.FAILED

    def _kokoro_usable(self) -> bool:
        """Kokoro (kokoro-onnx + both model files) is present and has not been disabled for this session."""
        if self._kokoro_disabled:
            return False
        try:
            return offline_speech.kokoro_available()
        except Exception as _e:  # noqa: BLE001
            logging.debug("[interface/voice.py] kokoro probe failed: %s: %s", type(_e).__name__, _e)
            return False

    def _speak_kokoro(self, text: str) -> SpeakResult:
        """Offline neural voice via Kokoro (ONNX). Plays through the same pygame path as edge-tts, so stop()
        and barge-in interrupt it the same way. SPOKEN / INTERRUPTED (no fallback) / FAILED (fall back)."""
        try:
            import pygame
        except Exception as e:
            logging.info(f"TTS [Kokoro]: pygame unavailable ({e})")
            return SpeakResult.FAILED

        self._playing_gen = self._gen
        fd, tmp_path = tempfile.mkstemp(prefix="flexie_kokoro_", suffix=".wav")
        os.close(fd)
        try:
            if not offline_speech.synthesize_to_wav(text, tmp_path):
                return SpeakResult.FAILED
            if self._interrupted():          # stop() arrived while synthesising: say nothing
                return SpeakResult.INTERRUPTED

            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.load(tmp_path)
            pygame.mixer.music.play()

            self._active_music_channel = True
            while pygame.mixer.music.get_busy():
                if self._interrupted():
                    logging.info("TTS [Kokoro]: interruption detected — stopping playback")
                    pygame.mixer.music.stop()
                    self._active_music_channel = False
                    return SpeakResult.INTERRUPTED
                time.sleep(0.02)

            self._active_music_channel = False
            return SpeakResult.SPOKEN
        except Exception as e:
            logging.warning(f"TTS [Kokoro]: synthesis/playback failed: {e}")
            self._active_music_channel = False
            try:
                pygame.mixer.music.stop()
            except Exception as _e:
                logging.debug("[interface/voice.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
        finally:
            try:
                pygame.mixer.music.unload()  # release the file handle so the temp wav can be removed
            except Exception as _e:
                logging.debug("[interface/voice.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
            try:
                os.remove(tmp_path)
            except OSError as _e:
                logging.debug("[interface/voice.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
        return SpeakResult.FAILED

    def _speak_kokoro_tracked(self, text: str) -> SpeakResult:
        """_speak_kokoro plus a failure streak: after 3 consecutive failures Kokoro is skipped this session."""
        result = self._speak_kokoro(text)
        if result == SpeakResult.FAILED:
            self._kokoro_fail_count = self._kokoro_fail_count + 1
            if self._kokoro_fail_count >= 3:
                self._kokoro_disabled = True
                logging.warning("TTS [Kokoro]: disabled after 3 consecutive failures")
        elif result == SpeakResult.SPOKEN:
            self._kokoro_fail_count = 0
        return result

    def _speech_worker(self):

        """Dedicated thread for TTS that uses highly robust, out-of-process speech."""
        self.interrupt_speech = False
        self._active_speech_proc = None

        while not self.stop_speech:
            try:
                item = self.speech_queue.get(timeout=0.2)
                try:
                    gen, text = item if isinstance(item, tuple) else (self._gen, item)
                    # Items queued before a stop() belong to an interrupted reply: drop them.
                    if not text or gen != self._gen:
                        continue
                    self._playing_gen = gen
                    self.interrupt_speech = False

                    print(f"\n[Voice Output]: {text}")
                    logging.info(f"TTS Start: {text}")

                    self.is_speaking = True
                    self._speak_start_time = time.time()
                    self._speaking_text = text

                    # Neural-first with automatic offline fallback ONLY on failure; a
                    # user interruption must never replay the sentence in SAPI.
                    result = SpeakResult.FAILED
                    # Kokoro (offline neural) is only considered when it is fully installed; without it the
                    # chain below is exactly edge-tts -> SAPI as before.
                    kokoro_ok = self._kokoro_usable()
                    kokoro_first = kokoro_ok and offline_speech.tts_local_preferred()
                    if kokoro_first:
                        result = self._speak_kokoro_tracked(text)
                    use_neural = (
                        not kokoro_first
                        and self.speech_mode == "neural"
                        and not self._neural_disabled
                        and is_online()
                    )
                    if use_neural:
                        result = self._speak_neural(text)
                        if result == SpeakResult.FAILED:
                            self._neural_fail_count += 1
                            if self._neural_fail_count >= 3:
                                self._neural_disabled = True
                                logging.warning(
                                    "TTS [Neural]: disabled after 3 consecutive failures — using SAPI only"
                                )
                        elif result == SpeakResult.SPOKEN:
                            self._neural_fail_count = 0
                    # edge-tts offline / failed / not installed: offline neural voice before robotic SAPI.
                    # An explicit FLEXIE_TTS_MODE=sapi choice is respected (unless FLEXIE_TTS=local).
                    if (result == SpeakResult.FAILED and gen == self._gen and kokoro_ok and not kokoro_first
                            and self._kokoro_usable()
                            and os.getenv("FLEXIE_TTS_MODE", "neural").lower() != "sapi"):
                        result = self._speak_kokoro_tracked(text)
                    if result == SpeakResult.FAILED and gen == self._gen:
                        result = self._speak_sapi(text)
                        if result == SpeakResult.FAILED:
                            logging.warning("TTS: all engines failed for this utterance")

                    self.is_speaking = False
                    self._speak_end_time = time.time()
                    logging.info("TTS End.")
                finally:
                    self.speech_queue.task_done()
            except queue.Empty as _e:
                logging.debug("[interface/voice.py:146] Swallowed exception: %s: %s", type(_e).__name__, _e)
                continue
            except Exception as e:
                self.is_speaking = False
                logging.error(f"Speech Worker Loop Error: {e}")
                time.sleep(1)

    def stop(self):
        """Clears the speech queue and interrupts active playback instantly."""
        logging.info("Voice: Interrupt requested. Clearing speech queue.")
        self._gen += 1            # invalidates everything queued/playing before this call
        self.interrupt_speech = True

        # Kill active subprocess immediately to stop audio playback in real-time
        proc = getattr(self, "_active_speech_proc", None)
        if proc:
            try:
                proc.terminate()
                logging.info("Voice: Successfully terminated active subprocess.")
            except Exception as e:
                logging.error(f"Failed to terminate active subprocess: {e}")

        while not self.speech_queue.empty():
            try:
                self.speech_queue.get_nowait()
                self.speech_queue.task_done()
            except queue.Empty as _e:
                logging.debug("[interface/voice.py:171] Swallowed exception: %s: %s", type(_e).__name__, _e)
                break

    def speak(self, text: str, interrupt: bool = False):
        """Queues speech after cleanup. Sentences batch into ~2-sentence chunks
        so neural playback flows naturally instead of choppy per-sentence clips."""
        if not text or self.muted:
            return

        text = prepare_speech_text(text)
        if not text:
            return

        # Suppress an identical announcement only while that same utterance is
        # still queued/being spoken (a user repeating a command after it finished
        # must be answered again).
        now = time.time()
        still_active = self.is_speaking or not self.speech_queue.empty()
        if text == self.last_spoken_text and still_active and (now - self.last_spoken_time < 4.0):
            logging.info("TTS [Repetition Suppressed]: identical text still being spoken")
            return
        self.last_spoken_text = text
        self.last_spoken_time = now

        if interrupt:
            self.stop()

        # Batch sentences: flush when the pending chunk reaches 2 sentences
        # (or 200 chars), giving natural pacing with low latency. Items carry the
        # generation current AFTER any stop() above, so the new reply survives it.
        sentences = [x.strip() for x in re.split(r'(?<=[!?])\s+|(?<=[^\d\s][.])\s+', text) if x.strip()]
        with self._buffer_lock:
            gen = self._gen
            # Nothing playing: send the first sentence on its own so Flexie starts talking at once.
            first_alone = not self.is_speaking and self.speech_queue.empty()
            for sentence in sentences:
                self._speech_buffer = (self._speech_buffer + " " + sentence).strip() if self._speech_buffer else sentence
                n_sentences = len(re.findall(r"[.!?]", self._speech_buffer))
                if first_alone or n_sentences >= 2 or len(self._speech_buffer) >= 200:
                    first_alone = False
                    self.speech_queue.put((gen, self._speech_buffer))
                    self._speech_buffer = ""
            # Flush any remainder so nothing is ever silently withheld.
            if self._speech_buffer:
                self.speech_queue.put((gen, self._speech_buffer))
                self._speech_buffer = ""

    def _resolve_mic_device(self):
        """Optional mic selection via FLEXIE_MIC_DEVICE.

        Accepts either a device index ("2") or a case-insensitive name
        substring ("steam", "realtek"). Returns None (system default) when the
        variable is unset or does not match, so behaviour is unchanged for
        everyone who does not set it.
        """
        pref = (os.getenv("FLEXIE_MIC_DEVICE") or "").strip()
        if not pref:
            return None

        try:
            names = sr.Microphone.list_microphone_names()
        except Exception as e:
            logging.warning(f"Voice: could not enumerate microphones ({e}); using system default")
            return None

        if pref.isdigit():
            idx = int(pref)
            if 0 <= idx < len(names):
                logging.info(f"Voice: FLEXIE_MIC_DEVICE={idx} -> [{idx}] {names[idx]}")
                return idx
            logging.warning(f"Voice: FLEXIE_MIC_DEVICE={idx} out of range (0-{len(names) - 1}); using system default")
            return None

        for idx, name in enumerate(names):
            if pref.lower() in (name or "").lower():
                logging.info(f"Voice: FLEXIE_MIC_DEVICE='{pref}' -> [{idx}] {name}")
                return idx

        logging.warning(f"Voice: FLEXIE_MIC_DEVICE='{pref}' matched no input device; using system default")
        return None

    def _open_mic_stream(self, device_index=None):
        """Open (and keep open) the persistent mic stream.

        Prefers a 16 kHz stream because that is what Google ASR expects and the
        only rate family webrtcvad can consume (8/16/32/48 kHz). Falls back to
        the hardware's own default rate when the device refuses 16 kHz, so a
        device that only exposes 44.1 kHz still works (just without webrtcvad).

        Returns (mic, sample_rate). Raises if no stream could be opened.
        """
        if device_index is None:
            device_index = self._resolve_mic_device()

        last_err = None
        for rate in (VAD_MIC_SAMPLE_RATE, None):
            mic = None
            try:
                if rate:
                    mic = sr.Microphone(device_index=device_index, sample_rate=rate)
                else:
                    # None -> speech_recognition uses the hardware default rate.
                    mic = sr.Microphone(device_index=device_index)
                self._mic_context = mic.__enter__()
                return mic, mic.SAMPLE_RATE
            except Exception as e:
                last_err = e
                logging.warning(f"Voice: mic open at {rate or 'device-default'} Hz failed: {e}")
                if mic is not None:
                    try:
                        mic.__exit__(None, None, None)
                    except Exception as _e:
                        logging.debug("[interface/voice.py] Swallowed exception during mic rollback: %s: %s",
                                      type(_e).__name__, _e)

        self._mic_context = None
        raise RuntimeError(f"could not open microphone stream: {last_err}")

    def _get_adaptive_mode(self, timeout=None, phrase_time_limit=None) -> str:
        """Dynamically infers the best listening mode (fast, normal, conversation) based on interaction context."""
        # "fast" is reserved for short yes/no replies (timeout<=3). Anything
        # longer gets a tolerant mode so Flexie never cuts off a partial command.
        if timeout is not None and timeout <= 3:
            return "fast"

        last_length = getattr(self, "_last_transcript_len", 0)
        if last_length > 6:
            return "conversation"

        return "normal"

    def _ui_ports(self):
        ports, ts = self._ui_ports_cache
        now = time.monotonic()
        if now - ts > 5.0:
            try:
                from utils.udp_auth import ui_ports
                ports = ui_ports()
            except Exception as _e:
                logging.debug("[interface/voice.py] ui_ports failed: %s: %s", type(_e).__name__, _e)
                ports = [Config.UDP_PORT_UI]
            self._ui_ports_cache = (ports, now)
        return ports

    def send_to_ui(self, tag: str, value: str):
        """Send a signed update to every registered UI port over ONE reused socket."""
        try:
            from utils.udp_auth import pack
            payload = pack(f"{tag}:{value}").encode("utf-8")
            with self._udp_lock:
                if VoiceInterface._udp_sock is None:
                    VoiceInterface._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                for port in self._ui_ports():
                    VoiceInterface._udp_sock.sendto(payload, ("127.0.0.1", port))
        except Exception as _e:
            logging.debug("[interface/voice.py:send_to_ui] %s: %s", type(_e).__name__, _e)

    def listen_adaptive(self, mode="normal", timeout=None) -> str:
        """Adaptive real-time listening featuring persistent mic streaming, RMS VAD, and echo-safe endpoints."""
        start_time = time.time()

        # Startup mic init/calibration runs in the background: wait (bounded) for it.
        ready = self._mic_ready
        if ready is not None and not ready.is_set():
            ready.wait(10.0)

        # Ensure lazy instantiation of persistent stream context if needed
        if not hasattr(self, '_mic') or self._mic is None:
            try:
                self._mic, self._mic_sample_rate = self._open_mic_stream()
            except Exception as e:
                logging.error(f"VAD Persistent Mic stream lazy init failed: {e}")
                return ""
        if not getattr(self, '_mic_context', None):
            try:
                self._mic_context = self._mic.__enter__()
            except Exception as e:
                logging.error(f"VAD Persistent Mic stream lazy init failed: {e}")
                return ""

        # 1. Target speech timeouts. Generous intra-phrase pauses so commands
        # are never finalized mid-sentence (user keeps talking after a short pause).
        if mode == "fast":
            silence_timeout = 0.4   # was 0.7 — short yes/no replies
        elif mode == "conversation":
            silence_timeout = 1.0   # was 1.2 — longer commands tolerate thinking pauses
        else:
            silence_timeout = 0.6   # was 0.9 — normal commands

        logging.info(
            f"VAD [Listening]: Mode={mode.upper()}, SilenceTimeout={silence_timeout}s, "
            f"EnergyFloor={VAD_MIN_ENERGY:.0f} (raw RMS)"
        )

        try:
            source = self._mic
            stream = source.stream
            sample_rate = source.SAMPLE_RATE
            sample_width = source.SAMPLE_WIDTH

            # 30 ms frames: valid for webrtcvad (it rejects anything else) and
            # short enough to keep barge-in latency low.
            chunk_size = max(1, int(sample_rate * (VAD_FRAME_MS / 1000.0)))
            chunk_seconds = chunk_size / float(sample_rate)

            # Setup recognizer parameters
            self.recognizer.pause_threshold = silence_timeout
            self.recognizer.phrase_threshold = 0.3
            self.recognizer.non_speaking_duration = 0.5

            # Ambient floor in RAW 16-bit RMS units — the same scale as
            # recognizer.energy_threshold, so the two are always comparable.
            # Persist across calls: seeding from energy_threshold every call resets
            # the adapted-down floor (e.g. 82) back to calibration (e.g. 164),
            # spiking the threshold to ~246 when the next utterance comes quickly.
            _saved = getattr(self, '_noise_floor_persist', None)
            if _saved is not None and VAD_MIN_ENERGY * 0.25 <= _saved <= VAD_MIN_ENERGY * 8:
                noise_floor = _saved
            else:
                noise_floor = max(float(self.recognizer.energy_threshold), VAD_MIN_ENERGY)

            # webrtcvad only understands 8/16/32/48 kHz streams. It is used as an
            # additional (OR) onset signal: measured on this hardware it stays
            # silent on real room ambience but still catches quiet speech that
            # sits below the energy floor.
            webrtc_vad = getattr(self, '_webrtc_vad', None)
            if webrtc_vad is None and sample_rate in (8000, 16000, 32000, 48000):
                try:
                    import webrtcvad
                    webrtc_vad = webrtcvad.Vad(2)
                    self._webrtc_vad = webrtc_vad
                except Exception as e:
                    logging.debug(f"VAD: webrtcvad unavailable ({e}); energy gate only")
            elif webrtc_vad is None:
                logging.info(f"VAD: stream is {sample_rate} Hz — webrtcvad needs 8/16/32/48 kHz, using energy gate only")

            audio_buffer = bytearray()
            speech_started = False
            silence_start_time = None
            active_speech_duration = 0.0
            onset_run = 0
            last_partial_time = time.time()
            max_rms_seen = 0.0
            max_peak_seen = 0
            pre_roll_bytes = int(sample_rate * sample_width * VAD_PRE_ROLL_SECONDS)
            max_buffer_bytes = int(sample_rate * sample_width * 20.0)

            # Timeout for starting to speak (7.0 seconds total wait window)
            max_wait_time = max(0.1, float(timeout)) if timeout is not None else Config.VOICE_LISTEN_TIMEOUT
            wait_elapsed = 0.0
            err_count = 0

            logging.info("VAD: Reading persistent hardware audio stream...")
            self.send_to_ui("STATE", "LISTENING")

            while True:
                # Add tiny CPU sleep balance (stream.read is already blocking)
                time.sleep(0.01)

                try:
                    raw_chunk = stream.read(chunk_size)

                    # Mute VAD while speaking OR for 0.4s after speech ends (mic echo tail)
                    _post_speak_mute = (
                        time.time() - getattr(self, '_speak_end_time', 0) < 0.4
                    )
                    _barge_listen = (getattr(self, 'barge_in_enabled', False) and not _post_speak_mute
                                     and getattr(self, 'is_speaking', False))
                    if (getattr(self, 'is_speaking', False) or _post_speak_mute) and not _barge_listen:
                        # Hard mute: prevent feedback loop - but with timeout to avoid stuck mute.
                        # The guard is deliberately generous (30s): real TTS replies can take
                        # 10-25s, and force-unmuting mid-reply makes the AI hear itself.
                        if (not _post_speak_mute and
                                time.time() - getattr(self, '_speak_start_time', 0) > VAD_STUCK_MUTE_SECONDS):
                            logging.warning(
                                f"VAD: is_speaking stuck >{VAD_STUCK_MUTE_SECONDS:.0f}s, forcing unmute"
                            )
                            self.is_speaking = False
                        else:
                            # Stay deaf while the assistant talks (no self-trigger),
                            # and drop any partial utterance state from before.
                            audio_buffer.clear()
                            speech_started = False
                            silence_start_time = None
                            active_speech_duration = 0.0
                            onset_run = 0
                            wait_elapsed = 0.0
                            continue

                    audio_buffer.extend(raw_chunk)

                    count = len(raw_chunk) // 2
                    if count == 0:
                        continue

                    # RAW int16 RMS (audioop.rms) — identical units to
                    # recognizer.energy_threshold. Do NOT rescale: comparing a
                    # rescaled value against an unscaled threshold is what made
                    # every utterance look like silence.
                    rms, peak = _frame_rms_peak(raw_chunk, count)
                    if speech_started and time.time() - getattr(self, "_level_sent", 0.0) > 0.14:
                        # mic level for the popup's waveform, only while the user is talking (~7 per second)
                        self._level_sent = time.time()
                        self.send_to_ui("LEVEL", str(min(100, int(rms / 25))))
                    if rms > max_rms_seen:
                        max_rms_seen = rms
                    if peak > max_peak_seen:
                        max_peak_seen = peak

                    # Optional webrtcvad: needs valid 10/20/30 ms frames at 8/16/32/48 kHz
                    is_webrtc_speech = False
                    if webrtc_vad is not None:
                        try:
                            is_webrtc_speech = webrtc_vad.is_speech(raw_chunk, sample_rate)
                        except Exception as _e:
                            logging.debug("[interface/voice.py] webrtcvad frame rejected: %s: %s", type(_e).__name__, _e)
                            webrtc_vad = None
                            self._webrtc_vad = None

                    # Adapt ambient noise floor during silent gaps (and only when AI is NOT speaking)
                    if not speech_started and not self.is_speaking:
                        noise_floor = (noise_floor * 0.95) + (rms * 0.05)
                        noise_floor = max(noise_floor, VAD_MIN_ENERGY * 0.25)
                        self._noise_floor_persist = noise_floor  # carry adapted value into next call

                    # 3. Echo-Proof Barge-In & Self-Trigger Prevention
                    # Threshold is "a bit above the measured room ambience", but never
                    # below VAD_MIN_ENERGY (~ -47 dBFS) so a silent room still needs
                    # real speech to trigger.
                    vad_threshold = max(noise_floor * VAD_ENERGY_RATIO, VAD_MIN_ENERGY)

                    is_active_speech = rms > vad_threshold
                    # Boost with webrtcvad if available (catches quiet/soft speech)
                    if is_webrtc_speech:
                        is_active_speech = True

                    if is_active_speech:
                        active_speech_duration += chunk_seconds
                        silence_start_time = None

                        if not speech_started:
                            # Require a short run of level so a single click,
                            # key tap or mic pop never opens an utterance.
                            onset_run += 1
                            if onset_run < VAD_MIN_ONSET_FRAMES:
                                continue
                            speech_started = True
                            if len(audio_buffer) > pre_roll_bytes:
                                del audio_buffer[:-pre_roll_bytes]
                            logging.info(f"VAD [Speech Started]: Energy={rms:.1f} (peak {peak}) vs Threshold={vad_threshold:.1f}. Buffering active.")

                        # Dynamic partial recognition in background thread to achieve streaming feel
                        buf_len = len(audio_buffer)
                        # FLEXIE_STT=local: no Google partials either (audio never leaves the machine).
                        if (buf_len > (sample_rate * sample_width * 1.8) and (time.time() - last_partial_time > 1.5)
                                and not self._asr_inflight and not offline_speech.stt_local_only()):
                            last_partial_time = time.time()
                            self._asr_inflight = True
                            def run_partial_asr(buf_slice, rate=sample_rate, width=sample_width):
                                try:
                                    partial_audio = sr.AudioData(buf_slice, rate, width)
                                    with self._asr_lock:
                                        partial_text = self.recognizer.recognize_google(partial_audio, language=self.lang).lower().strip()
                                    if partial_text:
                                        logging.info(f"VAD [Partial ASR]: \"{partial_text}...\"")
                                        self._last_partial_sent = partial_text
                                        self.send_to_ui("PARTIAL", partial_text + "...")
                                except Exception as _e:
                                    logging.debug("[interface/voice.py] partial ASR failed: %s: %s", type(_e).__name__, _e)
                                finally:
                                    self._asr_inflight = False
                            # Only the last ~5 s: partials need the tail, not the whole utterance.
                            tail = bytes(audio_buffer[-int(sample_rate * sample_width * 5.0):])
                            threading.Thread(target=run_partial_asr, args=(tail,), daemon=True).start()
                        elif self._last_partial_sent != "Listening...":
                            # Throttled: announce "Listening..." on state change only.
                            self._last_partial_sent = "Listening..."
                            self.send_to_ui("PARTIAL", "Listening...")
                    else:
                        onset_run = 0
                        if speech_started:
                            if silence_start_time is None:
                                silence_start_time = time.time()
                            else:
                                elapsed_silence = time.time() - silence_start_time

                                # Base tolerance from mode, scaled up for sustained speech:
                                # a longer command means the user tends to pause mid-thought
                                # (e.g. "open chrome and ... open notepad"). Endpoint only
                                # fires after a genuinely long gap so we never cut them off.
                                current_timeout = silence_timeout
                                if active_speech_duration > 1.5:
                                    current_timeout = max(current_timeout, 1.1)

                                if elapsed_silence >= current_timeout:
                                    logging.info(f"VAD [Speech Ended]: Paused {elapsed_silence:.1f}s >= {current_timeout:.1f}s. Finalizing.")
                                    break
                        else:
                            wait_elapsed += chunk_seconds
                            if wait_elapsed >= max_wait_time:
                                logging.info(
                                    "VAD [Timeout]: No human voice detected. "
                                    f"(loudest frame: rms={max_rms_seen:.1f}, peak={max_peak_seen}, "
                                    f"threshold={vad_threshold:.1f}, mic={sample_rate}Hz)"
                                )
                                return ""

                        # Safety loop cap — generous so longer commands are never truncated
                        # mid-word. Endpoint detection already handles finishing.
                        if len(audio_buffer) >= max_buffer_bytes:
                            logging.info("VAD [Safety Cap]: Utterance cap reached.")
                            break

                except Exception as stream_err:
                    err_count += 1
                    wait_elapsed += 0.2 + chunk_seconds              # failed reads count against the timeout too
                    logging.warning(f"VAD persistent stream read error ({err_count}): {stream_err}")
                    if not speech_started and wait_elapsed >= max_wait_time:
                        logging.error("VAD: microphone keeps failing; giving up on this listen.")
                        return ""
                    if err_count >= 5:
                        logging.error("VAD: Serial stream read failures detected. Re-instantiating mic stream context...")
                        try:
                            if hasattr(self, '_mic_context') and self._mic_context:
                                try:
                                    self._mic.__exit__(None, None, None)
                                except Exception as _e:
                                    logging.debug("[interface/voice.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
                            self._mic, self._mic_sample_rate = self._open_mic_stream()
                            stream = self._mic.stream
                            sample_rate = self._mic.SAMPLE_RATE
                            sample_width = self._mic.SAMPLE_WIDTH
                            chunk_size = max(1, int(sample_rate * (VAD_FRAME_MS / 1000.0)))
                            chunk_seconds = chunk_size / float(sample_rate)
                            logging.info(f"VAD: Mic stream context re-instantiated successfully @ {sample_rate} Hz.")
                        except Exception as re_err:
                            logging.error(f"VAD: Re-instantiation of mic context failed: {re_err}")
                        err_count = 0
                    time.sleep(0.2)

            if len(audio_buffer) == 0:
                return ""

            # Reject click-like blips: nothing that short can be a command, and
            # shipping it to ASR only yields junk transcripts.
            if active_speech_duration < VAD_MIN_UTTERANCE_SECONDS:
                logging.info(
                    f"VAD [Rejected]: only {active_speech_duration:.2f}s of speech "
                    f"(< {VAD_MIN_UTTERANCE_SECONDS:.2f}s) — ignoring blip."
                )
                return ""

            elapsed_latency = time.time() - start_time

            local_stt = offline_speech.stt_local_only()
            logging.info(f"VAD [Timing]: Total buffer capture time: {elapsed_latency:.2f}s. "
                         + ("Invoking local ASR (FLEXIE_STT=local)." if local_stt else "Invoking Google ASR."))
            self.send_to_ui("STATE", "THINKING")

            # ASR recognition call
            audio_data = sr.AudioData(bytes(audio_buffer), sample_rate, sample_width)

            recognized_text = ""
            if not local_stt:
                # Rate-limit guard: don't hammer Google more than once per second
                now = time.time()
                last_asr = getattr(self, "_last_asr_ts", 0)
                if now - last_asr < 1.0:
                    time.sleep(1.0 - (now - last_asr))
                self._last_asr_ts = time.time()

            self.recognizer.operation_timeout = 8   # bound the Google call; lock is released by `with`
            if local_stt:
                # "Never send audio to Google": on-device tiers only (faster-whisper first).
                recognized_text = self._recognize_offline(audio_data, bytes(audio_buffer), sample_rate)
            elif is_online():
                try:
                    with self._asr_lock:
                        text = self.recognizer.recognize_google(audio_data, language=self.lang)
                    recognized_text = text.lower().strip()
                    logging.info(f"VAD [Recognized Online]: \"{recognized_text}\"")
                    self._asr_fail_count = 0  # reset failure streak
                except Exception as online_err:
                    clip_s = len(audio_buffer) / float(sample_rate * sample_width)
                    if isinstance(online_err, sr.UnknownValueError) and clip_s > OFFLINE_RETRY_MAX_SECONDS:
                        # Google heard sound but no words in a long clip: TV / room talk. Re-running it through the
                        # offline model cost 17-28 s per clip on a busy CPU and only ever produced noise.
                        logging.info(f"Online ASR: no words in {clip_s:.1f}s of audio (background noise), skipping offline retry")
                    else:
                        logging.warning(f"Online ASR failed ({type(online_err).__name__}), trying offline: {online_err}")
                        recognized_text = self._recognize_offline(audio_data, bytes(audio_buffer), sample_rate)
            else:
                logging.info("System is offline. Initiating offline ASR pipeline...")
                recognized_text = self._recognize_offline(audio_data, bytes(audio_buffer), sample_rate)

            # Consecutive failure feedback — speak so user knows something's wrong
            if not recognized_text:
                self._asr_fail_count = getattr(self, "_asr_fail_count", 0) + 1
                if self._asr_fail_count == 3 and not self.muted:
                    self._speak_sapi("Sorry, I'm having trouble hearing you. Please speak clearly.")
                elif self._asr_fail_count >= 6 and not self.muted:
                    self._speak_sapi("Could you repeat that?")
                    self._asr_fail_count = 0
            else:
                self._asr_fail_count = 0

            # Media is playing: still listen (the old behaviour dropped every word), but only accept speech that
            # is addressed to Flexie or is a short control command. Song lyrics are discarded.
            # Barge-in (FLEXIE_VOICE_BARGE_IN=1): the mic stays open while Flexie talks. Without echo cancellation the
            # mic also hears Flexie, so during speech only a short stop phrase that is not in the sentence being spoken
            # is accepted; everything else heard then is discarded (it is most likely Flexie's own voice).
            _queue = getattr(self, "speech_queue", None)
            if recognized_text and getattr(self, "barge_in_enabled", False) and (
                    getattr(self, "is_speaking", False) or (_queue is not None and not _queue.empty())):
                if is_barge_in_phrase(recognized_text, getattr(self, "_speaking_text", "")):
                    logging.info(f"VAD [Barge-in]: '{recognized_text}' interrupts speech")
                    self.stop()
                    self.send_to_ui("PARTIAL", recognized_text)
                    return recognized_text
                logging.info(f"VAD [Barge-in]: ignoring '{recognized_text}' heard while speaking")
                self.send_to_ui("STATE", "IDLE")
                return ""
            if recognized_text and getattr(self, "suppress_asr", False) and not self._is_command_while_media(recognized_text):
                logging.info(f"VAD [Media filter]: ignoring '{recognized_text}' (not addressed to Flexie)")
                self.send_to_ui("STATE", "IDLE")
                return ""

            self.send_to_ui("PARTIAL", recognized_text)
            return recognized_text

        except Exception as mic_error:
            logging.error(f"VAD persistent mic loop failed: {mic_error}")
            return ""

    _MEDIA_CMD = re.compile(
        r"^(?:please\s+)?(?:stop|pause|resume|continue|play|next|previous|skip|volume|mute|unmute|louder|quieter|"
        r"turn\s+(?:it\s+)?(?:up|down|off)|set\s+(?:the\s+)?volume|set\s+to|close|what(?:'s|\s+is)?\s+(?:this|the)\s+song|"
        r"open|search|call|send|tell|go\s+to|show|cancel|yes|no)\b")

    @staticmethod
    def _is_command_while_media(text: str) -> bool:
        t = (text or "").lower().strip()
        if re.search(r"\b(?:flexie|flexi|flexy|flex)\b", t):
            return True
        return len(t.split()) <= 7 and bool(VoiceInterface._MEDIA_CMD.match(t))

    def _init_vosk(self):
        """Lazy loader for Vosk offline speech recognition engine."""
        if getattr(self, "_vosk_init_done", False):
            return
        self._vosk_init_done = True
        try:
            import os

            import vosk

            user_home = os.path.expanduser("~")
            model_dir = os.path.join(user_home, ".cache", "vosk")
            model_path = os.path.join(model_dir, "vosk-model-small-en-us-0.15")

            if not os.path.exists(model_path):
                logging.info("Vosk offline model not found locally.")
                return

            self.vosk_model = vosk.Model(model_path)
            logging.info("Vosk offline model successfully initialized.")
        except Exception as e:
            logging.warning(f"Vosk init skipped: {e}")

    def _recognize_offline(self, audio_data, raw_bytes, sample_rate) -> str:
        """Handles offline speech recognition with multi-layered fallbacks."""
        # Tier -1: faster-whisper (CTranslate2) straight from the PCM buffer: no temp wav, no ffmpeg.
        # Returns "" when not installed / not loadable / failed, so the tiers below still run.
        try:
            text = offline_speech.transcribe_pcm(raw_bytes, sample_rate)
            if text and len(text) > 1:
                logging.info(f"VAD [Offline faster-whisper]: \"{text}\"")
                return text
        except Exception as e:
            logging.warning(f"faster-whisper offline ASR failed: {e}")
        if offline_speech.whisper_ready():
            # faster-whisper is working and heard no words (noise / TV). The older tiers below cannot do better, and
            # the next one imports PyTorch: about +370 MB of memory and a ~19 s freeze, every time it was reached.
            return ""

        # Fallback Tier 0: Whisper (only when faster-whisper is not installed or could not load)
        if getattr(self, "_whisper_available", True):
            try:
                import os as _os
                import tempfile
                import wave

                import whisper as _whisper
                if not getattr(self, "_whisper_model", None):
                    self._whisper_model = _whisper.load_model("tiny.en")  # ~40MB, loads once
                # Write raw_bytes to a temp wav file for Whisper
                fd, wav_path = tempfile.mkstemp(suffix=".wav")
                _os.close(fd)
                try:
                    with wave.open(wav_path, "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)  # 16-bit
                        wf.setframerate(sample_rate)
                        wf.writeframes(raw_bytes)
                    result = self._whisper_model.transcribe(wav_path, language="en", fp16=False)
                    text = result.get("text", "").strip().lower()
                    if text and len(text) > 1:
                        logging.info(f"VAD [Offline Whisper]: \"{text}\"")
                        return text
                finally:
                    if _os.path.exists(wav_path):
                        try:
                            _os.unlink(wav_path)
                        except OSError as _e:
                            logging.debug("[interface/voice.py:889] Swallowed exception: %s: %s", type(_e).__name__, _e)
            except ImportError:
                self._whisper_available = False
                logging.debug("Whisper not installed; disabling tier 0 offline ASR")
            except FileNotFoundError as e:
                self._whisper_available = False
                logging.info(f"ffmpeg not found; caching Whisper as unavailable: {e}")
            except Exception as e:
                logging.warning(f"Whisper offline ASR failed: {e}")

        # Fallback Tier 1: Vosk (High quality local ASR)
        try:
            self._init_vosk()
            if getattr(self, "vosk_model", None):
                import json

                from vosk import KaldiRecognizer
                rec = KaldiRecognizer(self.vosk_model, sample_rate)
                rec.AcceptWaveform(raw_bytes)
                res = json.loads(rec.Result())
                text = res.get("text", "").lower().strip()
                if text:
                    logging.info(f"VAD [Offline Vosk]: \"{text}\"")
                    return text
        except Exception as e:
            logging.debug(f"Vosk offline ASR failed: {e}")

        # Fallback Tier 2: PocketSphinx
        try:
            text = self.recognizer.recognize_sphinx(audio_data, language="en-US")
            cleaned = text.lower().strip()
            if cleaned:
                logging.info(f"VAD [Offline Sphinx]: \"{cleaned}\"")
                return cleaned
        except Exception as e:
            logging.debug(f"Sphinx offline ASR failed: {e}")

        logging.warning("Offline decoders failed to resolve human speech.")
        return ""

    def listen(self, timeout=None, phrase_time_limit=None) -> str:
        """Listens for speech with dynamic VAD, yielding fully sanitized transcripts."""
        mode = self._get_adaptive_mode(timeout, phrase_time_limit)
        try:
            recognized_text = self.listen_adaptive(mode=mode, timeout=timeout)

            # 7. Transcript Sanitization & Noise Token Filtering
            # NOTE: "yes"/"no"/"okay" are deliberately NOT in this list — they are
            # meaningful confirmation replies, and voice.confirm() depends on
            # hearing "yes" pass through listen().
            cleaned_text = recognized_text.strip().lower()
            if cleaned_text in ["user", "null", "dhanush"]:
                logging.info(f"VAD [Sanitizer]: Discarded static/noise token: '{recognized_text}'")
                return ""

            self._last_transcript_len = len(cleaned_text.split())
            return recognized_text
        except sr.UnknownValueError as _e:
            logging.debug("[interface/voice.py:501] Swallowed exception: %s: %s", type(_e).__name__, _e)
            return ""
        except sr.RequestError:
            logging.error("Google Speech service offline.")
            return "[error_offline]"
        except Exception as e:
            logging.error(f"Voice interface listen error: {e}")
            return ""

    def confirm(self, question: str) -> bool:
        self.speak(question)
        time.sleep(0.2)
        deadline = time.monotonic() + 20.0
        worker = getattr(self, "speech_thread", None)
        while not self.speech_queue.empty() or self.is_speaking:
            if time.monotonic() > deadline or (worker is not None and not worker.is_alive()):
                logging.warning("Voice.confirm: speech worker stalled/died; not waiting any longer")
                self.is_speaking = False
                break
            time.sleep(0.1)
        ans = self.listen(timeout=6)
        if not ans:
            return False
        clean = ans.strip().lower()
        try:
            from core.danger_gate import DangerGate
            gate = DangerGate()
            if gate.is_cancellation(clean):
                return False
            if gate.is_confirmation(clean):
                return True
        except Exception as _e:
            logging.debug("[interface/voice.py:973] Swallowed exception: %s: %s", type(_e).__name__, _e)
        # Fail closed: no fuzzy keyword match once the strict gate has declined.
        return False
