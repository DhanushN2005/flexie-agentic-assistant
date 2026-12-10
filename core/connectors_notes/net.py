"""Fetch web pages safely: http(s) only, public addresses only (SSRF guard), short timeouts, size caps.

A small local guard on purpose (a shared one may replace it later). ``check_url`` refuses:
  * any scheme but http/https, URLs with credentials ("user:pass@host");
  * ``localhost`` and ``*.localhost`` / ``*.local`` / ``*.internal`` / ``*.lan`` names;
  * literal or resolved addresses that are private, loopback, link-local, multicast, reserved or unspecified
    (10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, 100.64/10 CGNAT, ::1, fc00::/7, fe80::/10, IPv4-mapped forms ...).
Redirects are followed by hand so each hop is checked again.
"""
from __future__ import annotations

import html
import ipaddress
import logging
import re
import socket
import time
from urllib.parse import urljoin, urlparse

logger = logging.getLogger("Flexie.Net")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
DEFAULT_TIMEOUT = 8.0
MAX_BYTES = 1_500_000
MAX_REDIRECTS = 4

_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".intranet", ".corp")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _resolve(host: str) -> list[str]:
    """Every address ``host`` resolves to (patched in tests: no DNS there)."""
    return [info[4][0].split("%")[0] for info in socket.getaddrinfo(host, None)]


def ip_is_public(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    if ip.version == 4 and ip in _CGNAT:
        return False
    return ip.is_global


def _literal_ip(host: str):
    h = host.strip("[]")
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    # decimal / hex / octal shorthand such as http://2130706433/ or http://0x7f.1/ resolve to loopback on some stacks
    if re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){0,3}", h, re.I):
        try:
            return ipaddress.ip_address(socket.inet_ntoa(socket.inet_aton(h)))
        except (OSError, ValueError):
            return "bad"
    return None


def check_url(url: str, resolve: bool = True) -> str | None:
    """None when ``url`` may be fetched, else a short reason it is refused."""
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return "that is not a valid web address"
    if p.scheme not in ("http", "https"):
        return "only http and https links are allowed"
    host = (p.hostname or "").lower().rstrip(".")
    if not host:
        return "the link has no host name"
    if p.username or p.password:
        return "links with a user name or password are not allowed"
    try:
        _ = p.port
    except ValueError:
        return "the link has a bad port"
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES) or "." not in host and _literal_ip(host) is None:
        return "local network addresses are not allowed"
    lit = _literal_ip(host)
    if lit == "bad":
        return "that address is not allowed"
    if lit is not None:
        return None if ip_is_public(str(lit)) else "private or local network addresses are not allowed"
    if not resolve:
        return None
    try:
        addrs = _resolve(host)
    except OSError:
        return "I couldn't find that site"
    if not addrs or not all(ip_is_public(a) for a in addrs):
        return "that site points to a private or local network address"
    return None


def is_safe_url(url: str, resolve: bool = True) -> bool:
    return check_url(url, resolve=resolve) is None


def normalize_url(raw: str) -> str:
    u = (raw or "").strip().strip("<>\"'()[],.;")
    if u.lower().startswith("www."):
        u = "https://" + u
    return u


URL_RX = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.I)


def find_url(text: str) -> str:
    m = URL_RX.search(text or "")
    return normalize_url(m.group(0)) if m else ""


class FetchError(Exception):
    pass


def _http_get(url: str, timeout: float):
    import requests
    return requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.8"}, timeout=timeout,
                        allow_redirects=False, stream=True)


def fetch(url: str, timeout: float = DEFAULT_TIMEOUT, max_bytes: int = MAX_BYTES) -> tuple[str, str, str]:
    """GET ``url`` -> (body text, content type, final url). Raises FetchError on refusal, HTTP error or timeout."""
    deadline = time.monotonic() + timeout
    for _hop in range(MAX_REDIRECTS + 1):
        why = check_url(url)
        if why:
            raise FetchError(why)
        left = max(1.0, deadline - time.monotonic())
        try:
            r = _http_get(url, min(timeout, left))
        except Exception as e:  # noqa: BLE001
            raise FetchError(f"couldn't reach the page ({type(e).__name__})") from e
        try:
            status = int(getattr(r, "status_code", 0) or 0)
            if status in (301, 302, 303, 307, 308):
                loc = (getattr(r, "headers", {}) or {}).get("Location") or (getattr(r, "headers", {}) or {}).get("location")
                if not loc:
                    raise FetchError("redirect without a target")
                url = urljoin(url, loc)
                continue
            if status >= 400:
                raise FetchError(f"the page answered HTTP {status}")
            ctype = ((getattr(r, "headers", {}) or {}).get("Content-Type") or "").lower()
            chunks, size = [], 0
            it = r.iter_content(65536) if hasattr(r, "iter_content") else [getattr(r, "content", b"") or b""]
            for chunk in it:
                if not chunk:
                    continue
                chunks.append(chunk)
                size += len(chunk)
                if size >= max_bytes or time.monotonic() > deadline + 2:
                    break
            raw = b"".join(chunks)[:max_bytes]
            enc = getattr(r, "encoding", None) or "utf-8"
            try:
                body = raw.decode(enc, errors="replace")
            except LookupError:
                body = raw.decode("utf-8", errors="replace")
            return body, ctype, url
        finally:
            close = getattr(r, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
    raise FetchError("too many redirects")


def html_to_text(raw: str) -> str:
    """Visible text of an HTML page (scripts, styles and comments dropped)."""
    try:
        from engines.text_summarizer import TextSummarizer
        return TextSummarizer.html_to_text(raw)
    except Exception:  # noqa: BLE001
        raw = re.sub(r"(?is)<!--.*?-->", " ", raw or "")
        raw = re.sub(r"(?is)<(script|style|noscript|template|svg)\b.*?</\1\s*>", " ", raw)
        return re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))).strip()


def page_text(url: str, timeout: float = DEFAULT_TIMEOUT, max_chars: int = 4000) -> tuple[str, str]:
    """Readable text of a page (text only, at most ``max_chars``) -> (text, final url)."""
    body, ctype, final = fetch(url, timeout=timeout)
    if ctype and not any(t in ctype for t in ("html", "text", "xml", "json")):
        raise FetchError("that link is not a text page")
    looks_html = "html" in ctype or not ctype or "<" in body[:300]
    text = html_to_text(body) if looks_html else re.sub(r"\s+", " ", body).strip()
    return text[:max_chars], final


def site_name(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host
