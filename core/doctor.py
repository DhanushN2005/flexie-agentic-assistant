"""``flexie doctor``: fast, fail-soft health checks for a Flexie install.

    python -m core.doctor            # pretty report, exit code 1 when any check FAILS
    python -m core.doctor --json     # machine-readable

API:  ``run_checks() -> list[Check]`` and ``summary_text(checks=None) -> str`` (one or two spoken sentences).

Every check is read-only: no installs, no downloads, no network call longer than 3 seconds, and API key VALUES are
never read into the report (only "present" / "missing"). A check that crashes or hangs becomes a "warn", never a
traceback. Each check is a small named result (ok / warn / fail); they run in parallel and are
rendered as a table.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FutTimeout
from dataclasses import asdict, dataclass

from utils.paths import PROJECT_ROOT, data_dir

OK, WARN, FAIL = "ok", "warn", "fail"
CHECK_TIMEOUT = 3.0          # seconds a single check may take before it is reported as "timed out"


@dataclass
class Check:
    name: str
    status: str              # ok | warn | fail
    detail: str = ""
    fix: str = ""            # a short hint, empty when nothing needs doing


# ---------------------------------------------------------------------------------------------- individual checks
def check_python() -> Check:
    vi = sys.version_info
    ver = f"{vi.major}.{vi.minor}.{vi.micro}"
    if (vi.major, vi.minor) >= (3, 10):
        return Check("Python", OK, ver)
    return Check("Python", FAIL, f"{ver} is too old", "Install Python 3.10 or newer.")


# (import name, pip name, required). Picked from requirements.txt: what Flexie cannot start or listen without is
# required; voice/UI extras that have a fallback are optional.
PACKAGES: list[tuple[str, str, bool]] = [
    ("PyQt6", "PyQt6", True),
    ("speech_recognition", "SpeechRecognition", True),
    ("pyaudio", "PyAudio", True),
    ("requests", "requests", True),
    ("dotenv", "python-dotenv", True),
    ("psutil", "psutil", True),
    ("websockets", "websockets", True),
    ("playwright", "playwright", True),
    ("edge_tts", "edge-tts", False),
    ("pyttsx3", "pyttsx3", False),
    ("webrtcvad", "webrtcvad-wheels", False),
    ("vosk", "vosk", False),
    ("pygame", "pygame", False),
    ("groq", "groq", False),
    ("google.genai", "google-genai", False),
    ("chromadb", "chromadb", False),
]


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001  (a broken parent package raises instead of returning None)
        return False


def check_packages(find: Callable[[str], bool] = _has_module) -> Check:
    missing_req = [pip for mod, pip, req in PACKAGES if req and not find(mod)]
    missing_opt = [pip for mod, pip, req in PACKAGES if not req and not find(mod)]
    total = len(PACKAGES)
    if missing_req:
        return Check("Packages", FAIL, f"missing required: {', '.join(missing_req)}",
                     "pip install -r requirements.txt")
    if missing_opt:
        return Check("Packages", WARN, f"{total - len(missing_opt)}/{total} present; optional missing: "
                     f"{', '.join(missing_opt)}", "pip install " + " ".join(missing_opt))
    return Check("Packages", OK, f"all {total} key packages importable")


def _playwright_browser_dirs() -> list[str]:
    roots = []
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env and env != "0":
        roots.append(env)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(os.path.join(local, "ms-playwright"))
    roots.append(os.path.join(os.path.expanduser("~"), ".cache", "ms-playwright"))
    found = []
    for r in roots:
        try:
            found += [os.path.join(r, d) for d in os.listdir(r) if d.startswith("chromium")]
        except OSError:
            continue
    return found


def _system_chrome() -> str | None:
    cands = [shutil.which("chrome"), shutil.which("google-chrome")]
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    return next((c for c in cands if c and os.path.exists(c)), None)


def check_playwright() -> Check:
    if not _has_module("playwright"):
        return Check("Playwright browser", FAIL, "playwright not installed",
                     "pip install playwright && python -m playwright install chromium")
    if _playwright_browser_dirs():
        return Check("Playwright browser", OK, "chromium installed")
    chrome = _system_chrome()
    if chrome:     # engines/browser.py launches with channel="chrome", so system Chrome is enough
        return Check("Playwright browser", WARN, "bundled chromium missing; system Chrome will be used",
                     "python -m playwright install chromium")
    return Check("Playwright browser", FAIL, "no chromium and no system Chrome",
                 "python -m playwright install chromium")


def check_microphone() -> Check:
    try:
        import pyaudio  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return Check("Microphone", FAIL, "PyAudio not installed", "pip install PyAudio")
    pa = None
    try:
        pa = pyaudio.PyAudio()
        inputs = 0
        for i in range(pa.get_device_count()):
            try:
                if int(pa.get_device_info_by_index(i).get("maxInputChannels", 0)) > 0:
                    inputs += 1
            except Exception:  # noqa: BLE001
                continue
        if inputs:
            try:
                default = pa.get_default_input_device_info().get("name", "?")
            except Exception:  # noqa: BLE001
                default = "none set"
            return Check("Microphone", OK, f"{inputs} input device(s); default: {default}")
        return Check("Microphone", FAIL, "no input device found",
                     "Plug in a microphone and allow microphone access in Windows privacy settings.")
    except Exception as e:  # noqa: BLE001
        return Check("Microphone", WARN, f"could not query audio devices ({type(e).__name__})")
    finally:
        if pa is not None:
            try:
                pa.terminate()
            except Exception:  # noqa: BLE001
                pass


def check_tts() -> Check:
    edge, sapi = _has_module("edge_tts"), _has_module("pyttsx3")
    if edge and sapi:
        return Check("Text to speech", OK, "edge-tts (neural) with pyttsx3 offline fallback")
    if edge:
        return Check("Text to speech", WARN, "edge-tts only; no offline fallback", "pip install pyttsx3")
    if sapi:
        return Check("Text to speech", WARN, "pyttsx3 only (robotic voice)", "pip install edge-tts")
    return Check("Text to speech", FAIL, "no TTS engine", "pip install edge-tts pyttsx3")


def check_offline_stt(find: Callable[[str], bool] = _has_module, cached: Callable[[], bool] | None = None,
                      device: Callable[[], str] | None = None) -> Check:
    """faster-whisper importable? model cached? which device? Never a failure: Google ASR still works online."""
    from interface import offline_speech as osp  # noqa: PLC0415  (lightweight: no heavy import at module level)
    name = "Offline speech-to-text"
    model = osp.whisper_model_name()
    if not find("faster_whisper"):
        return Check(name, WARN, "faster-whisper not installed (offline ASR falls back to Whisper/Vosk/Sphinx)",
                     "pip install faster-whisper")
    is_cached = (cached or osp.is_model_cached)()
    dev = (device or osp.detect_device)()
    local = " | FLEXIE_STT=local" if osp.stt_local_only() else ""
    if is_cached:
        return Check(name, OK, f"faster-whisper {model} cached, device {dev}{local}")
    return Check(name, WARN, f"faster-whisper {model} not cached yet (downloads on first use), device {dev}{local}",
                 "Run Flexie once online with FLEXIE_STT=local to fetch the model.")


def check_offline_voice(find: Callable[[str], bool] = _has_module,
                        files_present: Callable[[], bool] | None = None) -> Check:
    """Kokoro (kokoro-onnx + 2 model files) for an offline neural voice. Never a failure: SAPI is the fallback."""
    from interface import offline_speech as osp  # noqa: PLC0415
    name = "Offline voice"
    installed = find("kokoro_onnx")
    present = (files_present or osp.kokoro_files_present)()
    if installed and present:
        pref = " (preferred: FLEXIE_TTS=local)" if osp.tts_local_preferred() else ""
        return Check(name, OK, f"Kokoro ready, voice {osp.kokoro_voice()}{pref}")
    if installed:
        detail = "kokoro-onnx installed but model files missing"
    elif present:
        detail = "Kokoro model files found but kokoro-onnx not installed"
    else:
        detail = "Kokoro not installed (offline voice is Windows SAPI)"
    return Check(name, WARN, detail, osp.kokoro_install_hint())


API_KEY_ENVS = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY",
                "MISTRAL_API_KEY", "COHERE_API_KEY", "TOGETHER_API_KEY")


def _load_env_file() -> None:
    try:
        from dotenv import load_dotenv  # noqa: PLC0415
        load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=False)
    except Exception:  # noqa: BLE001
        pass


def check_api_keys(env: dict | None = None) -> Check:
    """Only presence is reported. Values are never copied into the result."""
    if env is None:
        _load_env_file()
        env = os.environ
    present = [k for k in API_KEY_ENVS if (env.get(k) or "").strip()]
    short = [k.replace("_API_KEY", "").title() for k in present]
    if present:
        return Check("API keys", OK, f"{len(present)} present: {', '.join(short)}")
    return Check("API keys", WARN, "no cloud LLM key set (Ollama only)",
                 "Add GROQ_API_KEY or GEMINI_API_KEY in Settings > AI Keys or .env")


_ollama_cache: dict = {}


def _ollama() -> dict:
    if "r" not in _ollama_cache:
        try:
            from utils.preflight import _probe_ollama  # noqa: PLC0415  (1.5 s timeout)
            _ollama_cache["r"] = _probe_ollama()
        except Exception as e:  # noqa: BLE001
            _ollama_cache["r"] = {"ok": False, "url": "?", "models": [], "message": str(e)}
    return _ollama_cache["r"]


def check_ollama() -> Check:
    r = _ollama()
    if not r.get("ok"):
        return Check("Ollama", WARN, f"not reachable at {r.get('url', '?')}",
                     "Start Ollama (ollama serve) for offline answers.")
    models = r.get("models") or []
    if not models:
        return Check("Ollama", WARN, "running, no models pulled", "ollama pull qwen2.5:3b")
    shown = ", ".join(models[:4]) + (f" (+{len(models) - 4})" if len(models) > 4 else "")
    return Check("Ollama", OK, f"{len(models)} model(s): {shown}")


def _switch(name: str, default: str = "off") -> str:
    return (os.environ.get(name, default) or default).strip().lower()


def check_laya(root: str | None = None) -> Check:
    """training/out/laya-flexie (training/install_models.py) and FLEXIE_LAYA (core/agent/decision.py)."""
    mode = _switch("FLEXIE_LAYA")
    mode = mode if mode in ("off", "shadow", "on") else "off"
    ckpt = os.path.join(root or PROJECT_ROOT, "training", "out", "laya-flexie")
    has_ckpt = os.path.isfile(os.path.join(ckpt, "model.safetensors")) or (
        os.path.isdir(ckpt) and any(f.endswith((".safetensors", ".bin", ".pt")) for f in os.listdir(ckpt)))
    calib = os.path.isfile(os.path.join(ckpt, "flexie_calibration.json"))
    if not has_ckpt:
        if mode == "off":
            return Check("Laya decision model", OK, "not installed (FLEXIE_LAYA=off)")
        return Check("Laya decision model", FAIL, f"FLEXIE_LAYA={mode} but no checkpoint",
                     "python -m training.install_models laya <folder>")
    if not calib:
        return Check("Laya decision model", WARN, f"weights present, no calibration (FLEXIE_LAYA={mode})",
                     "python -m training.laya_eval calibrate")
    if mode == "off":
        return Check("Laya decision model", OK, "weights + calibration present (FLEXIE_LAYA=off)")
    url = os.environ.get("FLEXIE_LAYA_URL", "http://127.0.0.1:8765").rstrip("/")
    host, port = _host_port(url, 8765)
    if _tcp_open(host, port, 0.5):
        return Check("Laya decision model", OK, f"FLEXIE_LAYA={mode}, sidecar listening at {host}:{port}")
    return Check("Laya decision model", WARN, f"FLEXIE_LAYA={mode} but sidecar not listening at {host}:{port}",
                 "Start the sidecar: python training/laya_server.py (training venv)")


def check_translator(root: str | None = None) -> Check:
    """Qwen translator: FLEXIE_TRANSLATOR + the Ollama model (core/agent/translator.py)."""
    mode = "on" if _switch("FLEXIE_TRANSLATOR") in ("1", "on", "true", "yes") else "off"
    model = (os.environ.get("FLEXIE_TRANSLATOR_MODEL", "flexie-translator") or "flexie-translator").strip()
    out = os.path.join(root or PROJECT_ROOT, "training", "out")
    local = os.path.isdir(os.path.join(out, "translator-merged"))
    o = _ollama()
    registered = any(m.split(":")[0] == model for m in (o.get("models") or []))
    if registered:
        return Check("Qwen translator", OK, f"'{model}' registered in Ollama (FLEXIE_TRANSLATOR={mode})")
    if mode == "off":
        return Check("Qwen translator", OK, f"off; merged weights {'present' if local else 'not present'}")
    if not o.get("ok"):
        return Check("Qwen translator", FAIL, "FLEXIE_TRANSLATOR=on but Ollama is not running", "ollama serve")
    return Check("Qwen translator", FAIL, f"FLEXIE_TRANSLATOR=on but '{model}' is not in Ollama",
                 "python -m training.install_models translator <adapter> --create")


def check_opencode() -> Check:
    try:
        from core.coding_agents import _resolve_opencode  # noqa: PLC0415
        path = _resolve_opencode(shutil.which)
    except Exception:  # noqa: BLE001
        path = shutil.which("opencode")
    if path:
        return Check("OpenCode", OK, path)
    if shutil.which("opencode"):
        return Check("OpenCode", WARN, "npm shim found but the real binary is missing (postinstall skipped)",
                     "npm install -g opencode-ai --foreground-scripts")
    return Check("OpenCode", WARN, "not on PATH (coding-agent delegation limited)", "npm install -g opencode-ai")


def check_disk(path: str | None = None) -> Check:
    try:
        free_gb = shutil.disk_usage(path or data_dir()).free / (1024 ** 3)
    except Exception as e:  # noqa: BLE001
        return Check("Disk space", WARN, f"could not read ({type(e).__name__})")
    if free_gb < 2:
        return Check("Disk space", FAIL, f"{free_gb:.1f} GB free", "Free at least 2 GB.")
    if free_gb < 5:
        return Check("Disk space", WARN, f"{free_gb:.1f} GB free", "Models and logs need room; free some space.")
    return Check("Disk space", OK, f"{free_gb:.0f} GB free")


def check_data_dir(path: str | None = None) -> Check:
    d = path or data_dir()
    try:
        os.makedirs(d, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".doctor_", dir=d)
        os.close(fd)
        os.remove(probe)
        return Check("Data folder", OK, f"writable: {d}")
    except Exception as e:  # noqa: BLE001
        return Check("Data folder", FAIL, f"not writable: {d} ({type(e).__name__})",
                     "Set FLEXIE_DATA_DIR to a writable folder.")


# Ports Flexie itself binds: web UI websocket/http, mobile gateway (TCP); UI/state datagrams (UDP).
TCP_PORTS = (8765, 8766, 8770)
UDP_PORTS = (9886, 9887, 9888, 9889)


def _host_port(url: str, default: int) -> tuple[str, int]:
    from urllib.parse import urlsplit  # noqa: PLC0415
    p = urlsplit(url if "://" in url else f"http://{url}")
    return p.hostname or "127.0.0.1", p.port or default


def _tcp_open(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _port_owners() -> dict[tuple[str, int], int]:
    """(proto, port) -> pid for local listeners. Empty when psutil is missing or access is denied."""
    owners: dict[tuple[str, int], int] = {}
    try:
        import psutil  # noqa: PLC0415
        for c in psutil.net_connections(kind="inet"):
            if not c.laddr or not c.pid:
                continue
            if c.type == socket.SOCK_STREAM and c.status == psutil.CONN_LISTEN:
                owners[("tcp", c.laddr.port)] = c.pid
            elif c.type == socket.SOCK_DGRAM:
                owners[("udp", c.laddr.port)] = c.pid
    except Exception:  # noqa: BLE001
        pass
    return owners


def _is_flexie_pid(pid: int) -> bool:
    if pid == os.getpid():
        return True
    try:
        import psutil  # noqa: PLC0415
        p = psutil.Process(pid)
        text = " ".join(p.cmdline() or []) + " " + (p.cwd() or "")
    except Exception:  # noqa: BLE001
        return False
    low = text.lower().replace("\\", "/")
    root = PROJECT_ROOT.lower().replace("\\", "/")
    return root in low or "flexie" in low


def _bind_free(proto: str, port: int) -> bool:
    kind = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
    s = socket.socket(socket.AF_INET, kind)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def check_ports(owners: dict | None = None, bind_free: Callable[[str, int], bool] = _bind_free,
                is_flexie: Callable[[int], bool] = _is_flexie_pid) -> Check:
    owners = _port_owners() if owners is None else owners
    ours, foreign, unknown = [], [], []
    for proto, ports in (("tcp", TCP_PORTS), ("udp", UDP_PORTS)):
        for port in ports:
            pid = owners.get((proto, port))
            if pid is not None:
                (ours if is_flexie(pid) else foreign).append(f"{port}/{proto}" + ("" if is_flexie(pid) else f" (pid {pid})"))
            elif not bind_free(proto, port):
                unknown.append(f"{port}/{proto}")
    if foreign:
        return Check("Ports", FAIL, "used by another program: " + ", ".join(foreign),
                     "Close that program or change the port (FLEXIE_MOBILE_PORT etc.).")
    if unknown:
        return Check("Ports", WARN, "in use, owner unknown: " + ", ".join(unknown),
                     "If Flexie is not running, find the owner with: netstat -ano | findstr <port>")
    if ours:
        return Check("Ports", OK, "in use by Flexie: " + ", ".join(ours))
    return Check("Ports", OK, "all free")


def check_hardware(hw: dict | None = None) -> Check:
    """GPU / VRAM / RAM / cores (core/inference/hardware.py, cached for the session)."""
    from core.inference import hardware  # noqa: PLC0415
    hw = hardware.get_hardware() if hw is None else hw
    detail = hardware.describe(hw)
    ram = float(hw.get("ram_gb") or 0)
    vram = hardware.vram_gb(hw)
    if 0 < ram < 8:
        return Check("Hardware", WARN, detail, "Under 8 GB RAM: use a 1-2B local model or the fast (cloud) profile.")
    if vram <= 0:
        return Check("Hardware", OK, detail + "; local models run on the CPU (slower)")
    return Check("Hardware", OK, detail)


def check_local_model_fit(hw: dict | None = None, installed=True, model: str | None = None) -> Check:
    """Is Config.OLLAMA_MODEL pulled, does it fit in VRAM/RAM, and is a better installed model available?"""
    from core import model_catalog as mc  # noqa: PLC0415
    if installed is True:
        o = _ollama()
        installed = None
        if o.get("ok"):
            installed = mc.installed_models()            # sizes and parameter counts (2 s timeout)
            if installed is None:
                installed = [{"name": n, "size_gb": 0.0, "params_b": 0.0, "quant": ""} for n in o.get("models") or []]
    r = mc.fit_report(model, hw=hw, installed=installed, task="tools")
    name = "Local model fit"
    fix = f"Set OLLAMA_MODEL={r['better']} (or say: switch to privacy profile)" if r.get("better") else ""
    if r["status"] == "good":
        return Check(name, OK, r["detail"])
    if r["status"] == "no_ollama":
        return Check(name, WARN, f"{r['model'] or 'no model'} configured; Ollama not reachable", "ollama serve")
    if r["status"] == "missing" and not r.get("better"):
        return Check(name, WARN, r["detail"], f"ollama pull {r['model']}" if r["model"] else "")
    return Check(name, WARN, r["detail"], fix)


CHECKS: list[tuple[str, Callable[[], Check]]] = [
    ("Python", check_python),
    ("Packages", check_packages),
    ("Playwright browser", check_playwright),
    ("Microphone", check_microphone),
    ("Text to speech", check_tts),
    ("Offline speech-to-text", check_offline_stt),
    ("Offline voice", check_offline_voice),
    ("API keys", check_api_keys),
    ("Ollama", check_ollama),
    ("Hardware", check_hardware),
    ("Local model fit", check_local_model_fit),
    ("Laya decision model", check_laya),
    ("Qwen translator", check_translator),
    ("OpenCode", check_opencode),
    ("Disk space", check_disk),
    ("Data folder", check_data_dir),
    ("Ports", check_ports),
]


def run_checks(checks: list[tuple[str, Callable[[], Check]]] | None = None,
               timeout: float = CHECK_TIMEOUT) -> list[Check]:
    """Run every check in parallel. A check that raises or exceeds ``timeout`` becomes a warn."""
    checks = CHECKS if checks is None else checks
    _ollama_cache.clear()
    pool = ThreadPoolExecutor(max_workers=max(1, len(checks)), thread_name_prefix="flexie_doctor")
    futs = [(name, pool.submit(fn)) for name, fn in checks]
    out: list[Check] = []
    import time  # noqa: PLC0415
    deadline = time.monotonic() + timeout
    for name, fut in futs:
        try:
            res = fut.result(timeout=max(0.05, deadline - time.monotonic()))
            out.append(res if isinstance(res, Check) else Check(name, WARN, "no result"))
        except _FutTimeout:
            out.append(Check(name, WARN, f"timed out after {timeout:.0f}s"))
        except Exception as e:  # noqa: BLE001
            out.append(Check(name, WARN, f"check crashed: {type(e).__name__}: {str(e)[:80]}"))
    pool.shutdown(wait=False, cancel_futures=True)
    return out


def summary_text(checks: list[Check] | None = None) -> str:
    """One or two sentences, fit for speaking."""
    checks = run_checks() if checks is None else checks
    fails = [c for c in checks if c.status == FAIL]
    warns = [c for c in checks if c.status == WARN]
    n = len(checks)
    if not fails and not warns:
        return f"All {n} checks passed. I'm working properly."
    if not fails:
        names = ", ".join(c.name for c in warns[:4])
        return (f"All {n} checks passed, with {len(warns)} warning{'s' if len(warns) != 1 else ''}: {names}. "
                "Run python -m core.doctor for details.")
    probs = "; ".join(f"{c.name}: {c.detail}" for c in fails[:3])
    more = f" Plus {len(warns)} warning{'s' if len(warns) != 1 else ''}." if warns else ""
    return f"{len(fails)} problem{'s' if len(fails) != 1 else ''}: {probs}.{more}"


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == FAIL for c in checks) else 0


def _symbols() -> dict[str, str]:
    sym = {OK: "✓", WARN: "!", FAIL: "✗"}
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        "".join(sym.values()).encode(enc)
    except (UnicodeEncodeError, LookupError):
        sym = {OK: "+", WARN: "!", FAIL: "x"}
    return sym


def format_report(checks: list[Check]) -> str:
    sym = _symbols()
    width = max((len(c.name) for c in checks), default=10)
    lines = ["Flexie doctor", ""]
    for c in checks:
        lines.append(f"  {sym.get(c.status, '?')} {c.name.ljust(width)}  {c.detail}")
        if c.fix and c.status != OK:
            lines.append(f"    {' ' * width}  fix: {c.fix}")
    lines += ["", summary_text(checks)]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    checks = run_checks()
    if "--json" in argv:
        print(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        print(format_report(checks))
    return exit_code(checks)


if __name__ == "__main__":
    sys.exit(main())
