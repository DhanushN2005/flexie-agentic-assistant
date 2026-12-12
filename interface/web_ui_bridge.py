"""
web_ui_bridge.py  –  Flexie 2.0 Web UI Bridge
Relays UDP messages from the Orchestrator  →  WebSocket  →  Browser UI
and browser commands  →  UDP  →  Orchestrator.

Security model:
  - A random auth token is generated per bridge run.
  - The token is ONLY served to localhost via the bridge's own HTTP page
    (embedded into web_ui.html). Cross-origin pages cannot read it because
    the HTTP server sends no CORS headers (browser same-origin policy).
  - Every WebSocket client must send AUTH:<token> as its FIRST message
    before any other traffic is relayed to the Orchestrator.
  - Both HTTP and WebSocket servers bind to 127.0.0.1 only.

Normally started on demand by interface/launcher.py (hotkey, tray, 'open web ui').
Usage:  python interface/web_ui_bridge.py
"""

import asyncio
import atexit
import hmac
import logging
import os
import re
import secrets
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ── Project root on sys.path ────────────────────────────────────────────────
# This file is launched AS A SCRIPT (``python interface/web_ui_bridge.py``), so
# Python puts ``interface/`` on sys.path instead of the project root. Without
# this bootstrap the ``utils.udp_auth`` import in _send_udp below fails, every
# command relayed from the browser would go out WITHOUT the per-run token, and
# the orchestrator would reject it — i.e. typing in the dashboard did nothing.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

try:
    import websockets
except ImportError as _e:
    logging.debug("[interface/web_ui_bridge.py:30] Swallowed exception: %s: %s", type(_e).__name__, _e)
    print("[Bridge] Installing websockets...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "websockets"])
    import websockets

# ── Config ─────────────────────────────────────────────────────────────────
ORCHESTRATOR_UDP_IN  = 9887   # bridge sends commands TO orchestrator here
ORCHESTRATOR_UDP_OUT = 9888   # orchestrator fans STATE updates out here
WS_PORT              = 8765   # WebSocket port the browser connects to
HTTP_PORT            = 8766   # localhost HTTP port serving the auth'd UI page
HTML_FILE = os.path.join(os.path.dirname(__file__), "web_ui.html")
HTML_FILE_V2 = os.path.join(os.path.dirname(__file__), "web_ui_v2.html")   # the dashboard: Home + Settings (default at /)
TOKEN_PLACEHOLDER = "{{AUTH_TOKEN}}"

# ── Shared state ────────────────────────────────────────────────────────────
connected_clients: set = set()   # only AUTHENTICATED clients live here
_loop: asyncio.AbstractEventLoop = None
AUTH_TOKEN: str = secrets.token_urlsafe(24)

# DNS-rebinding / cross-site defences: the page and the socket are only ever
# legitimately reached as localhost / 127.0.0.1 on our own ports.
ALLOWED_HTTP_HOSTS = frozenset({f"localhost:{HTTP_PORT}", f"127.0.0.1:{HTTP_PORT}"})
ALLOWED_WS_HOSTS = frozenset({f"localhost:{WS_PORT}", f"127.0.0.1:{WS_PORT}"})
ALLOWED_ORIGINS = frozenset({f"http://localhost:{HTTP_PORT}", f"http://127.0.0.1:{HTTP_PORT}"})
# Non-browser clients (no Origin header) must present the token in this header.
WS_TOKEN_HEADER = "X-Flexie-Token"


STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
                 ".png": "image/png", ".json": "application/json", ".woff2": "font/woff2", ".woff": "font/woff"}


def _host_allowed(host: str | None) -> bool:
    return (host or "").strip().lower() in ALLOWED_HTTP_HOSTS


def _origin_allowed(origin: str | None, token_header: str | None = None) -> bool:
    """Browser clients must come from the dashboard origin. A missing Origin is
    accepted only from a non-browser client presenting the token in WS_TOKEN_HEADER."""
    if origin:
        return origin.strip().lower() in ALLOWED_ORIGINS
    return bool(token_header) and hmac.compare_digest(token_header, AUTH_TOKEN)


# ── HTTP server: serves the UI page with the token injected ────────────────
def _render_html(path: str | None = None) -> bytes:
    """Read a dashboard page (classic web_ui.html by default) and inject the per-run auth token."""
    path = path or HTML_FILE
    try:
        with open(path, encoding="utf-8") as f:
            html = f.read()
    except OSError as e:
        logging.debug("[interface/web_ui_bridge.py:55] Swallowed exception: %s: %s", type(e).__name__, e)
        html = f"<h1>Bridge error</h1><pre>Cannot read {path}: {e}</pre>"
    return html.replace(TOKEN_PLACEHOLDER, AUTH_TOKEN).encode("utf-8")


class _AuthedUIHandler(BaseHTTPRequestHandler):
    """Serves the token-injected UI page on localhost only. No CORS headers
    are ever sent, so cross-origin pages can fetch but cannot READ the body."""

    def do_GET(self):
        if not _host_allowed(self.headers.get("Host")):
            self.send_error(421, "Misdirected Request")
            return
        path = self.path.split("?", 1)[0]
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path.startswith("/dash/"):
            self._serve_dash(path[len("/dash/"):], self.path.split("?", 1)[1] if "?" in self.path else "")
            return
        if path in ("/manifest.webmanifest", "/sw.js"):
            self._serve_app_file(path)
            return
        # "/" is the new dashboard (Home + Settings). FLEXIE_WEB_UI=classic brings the old one back there;
        # /classic and /v2 always pick one explicitly, whatever the setting.
        default = HTML_FILE if os.environ.get("FLEXIE_WEB_UI", "").lower() == "classic" else HTML_FILE_V2
        pages = {"/": default, "/index.html": default, "/classic": HTML_FILE, "/v2": HTML_FILE_V2}
        if path not in pages:
            self.send_error(404)
            return
        body = _render_html(pages[path])
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # Deliberately NO Access-Control-Allow-Origin header.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _serve_app_file(self, path: str):
        """Install the dashboard as its own app window (a PWA). The service worker caches nothing: the page carries
        this run's sign-in token, so it must always come fresh from Flexie."""
        if path == "/sw.js":
            body = (b"// Flexie dashboard: installable, never cached (each run has a new sign-in token).\n"
                    b"self.addEventListener('install', function () { self.skipWaiting(); });\n"
                    b"self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });\n"
                    b"self.addEventListener('fetch', function () { /* network only */ });\n")
            ctype = "text/javascript; charset=utf-8"
        else:
            import json as _json
            body = _json.dumps({
                "name": "Flexie", "short_name": "Flexie", "description": "Flexie: your AI assistant's dashboard",
                "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#070F1F",
                "theme_color": "#0B1730",
                "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                          {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
            }).encode("utf-8")
            ctype = "application/manifest+json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        if path == "/sw.js":
            self.send_header("Service-Worker-Allowed", "/")
        self.end_headers()
        self.wfile.write(body)

    UPLOAD_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".pdf", ".docx", ".txt", ".md", ".csv", ".json",
                  ".py", ".js", ".ts", ".html", ".css", ".log"}

    def do_POST(self):  # noqa: N802 - dashboard chat attachments only
        if not _host_allowed(self.headers.get("Host")):
            self.send_error(421, "Misdirected Request")
            return
        if self.path.split("?", 1)[0] != "/upload":
            self.send_error(404)
            return
        token = self.headers.get("X-Flexie-Token") or ""
        if not token or not hmac.compare_digest(token, AUTH_TOKEN):
            self.send_error(403)
            return
        import json as _json
        import re as _re
        import uuid
        from urllib.parse import unquote

        from core.ui_actions import MAX_ATTACH_BYTES, uploads_dir
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = 0
        name = _re.sub(r"[^\w.\- ]", "_", os.path.basename(unquote(self.headers.get("X-File-Name") or "file")))[:100]
        ext = os.path.splitext(name)[1].lower()
        if size <= 0 or size > MAX_ATTACH_BYTES or ext not in self.UPLOAD_EXT:
            self.send_error(413 if size > MAX_ATTACH_BYTES else 415)
            return
        folder = uploads_dir()
        os.makedirs(folder, exist_ok=True)
        for old in sorted(os.listdir(folder), key=lambda f: os.path.getmtime(os.path.join(folder, f)))[:-30]:
            try:
                os.remove(os.path.join(folder, old))        # keep only the last 30 attachments
            except OSError:
                pass
        path = os.path.join(folder, f"{uuid.uuid4().hex[:8]}_{name}")
        with open(path, "wb") as f:
            f.write(self.rfile.read(size))
        body = _json.dumps({"path": path, "name": name}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_dash(self, section: str, query: str = ""):
        """Dashboard page data (builds, memory, usage, routines, timeline, 3D models), read-only from Flexie's own
        files. Needs this run's token in X-Flexie-Token; no CORS headers, so other sites can't read it."""
        token = self.headers.get("X-Flexie-Token") or ""
        if not token or not hmac.compare_digest(token, AUTH_TOKEN):
            self.send_error(403)
            return
        try:
            import json as _json

            from core import dashboard_data
            fn = dashboard_data.SECTIONS.get(section)
            if fn is None:
                self.send_error(404)
                return
            from urllib.parse import parse_qs
            qs = parse_qs(query or "", max_num_fields=8)
            params = {k: str(qs[k][0])[:500] for k in dashboard_data.PARAMS.get(section, ()) if qs.get(k)}
            body = _json.dumps(fn(None, **params), default=str).encode("utf-8")
        except Exception as e:  # noqa: BLE001
            logging.debug("dash %s failed: %s", section, e)
            body = b'{"items": [], "note": "This section could not be loaded."}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, name: str):
        """Serve one file from interface/static/ (same origin as the page, so no CORS).

        Only a flat file name with a known extension is accepted - no sub-folders, no ``..`` -
        and the resolved path must stay inside the static folder.
        """
        ctype = _STATIC_TYPES.get(os.path.splitext(name)[1].lower())
        if not ctype or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", name):
            self.send_error(404)
            return
        full = os.path.realpath(os.path.join(STATIC_DIR, name))
        if os.path.dirname(full) != os.path.realpath(STATIC_DIR) or not os.path.isfile(full):
            self.send_error(404)
            return
        try:
            with open(full, "rb") as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # quiet default request logging
        pass


def start_http_server():
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), _AuthedUIHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[Bridge] UI page served at http://localhost:{HTTP_PORT}/ (token embedded)")


# ── UDP → WebSocket relay ────────────────────────────────────────────────────
def udp_listener():
    """Listen for state updates from the Orchestrator and forward to all WS clients.

    Datagrams must carry the per-run token (utils.udp_auth) unless
    FLEXIE_ALLOW_UNSIGNED_UI=1; one bad datagram never stops the loop.
    """
    from utils.udp_auth import decode_ui_datagram, register_ui_port, unregister_ui_port

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # No SO_REUSEADDR: on Windows it lets another process hijack the port.
    sock.bind(("127.0.0.1", ORCHESTRATOR_UDP_OUT))
    register_ui_port(ORCHESTRATOR_UDP_OUT)
    atexit.register(unregister_ui_port, ORCHESTRATOR_UDP_OUT)
    print(f"[Bridge] Listening for Orchestrator UDP on :{ORCHESTRATOR_UDP_OUT}")

    while True:
        try:
            data, _ = sock.recvfrom(65535)
            msg = decode_ui_datagram(data, prefer_file=True)   # a bridge reused by a later run follows the new token
            if msg is None:
                continue
            asyncio.run_coroutine_threadsafe(_broadcast(msg), _loop)
        except Exception as e:
            logging.debug("[interface/web_ui_bridge.py:udp_listener] %s: %s", type(e).__name__, e)


async def _broadcast(msg: str):
    dead = set()
    for ws in list(connected_clients):
        try:
            await ws.send(msg)
        except Exception as _e:
            logging.debug("[interface/web_ui_bridge.py:108] Swallowed exception: %s: %s", type(_e).__name__, _e)
            dead.add(ws)
    connected_clients.difference_update(dead)


# ── WebSocket → UDP relay (with auth handshake) ─────────────────────────────
MAX_AUTH_ATTEMPTS = 3


async def _authenticate(websocket) -> bool:
    """Require AUTH:<token> as the first message(s). Closes socket on failure."""
    for attempt in range(MAX_AUTH_ATTEMPTS):
        try:
            first = await asyncio.wait_for(websocket.recv(), timeout=10)
        except (asyncio.TimeoutError, Exception) as _e:
            logging.debug("[interface/web_ui_bridge.py:122] Swallowed exception: %s: %s", type(_e).__name__, _e)
            return False
        if first == f"AUTH:{AUTH_TOKEN}":
            return True
        print(f"[Bridge] Rejected bad auth attempt #{attempt + 1}")
    return False


async def ws_handler(websocket):
    """Handle messages from the browser and forward to the Orchestrator.

    Until the client authenticates, NOTHING is relayed and nothing is
    broadcast to it — unauthenticated peers are invisible.
    """
    req = getattr(websocket, "request", None)
    headers = getattr(req, "headers", None) or getattr(websocket, "request_headers", None) or {}
    if (headers.get("Host", "") or "").lower() not in ALLOWED_WS_HOSTS or not _origin_allowed(
        headers.get("Origin"), headers.get(WS_TOKEN_HEADER)
    ):
        try:
            await websocket.close(code=4003, reason="origin not allowed")
        except Exception as _e:
            logging.debug("[interface/web_ui_bridge.py:ws_handler] close failed: %s", _e)
        return

    if not await _authenticate(websocket):
        try:
            await websocket.close(code=4001, reason="auth failed")
        except Exception as _e:
            logging.debug("[interface/web_ui_bridge.py:139] Swallowed exception: %s: %s", type(_e).__name__, _e)
            pass
        return

    await websocket.send("AUTH_OK")
    connected_clients.add(websocket)
    print(f"[Bridge] Authenticated browser connected. Total clients: {len(connected_clients)}")
    try:
        async for message in websocket:
            if not _send_udp(message):
                # Tell the browser instead of dropping the command silently.
                try:
                    await websocket.send(
                        "SAY:⚠ Bridge could not reach the orchestrator "
                        "(command not sent) — check the bridge console and that Flexie is running."
                    )
                except Exception as _e:
                    logging.debug("[interface/web_ui_bridge.py:ws_handler] Swallowed exception: %s: %s",
                                  type(_e).__name__, _e)
    except Exception as _e:
        logging.debug("[interface/web_ui_bridge.py:149] Swallowed exception: %s: %s", type(_e).__name__, _e)
        pass
    finally:
        connected_clients.discard(websocket)
        print(f"[Bridge] Browser disconnected. Total clients: {len(connected_clients)}")


def _send_udp(msg: str) -> bool:
    """Relay one command to the orchestrator.

    Returns False when the datagram was NOT sent. FAIL CLOSED: the orchestrator
    rejects any message that does not carry this run's token, so sending an
    unsigned one only produces a silent dead UI — we refuse and tell the browser.
    """
    # Authenticate on the orchestrator control plane (utils/udp_auth.py). The
    # token comes from FLEXIE_UDP_TOKEN (inherited from main.py) or from the
    # per-run .flexie_udp_token file when the bridge is started by hand.
    try:
        from utils.udp_auth import pack as _udp_pack
    except Exception as e:
        print(f"[Bridge] ERROR: utils.udp_auth unavailable ({type(e).__name__}: {e}) — "
              "cannot authenticate, command NOT sent.")
        return False
    try:
        # Re-read the token file each send so a stale env value inherited from an
        # old main.py run cannot get every dashboard command rejected.
        payload = _udp_pack(msg, prefer_file=True)
    except Exception as e:
        print(f"[Bridge] ERROR: cannot sign command ({type(e).__name__}: {e}) — command NOT sent.")
        return False

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(payload.encode("utf-8"), ("127.0.0.1", ORCHESTRATOR_UDP_IN))
        return True
    except OSError as e:
        print(f"[Bridge] ERROR: UDP send failed ({type(e).__name__}: {e}) — is the orchestrator running?")
        return False
    finally:
        sock.close()



# ── Main ─────────────────────────────────────────────────────────────────────
async def main():
    global _loop
    _loop = asyncio.get_event_loop()

    threading.Thread(target=udp_listener, daemon=True).start()
    start_http_server()

    if os.getenv("FLEXIE_UDP_TOKEN"):
        print("[Bridge] UDP token: inherited from FLEXIE_UDP_TOKEN (spawned by main.py).")
    else:
        # Started by hand: fall back to the per-run token file published by
        # main.py so relayed commands are authenticated instead of rejected.
        try:
            from utils.udp_auth import get_token
            get_token()
            print("[Bridge] UDP token: read from .flexie_udp_token (no env var set).")
        except Exception as e:
            print(f"[Bridge] WARNING: no UDP token available ({type(e).__name__}: {e}) — "
                  "the orchestrator will reject relayed commands.")

    if os.getenv("FLEXIE_BRIDGE_NO_BROWSER") != "1":  # the launcher opens the page itself, on demand
        webbrowser.open(f"http://localhost:{HTTP_PORT}/")
        print(f"[Bridge] Opened browser at: http://localhost:{HTTP_PORT}/")

    print(f"[Bridge] WebSocket server running on ws://localhost:{WS_PORT}")
    async with websockets.serve(ws_handler, "127.0.0.1", WS_PORT):
        await asyncio.Future()   # run forever


if __name__ == "__main__":
    asyncio.run(main())
