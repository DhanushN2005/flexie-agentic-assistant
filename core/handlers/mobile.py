"""Mobile control mode: "mobile mode" / "pair my phone" / "stop mobile mode" / "mobile status".

Starts (or stops) the mobile gateway (``interface/mobile_gateway.py``) as a tracked child process and shows a fresh
one-time pairing code on the PC. Nothing here talks to a third party: the phone reaches the PC over your own Wi-Fi
using HTTPS with a certificate authority generated on this PC.

Security notes
  * The pairing code is shown on screen only. It is never spoken, and it is not saved to chat memory.
  * The gateway stream redacts pairing codes, so a phone that asks Flexie for one never sees it.
  * The gateway only accepts private-network clients, over HTTPS, and every device must pair first.
"""
from __future__ import annotations

import atexit
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time

logger = logging.getLogger("Flexie.MobileMode")

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GATEWAY_PORT = int(os.getenv("FLEXIE_MOBILE_PORT", "8770"))
API_PORT = 8768

_proc: subprocess.Popen | None = None
_lock = threading.Lock()
_cleanup_registered = False

_OFF_RE = re.compile(r"\b(?:stop|disable|turn\s+off|close|exit|quit|end|kill|shut\s*down|deactivate|switch\s+off)\b")
_STATUS_RE = re.compile(r"\b(?:status|running|is\s+it\s+on|check|connected\s+devices?|paired\s+devices?)\b")


def _alive(port: int = GATEWAY_PORT, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def gateway_alive() -> bool:
    return _alive(GATEWAY_PORT)


def gateway_python() -> str:
    """The interpreter that runs the gateway. It is a separate process, so it may use a newer Python than Flexie.

    Order: ``FLEXIE_MOBILE_PYTHON``, then ``<project>/.venv-gateway`` (see docs/SECURITY_CRYPTO.md), then Flexie's own.
    A Python built with OpenSSL 3.5+ gives the phone link hybrid post-quantum key exchange (X25519 + ML-KEM-768).
    """
    env = (os.getenv("FLEXIE_MOBILE_PYTHON") or "").strip().strip('"')
    if env and os.path.isfile(env):
        return env
    sub = os.path.join("Scripts", "python.exe") if os.name == "nt" else os.path.join("bin", "python")
    venv = os.path.join(_ROOT, ".venv-gateway", sub)
    return venv if os.path.isfile(venv) else sys.executable


def _gateway_command() -> list[str]:
    return [gateway_python(), "-m", "interface.mobile_gateway", "serve", "--lan", "--port", str(GATEWAY_PORT)]


def ensure_gateway(wait: float = 40.0) -> bool:
    """Start the gateway once (reusing a running one). True when its port answers within ``wait`` seconds."""
    global _proc, _cleanup_registered
    with _lock:
        if gateway_alive():
            return True
        if _proc is None or _proc.poll() is not None:
            env = os.environ.copy()
            if not env.get("FLEXIE_UDP_TOKEN"):
                try:
                    from utils.udp_auth import get_token
                    env["FLEXIE_UDP_TOKEN"] = get_token()
                except Exception as e:  # noqa: BLE001
                    logger.error("mobile gateway token unavailable: %s: %s", type(e).__name__, e)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                _proc = subprocess.Popen(_gateway_command(), cwd=_ROOT, env=env, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
            except OSError as e:
                logger.error("could not start the mobile gateway: %s", e)
                return False
            if not _cleanup_registered:
                atexit.register(stop_gateway)
                _cleanup_registered = True
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if gateway_alive():
            return True
        if _proc is not None and _proc.poll() is not None:
            return False                       # it exited (port taken, missing dependency...)
        time.sleep(0.2)
    return False


def stop_gateway() -> bool:
    """Stop the gateway we started, or a hand-started one (only a process listening on its port whose command
    line is our mobile_gateway module is ever terminated). True if something was stopped."""
    global _proc
    with _lock:
        proc, _proc = _proc, None
    stopped = False
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
            stopped = True
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                stopped = True
            except Exception as e:  # noqa: BLE001
                logger.debug("gateway kill failed: %s", e)
    try:
        import psutil
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != psutil.CONN_LISTEN or conn.laddr.port != GATEWAY_PORT or not conn.pid:
                continue
            try:
                p = psutil.Process(conn.pid)
                if "mobile_gateway" not in " ".join(p.cmdline()).replace("\\", "/"):
                    continue
                p.terminate()
                try:
                    p.wait(timeout=3)
                except psutil.TimeoutExpired:
                    p.kill()
                stopped = True
            except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
                logger.debug("gateway stop skipped: %s", e)
    except Exception as e:  # noqa: BLE001
        logger.debug("stop_gateway scan: %s", e)
    try:                                   # the gateway may have been killed before it could unregister its port
        from utils import udp_auth
        udp_auth.unregister_ui_port(int(os.getenv("FLEXIE_MOBILE_UI_PORT", "9889")))
    except Exception as e:  # noqa: BLE001
        logger.debug("unregister mobile ui port: %s", e)
    return stopped


def prepare_https(ips: list[str]) -> dict | None:
    """Make sure a certificate covering ``ips`` exists. Returns the generate_certs() info when one was (re)made."""
    from interface import mobile_gateway as mg
    if mg.cert_covers(ips):
        return None
    return mg.generate_certs(ips=ips)


def _open_folder(path: str) -> None:
    try:
        if os.name == "nt":
            os.startfile(path)  # noqa: S606 - opens a folder the user needs to copy ca.crt from
    except Exception as e:  # noqa: BLE001
        logger.debug("open folder failed: %s", e)


def handle_mobile_mode(orch, c: str) -> bool:
    """Entry point for the ``mobile_mode`` intent."""
    cmd = (c or "").lower()
    try:
        if _OFF_RE.search(cmd):
            if stop_gateway():
                orch.speak("Mobile mode is off. Phones can no longer reach me. Say 'mobile mode' to turn it back on.")
            else:
                orch.speak("Mobile mode isn't running.")
            return True
        if getattr(sys, "frozen", False):
            orch.speak("Mobile mode isn't available in the packaged app yet. Run Flexie from source to use it.")
            return True
        if _STATUS_RE.search(cmd) and not re.search(r"\b(?:start|enable|turn\s+on|activate|pair|connect|new)\b", cmd):
            return _status(orch)

        from interface import mobile_gateway as mg
        ips = mg.lan_ips()
        if not ips:
            orch.speak("I can't find your Wi-Fi address. Connect this PC to your Wi-Fi and try again.")
            return True

        first_time_notes = ""
        made = prepare_https(ips)
        if made and made["ca_created"]:
            _open_folder(os.path.dirname(made["ca_crt"]))
            first_time_notes = (
                "\n\nFirst time only: I made a private security certificate for your phone. Copy ca.crt from the folder "
                f"I just opened ({os.path.dirname(made['ca_crt'])}) to your phone by cable or Bluetooth, then install it: "
                "Settings > Security & privacy > More security > Encryption & credentials > Install a certificate > "
                "CA certificate. Allow Python on PRIVATE networks if Windows asks. Only use this on your own Wi-Fi.")

        if not ensure_gateway():
            orch.speak("I couldn't start mobile mode. Check that port " + str(GATEWAY_PORT) + " is free and try again.")
            return True

        from interface.mobile_gateway import DeviceStore
        code = DeviceStore().new_pairing_code("control", 300)
        url = f"https://{ips[0]}:{GATEWAY_PORT}"
        api_note = "" if _alive(API_PORT) else (
            "\n\nNote: my REST API isn't running, so commands from the phone won't work until it is "
            "(start Flexie with main.py).")
        # The code goes to the screen only: not spoken, not saved to chat memory, and (unlike speak()) not written to
        # Flexie's log file. The gateway redacts pairing codes from anything it forwards to a phone.
        orch.send_to_ui("SAY", f"Mobile mode is ON.\nOn your phone (same Wi-Fi) open {url}\nPairing code: {code} "
                               f"(works once, for 5 minutes){first_time_notes}{api_note}")
        orch.speak("Mobile mode is on. The pairing code is on your screen.")
        return True
    except Exception as e:  # noqa: BLE001
        logger.exception("mobile mode failed")
        orch.speak(f"Mobile mode failed: {str(e)[:100]}")
        return True


def _status(orch) -> bool:
    if not gateway_alive():
        orch.speak("Mobile mode is off. Say 'mobile mode' to turn it on.")
        return True
    from interface.mobile_gateway import DeviceStore
    store = DeviceStore()
    devs = store.list_devices()
    names = ", ".join(f"{d['name']} ({d['role']})" for d in devs) or "none yet"
    state = " It is switched off by the panic switch." if store.is_disabled() else ""
    orch.speak(f"Mobile mode is on. Paired phones: {names}.{state} Say 'pair my phone' for a new code.")
    return True
