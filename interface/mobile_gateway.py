"""Flexie mobile gateway: an authenticated front door for a phone app.

Self-contained: no tunnel, VPN service or cloud relay. It speaks HTTPS on your own network using a certificate
authority generated on this PC (``cert`` command) that your phone trusts once.
It is a thin proxy: it never touches the orchestrator directly.

    phone ──HTTPS/WSS──► this gateway (127.0.0.1:8770) ──► Flexie REST API (127.0.0.1:8768)   commands, status, jobs
                                                      └──► signed UDP to the orchestrator        approve / reject
                              ◄── state stream (UDP 9889, registered as a UI port) ◄── orchestrator

Security model
  * Pairing: a one-time code made on the PC (CLI only) is exchanged for a long-lived, revocable device token.
    Tokens are stored hashed. Pairing attempts are rate-limited and lock out after repeated failures.
  * ``serve --lan`` listens on the local network over HTTPS only, and rejects any client whose address is not a
    private (RFC 1918 / link-local / loopback) address. The generated CA is name-constrained to private IP ranges,
    so even a stolen CA key cannot impersonate a public website.
  * There are NO admin endpoints over HTTP. Creating codes, listing/revoking devices and the panic switch are
    CLI-only, because a reverse proxy makes every request look like it came from loopback.
  * Device roles: ``control`` (may send commands and approve) or ``view`` (status and stream only).
  * Only a whitelist of state tags is forwarded to the phone (never settings, prefs or keys).
  * The phone web app (interface/mobile/) is served from ``/`` under a strict Content-Security-Policy.
  * Every request is written to ``logs/mobile_access.log`` (never the token).

CLI::

    python -m interface.mobile_gateway cert            # once: make the CA + server certificate
    python -m interface.mobile_gateway serve --lan     # HTTPS on your Wi-Fi (or: serve  -> loopback HTTP only)
    python -m interface.mobile_gateway pair [--role control|view] [--ttl 300]
    python -m interface.mobile_gateway devices | revoke <id> | revoke-all | panic on|off
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import httpx  # noqa: E402
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.middleware.trustedhost import TrustedHostMiddleware  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from utils import udp_auth  # noqa: E402

logger = logging.getLogger("flexie.mobile")

GATEWAY_HOST = "127.0.0.1"
GATEWAY_PORT = int(os.getenv("FLEXIE_MOBILE_PORT", "8770"))
UPSTREAM_API = os.getenv("FLEXIE_MOBILE_UPSTREAM", "http://127.0.0.1:8768")
ORCHESTRATOR_UDP_IN = 9887
MOBILE_UI_PORT = int(os.getenv("FLEXIE_MOBILE_UI_PORT", "9889"))   # state stream (orchestrator fans out here)
STORE_FILE = os.getenv("FLEXIE_MOBILE_STORE", os.path.join(_ROOT, ".flexie_mobile.json"))
AUDIT_LOG = os.path.join(_ROOT, "logs", "mobile_access.log")
MOBILE_DIR = os.path.join(_ROOT, "interface", "mobile")
# The phone web app (PWA). A fixed whitelist: no directory traversal is possible because paths are never joined from input.
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

CERT_DIR = os.getenv("FLEXIE_MOBILE_CERTS", os.path.join(_ROOT, ".flexie_mobile_certs"))
PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8",
    "::1/128", "fe80::/10", "fc00::/7")]

ROLES = ("control", "view")
PAIR_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O/1/I/L
PAIR_TTL_DEFAULT = 300
# A phone stays paired this long, then must pair again. Short on purpose: a stolen or recorded token ages out fast.
DEVICE_TTL_DAYS = max(1, int(os.getenv("FLEXIE_MOBILE_TOKEN_DAYS", "30")))
PAIR_MAX_FAILS, PAIR_FAIL_WINDOW, PAIR_LOCKOUT = 5, 600, 600
MAX_COMMAND_LEN = 2000
# Only these state tags ever reach the phone. SETTINGS / PREFS / CONTEXT etc. stay on the PC.
FORWARD_TAGS = frozenset({"STATE", "SAY", "STREAM", "MODE", "APPROVAL_REQUEST", "APPROVAL_RESOLVED",
                          "MAIL_COUNT", "METRICS"})
_REQ_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
# A pairing code is meant for the PC's screen only. If one is ever shown in Flexie's output ("mobile mode"),
# it must not travel to a phone over the stream.
_PAIR_CODE_RE = re.compile(r"\b[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}\b")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _norm_code(code: str) -> str:
    return re.sub(r"[\s-]", "", (code or "").upper())


# ── Network helpers ────────────────────────────────────────────────────────────
def is_private_host(host: str | None) -> bool:
    """True for loopback / RFC 1918 / link-local addresses. Anything unparsable is NOT private (fail closed)."""
    try:
        ip = ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in PRIVATE_NETS)


def lan_ips() -> list[str]:
    """This PC's private IPv4 addresses (best effort, no packets are sent)."""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        if is_private_host(ip) and not ip.startswith("127.") and ip not in out:
            out.append(ip)
    return out


class PrivateNetworkOnly:
    """ASGI middleware: refuse any HTTP/WebSocket client that is not on a private network."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if not is_private_host(client[0] if client else ""):
                if scope["type"] == "http":
                    body = b'{"detail":"Only private-network clients are allowed"}'
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
                else:
                    await send({"type": "websocket.close", "code": 4003})
                return
        await self.app(scope, receive, send)


# ── Local certificate authority (no third party) ───────────────────────────────
def _write_private(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def generate_certs(cert_dir: str = CERT_DIR, ips: list[str] | None = None, new_ca: bool = False) -> dict:
    """Create (or reuse) a private CA and issue a server certificate for this PC's LAN addresses.

    The CA is limited by a critical NameConstraints extension to private IP ranges, so it can never vouch for a
    public site. Re-running with new IPs re-issues only the server certificate: the phone keeps trusting the CA.
    """
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    os.makedirs(cert_dir, exist_ok=True)
    paths = {k: os.path.join(cert_dir, f) for k, f in
             (("ca_crt", "ca.crt"), ("ca_key", "ca.key"), ("crt", "server.crt"), ("key", "server.key"))}
    now = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)
    pem = serialization.Encoding.PEM
    no_enc = serialization.NoEncryption()

    ca_created = False
    if new_ca or not (os.path.isfile(paths["ca_crt"]) and os.path.isfile(paths["ca_key"])):
        ca_created = True
        ca_key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Flexie Local CA ({socket.gethostname()})")])
        constraints = x509.NameConstraints(
            permitted_subtrees=[x509.IPAddress(n) for n in PRIVATE_NETS if n.version == 4], excluded_subtrees=None)
        ca_cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now)
                   .not_valid_after(now + datetime.timedelta(days=3650))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                                content_commitment=False, key_encipherment=False, data_encipherment=False,
                                                key_agreement=False, encipher_only=False, decipher_only=False),
                                  critical=True)
                   .add_extension(constraints, critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
                   .sign(ca_key, hashes.SHA256()))
        _write_private(paths["ca_key"], ca_key.private_bytes(pem, serialization.PrivateFormat.PKCS8, no_enc))
        with open(paths["ca_crt"], "wb") as fh:
            fh.write(ca_cert.public_bytes(pem))
    with open(paths["ca_crt"], "rb") as fh:
        ca_cert = x509.load_pem_x509_certificate(fh.read())
    with open(paths["ca_key"], "rb") as fh:
        ca_key = serialization.load_pem_private_key(fh.read(), None)

    addrs = []
    for ip in (ips if ips is not None else lan_ips()) + ["127.0.0.1"]:
        if ip not in addrs and is_private_host(ip):
            addrs.append(ip)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Flexie Mobile Gateway")]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(a)) for a in addrs]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, crl_sign=False,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_private(paths["key"], key.private_bytes(pem, serialization.PrivateFormat.PKCS8, no_enc))
    with open(paths["crt"], "wb") as fh:
        fh.write(cert.public_bytes(pem))
    return {**paths, "ips": addrs, "ca_created": ca_created,
            "ca_fingerprint": ca_cert.fingerprint(hashes.SHA256()).hex(":").upper(),
            "expires": cert.not_valid_after_utc.strftime("%Y-%m-%d")}


def cert_covers(ips: list[str], cert_dir: str = CERT_DIR) -> bool:
    """True when an unexpired server certificate exists and already lists every address in ``ips``."""
    import datetime

    from cryptography import x509
    try:
        with open(os.path.join(cert_dir, "server.crt"), "rb") as fh:
            cert = x509.load_pem_x509_certificate(fh.read())
        if not os.path.isfile(os.path.join(cert_dir, "server.key")):
            return False
        if cert.not_valid_after_utc < datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7):
            return False
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        have = {str(a) for a in san.get_values_for_type(x509.IPAddress)}
        return all(ip in have for ip in ips)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False


# ── Device store (JSON file, shared with the CLI) ──────────────────────────────
class _CrossProcessLock:
    """Re-entrant lock that also excludes OTHER processes (the CLI revoking a phone while the server runs).

    A thread lock alone let the server's stale copy overwrite a CLI revoke. Uses a lock file with msvcrt on
    Windows (fcntl elsewhere); if the OS lock is unavailable it still works as a thread lock.
    """

    def __init__(self, path: str):
        self.path = path
        self._rlock = threading.RLock()
        self._depth = 0
        self._fh = None

    def __enter__(self):
        self._rlock.acquire()
        self._depth += 1
        if self._depth == 1:
            try:
                self._fh = open(self.path, "a+b")
                deadline = time.monotonic() + 5.0
                while True:
                    try:
                        if os.name == "nt":
                            import msvcrt
                            self._fh.seek(0)
                            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            logging.warning("device store lock busy for 5 s; continuing without it")
                            break
                        time.sleep(0.02)
            except OSError as e:
                logging.debug("device store lock file unavailable: %s", e)
                self._fh = None
        return self

    def __exit__(self, *exc):
        try:
            if self._depth == 1 and self._fh is not None:
                try:
                    if os.name == "nt":
                        import msvcrt
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                self._fh.close()
                self._fh = None
        finally:
            self._depth -= 1
            self._rlock.release()
        return False


class DeviceStore:
    """Paired devices, the pending pairing code and the panic switch, in one JSON file.

    The file is re-read on every access (cheap, tiny) so the CLI can pair, revoke or panic while the
    server is running, and the change takes effect on the very next request.
    """

    def __init__(self, path: str = STORE_FILE):
        self.path = path
        self._lock = _CrossProcessLock(path + ".lock")
        self._fail_times: list[float] = []
        self._locked_until = 0.0
        self._seen_written: dict[str, float] = {}

    # -- persistence
    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                data.setdefault("devices", {})
                data.setdefault("pairing", None)
                data.setdefault("disabled", False)
                return data
        except (OSError, ValueError):
            pass
        return {"devices": {}, "pairing": None, "disabled": False}

    def _save(self, data: dict) -> None:
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        for attempt in range(6):                       # Windows: another process may have the file open for a moment
            try:
                os.replace(tmp, self.path)
                break
            except PermissionError:
                if attempt == 5:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise
                time.sleep(0.05 * (attempt + 1))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    # -- panic switch
    def is_disabled(self) -> bool:
        with self._lock:
            return bool(self._load().get("disabled"))

    def set_disabled(self, value: bool) -> None:
        with self._lock:
            data = self._load()
            data["disabled"] = bool(value)
            self._save(data)

    # -- pairing
    def new_pairing_code(self, role: str = "control", ttl: int = PAIR_TTL_DEFAULT) -> str:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        code = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
        with self._lock:
            data = self._load()
            data["pairing"] = {"hash": _hash(code), "expires": time.time() + max(30, int(ttl)), "role": role}
            self._save(data)
        return f"{code[:4]}-{code[4:]}"

    def pairing_locked(self) -> bool:
        return time.time() < self._locked_until

    def redeem(self, code: str, device_name: str) -> tuple[str, str, dict] | None:
        """Exchange a valid one-time code for ``(device_id, token, device)``. None on any failure."""
        with self._lock:
            now = time.time()
            if now < self._locked_until:
                return None
            data = self._load()
            pend = data.get("pairing")
            ok = bool(pend) and now < float(pend.get("expires", 0)) and hmac.compare_digest(
                str(pend.get("hash", "")), _hash(_norm_code(code)))
            if not ok:
                self._fail_times = [t for t in self._fail_times if now - t < PAIR_FAIL_WINDOW] + [now]
                if len(self._fail_times) >= PAIR_MAX_FAILS:
                    self._locked_until = now + PAIR_LOCKOUT
                    self._fail_times = []
                    if pend:                      # a guessed-at code is burned
                        data["pairing"] = None
                        self._save(data)
                return None
            self._fail_times = []
            device_id = secrets.token_hex(4)
            secret = secrets.token_urlsafe(32)
            device = {
                "name": (device_name or "phone").strip()[:60] or "phone",
                "token_hash": _hash(secret),
                "role": pend["role"],
                "created": now,
                "last_seen": now,
                "expires": now + DEVICE_TTL_DAYS * 86400,
            }
            data["devices"][device_id] = device
            data["pairing"] = None               # single use
            self._save(data)
            return device_id, f"{device_id}.{secret}", {"id": device_id, **self.public(device)}

    # -- devices
    @staticmethod
    def public(device: dict) -> dict:
        return {k: device[k] for k in ("name", "role", "created", "last_seen", "expires") if k in device}

    def authenticate(self, token: str) -> dict | None:
        """Return ``{"id", "name", "role", ...}`` for a valid, unexpired token, else None."""
        device_id, sep, secret = (token or "").partition(".")
        if not sep or not secret or len(token) > 200:
            return None
        with self._lock:
            data = self._load()
            dev = data["devices"].get(device_id)
            if not dev or not hmac.compare_digest(dev["token_hash"], _hash(secret)):
                return None
            now = time.time()
            if now > float(dev.get("expires", 0)):
                return None
            if now - self._seen_written.get(device_id, 0) > 60:     # avoid writing on every request
                dev["last_seen"] = now
                self._seen_written[device_id] = now
                self._save(data)
            return {"id": device_id, **self.public(dev)}

    def list_devices(self) -> list[dict]:
        with self._lock:
            return [{"id": i, **self.public(d)} for i, d in self._load()["devices"].items()]

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            data = self._load()
            if device_id not in data["devices"]:
                return False
            del data["devices"][device_id]
            self._save(data)
            return True

    def revoke_all(self) -> int:
        with self._lock:
            data = self._load()
            n = len(data["devices"])
            data["devices"] = {}
            data["pairing"] = None
            self._save(data)
            return n


class RateLimiter:
    """Sliding-window limiter, in memory."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit, self.window = limit, window
        self._hits: dict[str, collections.deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            dq = self._hits.setdefault(key, collections.deque())
            while dq and now - dq[0] > self.window:
                dq.popleft()
            if len(dq) >= self.limit:
                return False
            dq.append(now)
            return True


# ── Live state hub (orchestrator -> phones) ────────────────────────────────────
class StateHub:
    """Fans orchestrator state updates out to connected phones; remembers history and the pending approval."""

    def __init__(self, history: int = 50):
        self.history: collections.deque = collections.deque(maxlen=history)
        self.pending_approval: dict | None = None
        self.subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sock: socket.socket | None = None

    def publish(self, tag: str, value: str) -> None:
        """Called on the event loop thread. Applies the tag whitelist."""
        if tag not in FORWARD_TAGS:
            return
        if tag in ("SAY", "STREAM"):
            value = _PAIR_CODE_RE.sub("****-****", value)
        event = {"type": "event", "tag": tag, "value": value, "ts": time.time()}
        if tag == "APPROVAL_REQUEST":
            try:
                self.pending_approval = json.loads(value)
            except ValueError:
                self.pending_approval = {"raw": value[:200]}
        elif tag == "APPROVAL_RESOLVED":
            self.pending_approval = None
        self.history.append(event)
        for q in list(self.subscribers):
            if q.full():
                try:
                    q.get_nowait()          # slow phone: drop its oldest event, never block the hub
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(event)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    # -- UDP listener (thread)
    def start_udp(self, loop: asyncio.AbstractEventLoop, port: int = MOBILE_UI_PORT) -> bool:
        self._loop = loop
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("127.0.0.1", port))      # no SO_REUSEADDR: on Windows it lets another process hijack the port
        except OSError as e:
            logger.error("mobile gateway: cannot bind state port %s (%s); live stream disabled", port, e)
            sock.close()
            return False
        sock.settimeout(1.0)
        self._sock = sock
        udp_auth.register_ui_port(port)
        threading.Thread(target=self._udp_loop, args=(port,), daemon=True, name="mobile_state_udp").start()
        return True

    def _udp_loop(self, port: int) -> None:
        sock = self._sock
        while sock is not None and self._sock is sock:
            try:
                data, _ = sock.recvfrom(65535)
            except TimeoutError:
                continue
            except OSError:
                break
            msg = udp_auth.decode_ui_datagram(data, prefer_file=True)
            if not msg or ":" not in msg:
                continue
            tag, _, value = msg.partition(":")
            if tag in FORWARD_TAGS and self._loop is not None:
                self._loop.call_soon_threadsafe(self.publish, tag, value)

    def stop_udp(self, port: int = MOBILE_UI_PORT) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            finally:
                udp_auth.unregister_ui_port(port)


# ── Audit log ──────────────────────────────────────────────────────────────────
_audit_logger: logging.Logger | None = None


def audit(device: str, action: str, detail: str = "") -> None:
    global _audit_logger
    if _audit_logger is None:
        _audit_logger = logging.getLogger("flexie.mobile.audit")
        _audit_logger.setLevel(logging.INFO)
        _audit_logger.propagate = False
        try:
            os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
            h = logging.FileHandler(AUDIT_LOG, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            _audit_logger.addHandler(h)
        except OSError:
            pass
    _audit_logger.info("%s | %s | %s", device, action, detail.replace("\n", " ")[:200])


# ── Models ─────────────────────────────────────────────────────────────────────
class PairRequest(BaseModel):
    code: str = Field(max_length=32)
    device_name: str = Field(default="phone", max_length=60)


class CommandBody(BaseModel):
    command: str = Field(max_length=MAX_COMMAND_LEN)


class ApprovalBody(BaseModel):
    request_id: str = Field(max_length=128)


def _default_udp_send(message: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(udp_auth.pack(message, prefer_file=True).encode("utf-8"), ("127.0.0.1", ORCHESTRATOR_UDP_IN))


def _allowed_hosts() -> list[str]:
    hosts = ["localhost", "127.0.0.1", *lan_ips()]
    hosts += [h.strip() for h in os.getenv("FLEXIE_MOBILE_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return hosts


# ── App ────────────────────────────────────────────────────────────────────────
def create_app(
    store: DeviceStore | None = None,
    hub: StateHub | None = None,
    upstream: str = UPSTREAM_API,
    udp_send: Callable[[str], None] = _default_udp_send,
    allowed_hosts: list[str] | None = None,
    listen_udp: bool = True,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    store = store or DeviceStore()
    hub = hub or StateHub()
    pair_limiter = RateLimiter(10, 60)      # pairing attempts per minute (all clients: tailnet only, so small)
    auth_fail_limiter = RateLimiter(30, 60)  # bad-token requests per minute per client address
    api_limiter = RateLimiter(120, 60)       # per device
    cmd_limiter = RateLimiter(20, 60)        # commands per device

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if listen_udp:
            hub.start_udp(asyncio.get_running_loop())
        app.state.http = httpx.AsyncClient(base_url=upstream, timeout=10.0, transport=http_transport)
        try:
            yield
        finally:
            await app.state.http.aclose()
            if listen_udp:
                hub.stop_udp()

    app = FastAPI(title="Flexie Mobile Gateway", version="1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts or _allowed_hosts())
    app.add_middleware(PrivateNetworkOnly)   # added last = outermost: checked before anything else
    app.state.store, app.state.hub = store, hub

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    def _client(request: Request) -> str:
        return request.client.host if request.client else "?"

    def current_device(request: Request) -> dict:
        if store.is_disabled():
            raise HTTPException(503, "Mobile access is switched off on the PC")
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        dev = store.authenticate(token)
        if dev is None:
            if not auth_fail_limiter.allow(_client(request)):
                raise HTTPException(429, "Too many failed attempts")
            raise HTTPException(401, "Invalid, expired or revoked device token")
        if not api_limiter.allow(dev["id"]):
            raise HTTPException(429, "Rate limit exceeded")
        request.state.device = dev
        return dev

    def controller(dev: dict = Depends(current_device)) -> dict:
        if dev["role"] != "control":
            audit(dev["name"], "DENIED", "view-only device attempted a control action")
            raise HTTPException(403, "This device is view-only")
        return dev

    async def _upstream(method: str, path: str, **kw) -> Any:
        try:
            r = await app.state.http.request(
                method, path, headers={"Authorization": f"Bearer {udp_auth.get_token(prefer_file=True)}"}, **kw)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Flexie is not reachable on the PC ({type(e).__name__})") from None
        if r.status_code >= 400:
            raise HTTPException(502, f"Flexie API returned {r.status_code}")
        return r.json()

    @app.get("/m/health")
    def health():
        return {"status": "ok", "service": "flexie-mobile", "enabled": not store.is_disabled()}

    @app.post("/m/pair")
    def pair(body: PairRequest, request: Request):
        if store.is_disabled():
            raise HTTPException(503, "Mobile access is switched off on the PC")
        if store.pairing_locked():
            raise HTTPException(429, "Pairing is locked after too many wrong codes. Try again later.")
        if not pair_limiter.allow("pair"):
            raise HTTPException(429, "Too many pairing attempts")
        result = store.redeem(body.code, body.device_name)
        if result is None:
            audit(_client(request), "PAIR_FAILED")
            raise HTTPException(401, "Invalid or expired pairing code")
        device_id, token, device = result
        audit(device["name"], "PAIRED", f"id={device_id} role={device['role']}")
        return {"device_id": device_id, "token": token, "role": device["role"], "expires": device["expires"]}

    @app.get("/m/me")
    def me(dev: dict = Depends(current_device)):
        return dev

    @app.post("/m/logout")
    def logout(dev: dict = Depends(current_device)):
        store.revoke(dev["id"])
        audit(dev["name"], "LOGOUT", f"id={dev['id']}")
        return {"status": "revoked"}

    @app.post("/m/command")
    async def command(body: CommandBody, dev: dict = Depends(controller)):
        cmd = body.command.strip()
        if not cmd:
            raise HTTPException(400, "Command cannot be empty")
        if not cmd_limiter.allow(dev["id"]):
            raise HTTPException(429, "Too many commands; slow down")
        audit(dev["name"], "COMMAND", cmd)
        return await _upstream("POST", "/command", json={"command": cmd})

    @app.get("/m/status")
    async def status(dev: dict = Depends(current_device)):
        out: dict[str, Any] = {"gateway": "ok", "device": dev["name"], "role": dev["role"],
                               "pending_approval": hub.pending_approval}
        try:
            out["flexie"] = await _upstream("GET", "/api/flexie/status")
            out["online"] = True
        except HTTPException:
            out["flexie"], out["online"] = None, False
        return out

    @app.get("/m/jobs")
    async def jobs(dev: dict = Depends(current_device)):
        return await _upstream("GET", "/api/flexie/jobs")

    def _resolve(body: ApprovalBody, dev: dict, verb: str) -> dict:
        rid = body.request_id.strip()
        if not _REQ_ID_RE.fullmatch(rid):
            raise HTTPException(400, "Invalid request_id")
        audit(dev["name"], verb, f"request_id={rid}")
        try:
            udp_send(f"{verb}:{rid}")
        except OSError as e:
            raise HTTPException(502, f"Could not reach Flexie ({type(e).__name__})") from None
        return {"status": "sent", "action": verb.lower(), "request_id": rid}

    @app.post("/m/approve")
    def approve(body: ApprovalBody, dev: dict = Depends(controller)):
        return _resolve(body, dev, "CONFIRM")

    @app.post("/m/reject")
    def reject(body: ApprovalBody, dev: dict = Depends(controller)):
        return _resolve(body, dev, "REJECT")

    @app.websocket("/m/stream")
    async def stream(ws: WebSocket):
        await ws.accept()
        dev = None
        try:
            # Browsers cannot set headers on a WebSocket, so the token is the first message: {"auth": "<token>"}.
            try:
                first = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
                token = str(first.get("auth", "")) if isinstance(first, dict) else ""
            except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
                token = ""
            if store.is_disabled():
                await ws.close(code=4003, reason="disabled")
                return
            dev = store.authenticate(token)
            if dev is None:
                auth_fail_limiter.allow(ws.client.host if ws.client else "?")
                await ws.close(code=4001, reason="auth failed")
                return
            audit(dev["name"], "STREAM_OPEN")
            q = hub.subscribe()
            try:
                await ws.send_json({"type": "hello", "device": dev["name"], "role": dev["role"],
                                    "pending_approval": hub.pending_approval, "history": list(hub.history)})
                while True:
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=25)
                        await ws.send_json(event)
                    except asyncio.TimeoutError:
                        # keep-alive, and notice revocation / panic within ~25 s
                        if store.is_disabled() or store.authenticate(token) is None:
                            await ws.close(code=4001, reason="revoked")
                            return
                        await ws.send_json({"type": "ping", "ts": time.time()})
            finally:
                hub.unsubscribe(q)
        except WebSocketDisconnect:
            pass
        finally:
            if dev:
                audit(dev["name"], "STREAM_CLOSE")

    def _static_route(path: str, fname: str, ctype: str):
        def serve():
            full = os.path.join(MOBILE_DIR, fname)
            try:
                with open(full, "rb") as fh:
                    body = fh.read()
            except OSError:
                raise HTTPException(404, "Not found") from None
            headers = {"Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer",
                       "X-Frame-Options": "DENY"} if ctype.startswith("text/html") else {}
            return Response(body, media_type=ctype, headers=headers)
        app.add_api_route(path, serve, methods=["GET"], include_in_schema=False)

    for _path, (_fname, _ctype) in STATIC_FILES.items():
        _static_route(_path, _fname, _ctype)

    @app.exception_handler(HTTPException)
    async def _http_exc(request: Request, exc: HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    return app


# ── Crypto posture (what is and is not quantum-resistant) ──────────────────────
def pq_status() -> dict:
    """Facts about the TLS stack this process runs on. Pure inspection; changes nothing.

    ``hybrid_kex`` is True when OpenSSL >= 3.5 is linked: its default TLS 1.3 group list then offers
    X25519MLKEM768 (hybrid X25519 + ML-KEM-768), which a modern browser (Chrome 131+) will pick.
    """
    ver = ssl.OPENSSL_VERSION
    info = ssl.OPENSSL_VERSION_INFO[:2]
    is_openssl = ver.startswith("OpenSSL")
    return {
        "python": sys.version.split()[0],
        "openssl": ver,
        "tls13": bool(ssl.HAS_TLSv1_3),
        "openssl_eol": is_openssl and info < (3, 0),      # 1.1.1 and older no longer get security fixes
        "hybrid_kex": is_openssl and info >= (3, 5),
    }


def security_report() -> str:
    st = pq_status()
    ok, warn, bad = "[ OK ]", "[WARN]", "[FAIL]"
    lines = ["", "  Flexie mobile gateway: cryptographic posture", ""]
    lines.append(f"  {bad if st['openssl_eol'] else ok} TLS library: {st['openssl']} (Python {st['python']})"
                 + ("  <- end of life, no security fixes" if st["openssl_eol"] else ""))
    lines.append(f"  {ok if st['tls13'] else bad} TLS 1.3 available; LAN mode refuses TLS 1.2 and older")
    if st["hybrid_kex"]:
        lines.append(f"  {ok} Key exchange: hybrid X25519 + ML-KEM-768 is offered (post-quantum, NIST FIPS 203).")
        lines.append("         Used when the phone's browser supports it (Chrome/Android 131 or newer).")
    else:
        lines.append(f"  {warn} Key exchange: classical ECDHE only. Traffic recorded today could be decrypted by a future")
        lines.append("         quantum computer (\"harvest now, decrypt later\"). Run the gateway on Python built with")
        lines.append("         OpenSSL 3.5+ (see docs/SECURITY_CRYPTO.md, FLEXIE_MOBILE_PYTHON) to enable hybrid ML-KEM.")
    lines.append(f"  {warn} Server authentication: ECDSA P-256 certificate from your private CA. Forging it needs a quantum")
    lines.append("         computer at connection time AND a position on your LAN; browsers have no post-quantum")
    lines.append("         certificates yet. The CA is limited to private IP ranges.")
    lines.append(f"  {ok} Device tokens: 256-bit random, stored as SHA-256 (quantum-safe at this size: Grover leaves 128 bits),")
    lines.append(f"         expire after {DEVICE_TTL_DAYS} days. Pairing codes are single-use and short-lived.")
    lines.append(f"  {ok} Tokens and pairing codes are never logged; audit log holds commands only.")
    lines.append("")
    lines.append("  No system is 'unbreakable'. This is defence in depth: modern TLS, short-lived credentials, a private network")
    lines.append("  boundary, and post-quantum key exchange wherever the platform supports it.")
    lines.append("")
    return "\n".join(lines)


# ── CLI ────────────────────────────────────────────────────────────────────────
def _fmt_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m interface.mobile_gateway", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the gateway")
    s.add_argument("--host", default=GATEWAY_HOST)
    s.add_argument("--port", type=int, default=GATEWAY_PORT)
    s.add_argument("--lan", action="store_true",
                   help="listen on your local network over HTTPS (needs `cert` first); private-network clients only")
    # Intentional: LAN mode needs a reachable address. It is HTTPS-only and rejects non-private clients (PrivateNetworkOnly).
    s.add_argument("--bind", default="0.0.0.0", help="address to bind with --lan (default: all interfaces)")  # nosec B104
    sub.add_parser("security", help="show what is (and is not) quantum-resistant in this setup")
    ce = sub.add_parser("cert", help="create the local CA and the HTTPS certificate for this PC's LAN addresses")
    ce.add_argument("--ip", action="append", help="LAN IP to include (repeatable; default: auto-detect)")
    ce.add_argument("--new-ca", action="store_true", help="replace the CA (the phone must trust the new one)")
    pr = sub.add_parser("pair", help="create a one-time pairing code")
    pr.add_argument("--role", choices=ROLES, default="control")
    pr.add_argument("--ttl", type=int, default=PAIR_TTL_DEFAULT, help="seconds the code stays valid")
    sub.add_parser("devices", help="list paired devices")
    rv = sub.add_parser("revoke", help="revoke one device")
    rv.add_argument("device_id")
    sub.add_parser("revoke-all", help="revoke every device")
    pn = sub.add_parser("panic", help="switch all mobile access off/on instantly")
    pn.add_argument("state", choices=["on", "off"])
    args = p.parse_args(argv)

    store = DeviceStore()
    if args.cmd == "serve":
        import uvicorn
        kw: dict[str, Any] = {}
        if args.lan:
            crt, key = os.path.join(CERT_DIR, "server.crt"), os.path.join(CERT_DIR, "server.key")
            if not (os.path.isfile(crt) and os.path.isfile(key)):
                print("No HTTPS certificate yet. Run:  python -m interface.mobile_gateway cert")
                return 2
            host, kw = args.bind, {"ssl_certfile": crt, "ssl_keyfile": key}
            urls = ", ".join(f"https://{ip}:{args.port}" for ip in lan_ips()) or f"https://<this-pc-ip>:{args.port}"
            print(f"Flexie mobile gateway (HTTPS, private-network clients only): {urls}")
            st = pq_status()
            print("Key exchange: " + ("hybrid post-quantum (X25519+ML-KEM-768) offered" if st["hybrid_kex"] else
                  f"classical only ({st['openssl']}); run `security` for how to enable post-quantum"))
        else:
            if args.host not in ("127.0.0.1", "localhost", "::1"):
                print("Refusing to bind a non-loopback address without HTTPS. Use `serve --lan` (after `cert`).")
                return 2
            host = args.host
        config = uvicorn.Config(create_app(store=store), host=host, port=args.port, log_level="warning", **kw)
        if args.lan:
            config.load()                                    # builds the SSL context so we can tighten it
            config.ssl.minimum_version = ssl.TLSVersion.TLSv1_3   # TLS 1.3 only: always forward-secret, no legacy suites
        uvicorn.Server(config).run()
    elif args.cmd == "security":
        print(security_report())
    elif args.cmd == "cert":
        info = generate_certs(ips=args.ip, new_ca=args.new_ca)
        print(f"\n  HTTPS certificate ready for: {', '.join(info['ips'])}  (valid until {info['expires']})")
        print(f"  Files: {CERT_DIR}  (keep ca.key and server.key private; never share them)\n")
        print(f"  Copy this file to your phone (USB cable, Bluetooth or your own cloud, NOT over an open network):\n"
              f"      {info['ca_crt']}\n")
        print(f"  CA fingerprint (SHA-256): {info['ca_fingerprint']}")
        print("  On Android: Settings > Security & privacy > More security > Encryption & credentials >")
        print("              Install a certificate > CA certificate > pick ca.crt")
        print("  Your IP changed later? Run `cert` again: only the server certificate is re-issued.\n")
    elif args.cmd == "pair":
        code = store.new_pairing_code(args.role, args.ttl)
        print(f"\n  Pairing code ({args.role}, valid {args.ttl}s, single use):\n\n      {code}\n")
        url = os.getenv("FLEXIE_MOBILE_URL", "").strip()
        print(f"  Server URL on the phone: {url or '(set FLEXIE_MOBILE_URL, e.g. https://my-pc.tailnet.ts.net)'}\n")
        try:
            import qrcode  # optional
            qr = qrcode.QRCode(border=1)
            qr.add_data(json.dumps({"u": url, "c": code}))
            qr.print_ascii(invert=True)
        except ImportError:
            pass
    elif args.cmd == "devices":
        devs = store.list_devices()
        if not devs:
            print("No paired devices.")
        for d in devs:
            print(f"{d['id']}  {d['name']:<20} {d['role']:<8} paired {_fmt_ts(d['created'])}  "
                  f"last seen {_fmt_ts(d['last_seen'])}  expires {_fmt_ts(d['expires'])}")
        print("Mobile access is", "SWITCHED OFF (panic)" if store.is_disabled() else "on")
    elif args.cmd == "revoke":
        print("Revoked." if store.revoke(args.device_id) else "No such device.")
    elif args.cmd == "revoke-all":
        print(f"Revoked {store.revoke_all()} device(s).")
    elif args.cmd == "panic":
        store.set_disabled(args.state == "on")
        print("Mobile access is now", "OFF." if args.state == "on" else "ON.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
