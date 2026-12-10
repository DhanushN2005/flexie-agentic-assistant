"""SSRF guard for URLs that come from MODEL output (the agent, a planner, a tool argument).

Blocks private / link-local / metadata ranges, and the
"IPv4 in disguise" check (decimal, hex, octal, short-dotted hosts that the C resolver accepts).

Policy (why only model-originated URLs are guarded)
---------------------------------------------------
Flexie runs on the user's own machine. When the USER says "open localhost:3000" they mean their dev server and it
must keep working. When a MODEL produces a URL (from a web page, a mail, a prompt injection), it must not be able to
point the browser at the router admin page, a local service or the cloud metadata endpoint. So:

* ``is_safe_url(url)`` is the strict check (private hosts blocked).
* ``is_safe_url(url, allow_private=True)`` keeps the scheme / credential checks but allows private hosts.
* ``model_origin(user_text)`` is a context manager the agent wraps around everything it runs; ``guard(url)`` then
  applies the strict check, EXCEPT for a private host the user typed themselves in ``user_text`` (so "open my dev
  server on localhost 3000", rewritten by the agent into "open localhost:3000", still works). Outside that context
  ``guard`` changes nothing: a user-typed URL is the user's choice and keeps the call site's existing checks.

Hostnames are resolved with a 2 s timeout; a name that does not resolve is ALLOWED and logged (the browser will
simply fail to load it; failing closed would break every offline / flaky-DNS moment).
"""
from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import logging
import re
import socket
import threading
from urllib.parse import urlsplit

logger = logging.getLogger("Flexie.SSRF")

RESOLVE_TIMEOUT = 2.0

_BLOCKED_HOSTS = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
    "metadata.google.internal", "metadata.google.com", "metadata", "instance-data", "instance-data.ec2.internal",
})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")

_PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)]

_model_ctx: contextvars.ContextVar = contextvars.ContextVar("flexie_model_origin", default=None)


# ------------------------------------------------------------------ address classification
def _embedded_v4(addr: ipaddress.IPv6Address):
    if addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    packed = addr.packed
    if packed[:12] == bytes.fromhex("0064ff9b0000000000000000"):       # NAT64
        return ipaddress.IPv4Address(packed[12:])
    if packed[:2] == b"\x20\x02":                                       # 6to4
        return ipaddress.IPv4Address(packed[2:6])
    if packed[:12] == b"\x00" * 12 and int(addr) > 1:                   # IPv4-compatible (not :: or ::1)
        return ipaddress.IPv4Address(packed[12:])
    return None


def is_private_ip(ip) -> bool:
    try:
        addr = ip if isinstance(ip, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        v4 = _embedded_v4(addr)
        if v4 is not None:
            addr = v4
    return any(addr in net for net in _PRIVATE_NETS)


def _disguised_v4(host: str):
    """Decimal / hex / octal / short-dotted IPv4 forms ("2130706433", "0x7f.1", "0177.0.0.1", "127.1")."""
    if not re.fullmatch(r"[0-9a-fA-FxX.]+", host) or not re.search(r"\d", host):
        return None
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _resolve(host: str, timeout: float = RESOLVE_TIMEOUT):
    """IP strings for ``host``; None when resolution failed or took longer than ``timeout``."""
    out: dict = {}

    def run():
        try:
            out["ips"] = [ai[4][0] for ai in socket.getaddrinfo(host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)]
        except Exception as e:  # noqa: BLE001
            out["err"] = e

    t = threading.Thread(target=run, name="ssrf-resolve", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive() or "ips" not in out:
        return None
    return out["ips"]


# ------------------------------------------------------------------ the check
def _parse(url: str):
    u = (url or "").strip()
    if not u:
        return None, "empty URL"
    if len(u) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in u):
        return None, "URL is too long or contains control characters"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", u):
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:(?!\d)", u) and not re.match(r"^[\w.\-]+:\d", u):
            return None, f"scheme '{u.split(':', 1)[0]}:' is not allowed (only http/https)"
        u = "http://" + u.lstrip("/")                       # bare host such as example.com/path or host:port
    try:
        parts = urlsplit(u)
        _ = parts.port                                      # raises on a bad port
    except ValueError as e:
        return None, f"malformed URL ({e})"
    return parts, ""


def host_of(url: str) -> str:
    parts, _ = _parse(url)
    return ((parts.hostname or "") if parts else "").lower().rstrip(".")


def is_safe_url(url: str, allow_private: bool = False, resolve: bool = True, resolver=None) -> tuple[bool, str]:
    """(ok, reason). ``reason`` is empty when ok, otherwise a short sentence for the user / the model."""
    parts, why = _parse(url)
    if parts is None:
        return False, why
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"scheme '{scheme}:' is not allowed (only http/https)"
    if parts.username is not None or parts.password is not None or "@" in (parts.netloc or ""):
        return False, "URLs with embedded credentials (user:pass@host) are not allowed"
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return False, "no host in URL"
    if allow_private:
        return True, ""
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        return False, f"'{host}' is a local / internal host"
    try:
        literal = ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        literal = None
    if literal is not None:
        if is_private_ip(literal):
            return False, f"'{host}' is a private, loopback or link-local address"
        return True, ""
    disguised = _disguised_v4(host)
    if disguised is not None:
        if is_private_ip(disguised):
            return False, f"'{host}' is an encoded private address ({disguised})"
        return True, ""
    if not resolve:
        return True, ""
    ips = (resolver or _resolve)(host)
    if ips is None:
        logger.info("[SSRF] could not resolve %s within %.0f s; allowing it", host, RESOLVE_TIMEOUT)
        return True, ""
    for ip in ips:
        if is_private_ip(ip):
            return False, f"'{host}' resolves to a private address ({ip})"
    return True, ""


# ------------------------------------------------------------------ call-path policy
@contextlib.contextmanager
def model_origin(user_text: str = ""):
    """Everything run inside this block acts on MODEL output: URLs it opens get the strict check."""
    token = _model_ctx.set({"user_text": (user_text or "").lower()})
    try:
        yield
    finally:
        try:
            _model_ctx.reset(token)
        except ValueError:
            _model_ctx.set(None)


def in_model_origin() -> bool:
    return _model_ctx.get() is not None


def _user_named_host(host: str, user_text: str) -> bool:
    if not host or not user_text:
        return False
    if host in user_text:
        return True
    return host in ("localhost", "127.0.0.1") and re.search(r"\blocal\s*host\b", user_text) is not None


def guard(url: str, resolver=None) -> tuple[bool, str]:
    """The check a URL-opening call site applies. Strict only inside ``model_origin`` (see the module docstring)."""
    ctx = _model_ctx.get()
    if ctx is None:
        return True, ""                                     # the user's own URL: their call site's own checks apply
    ok, why = is_safe_url(url, resolver=resolver)
    if ok:
        return True, ""
    if _user_named_host(host_of(url), ctx.get("user_text", "")):
        return is_safe_url(url, allow_private=True)
    logger.warning("[SSRF] blocked model-originated URL %r: %s", (url or "")[:200], why)
    return False, why


__all__ = ["guard", "host_of", "in_model_origin", "is_private_ip", "is_safe_url", "model_origin"]
