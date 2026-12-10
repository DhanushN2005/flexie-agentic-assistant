# Offline voice

Flexie can listen and speak without the internet. Code: `interface/offline_speech.py`, wired into
`interface/voice.py`.

## Speech-to-text tiers

| When | Order |
|---|---|
| Online (default) | Google -> (on failure) offline chain |
| Offline, or `FLEXIE_STT=local` | faster-whisper -> openai-whisper tiny.en -> Vosk -> PocketSphinx |

faster-whisper reads the raw 16-bit microphone buffer as a float32 array: no temp WAV file and no ffmpeg.
It uses `vad_filter=True`, English, and `beam_size=1`. It tries CUDA first. If CUDA fails, for example
because `cublas64_12.dll` is missing, it switches to CPU int8. Each transcription writes a `VAD [Timing]: faster-whisper ...` line to the log.

## Text-to-speech tiers

edge-tts (online) -> Kokoro (offline neural, only if installed) -> Windows SAPI. With `FLEXIE_TTS=local`, Kokoro
goes first. Kokoro plays through the same pygame path as edge-tts, so stop and barge-in work the same way. If Kokoro
is not installed, the chain is the same as before.

## Switches

| Variable | Default | Meaning |
|---|---|---|
| `FLEXIE_STT` | (unset) | `local` sends no audio to Google, not even live partials. The model loads in the background at startup. |
| `FLEXIE_WHISPER_MODEL` | `base.en` | faster-whisper model name (`tiny.en`, `small.en`, ...) or a local model folder |
| `FLEXIE_WHISPER_DEVICE` | `auto` | `auto`, `cpu` or `cuda` |
| `FLEXIE_TTS` | (unset) | `local` makes Kokoro the voice even when online |
| `FLEXIE_KOKORO_MODEL` | `data_file("kokoro-v1.0.onnx")` | path to the Kokoro ONNX model |
| `FLEXIE_KOKORO_VOICES` | `data_file("voices-v1.0.bin")` | path to the Kokoro voices file |
| `FLEXIE_KOKORO_VOICE` | `bm_george` | Kokoro voice id (`b*` voices use British English) |

`FLEXIE_TTS_MODE=sapi` still means robotic SAPI only, unless `FLEXIE_TTS=local` is also set.

## Install

    pip install faster-whisper
    pip install kokoro-onnx
    # put these two files in the project root (or FLEXIE_DATA_DIR), or point the env vars at them:
    # https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
    # https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin

The whisper model downloads into the Hugging Face cache the first time it is used, and that needs internet.
`python -m core.doctor` shows the "Offline speech-to-text" and "Offline voice" checks.
