"""Flexie as an MCP server, so Claude Desktop, VS Code or another agent can use the running Flexie.

Run:  python -m interface.mcp_server        (from the flexie_v2 folder)

Speaks JSON-RPC 2.0 Model Context Protocol over stdio (one JSON message per line), with no dependency:
``initialize``, ``notifications/initialized``, ``ping``, ``tools/list`` and ``tools/call``.
JSON-RPC request/response handling with readOnly/destructive tool hints.

Tools:
  flexie_status   (read)   is Flexie running, and what questions is it waiting on
  flexie_doctor   (read)   the self-check summary (core.doctor)
  flexie_route    (read)   which intent a phrase would route to (core.router)
  flexie_command  (write)  send a command to the running Flexie and return what it said

Safety: flexie_command refuses commands that the danger gate flags unless ``confirm`` is true, and even then the
Flexie controller still asks the user on the PC. It never sends a bare approval ("yes", "confirm", "send it"), so an
MCP client can never answer a question that is meant for the person at the PC. Commands travel only over the
authenticated local channels (bearer-token REST API on 127.0.0.1:8768, or signed UDP to 127.0.0.1:9887).

stdout carries protocol messages only; every log line goes to stderr.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

logger = logging.getLogger("Flexie.MCP")

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "flexie", "version": "1.0.0"}

API_URL = os.getenv("FLEXIE_API_URL", "http://127.0.0.1:8768")
UDP_ADDR = ("127.0.0.1", 9887)
REPLY_WAIT = 15.0
MAX_COMMAND = 1000

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

_SEND_IT = re.compile(r"^\s*(?:ok(?:ay)?[, ]+)?send(?: it| that)?(?: now)?\s*[.!]*\s*$", re.I)
_LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
_SPEAKING = "] Speaking: "

TOOLS = [
    {"name": "flexie_status",
     "description": "Is the Flexie voice assistant running on this PC, and is it waiting on a question "
                    "(a confirmation, an email to send, a missing detail)?",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}},
    {"name": "flexie_doctor",
     "description": "Run Flexie's self-checks (Python, models, keys, ports, disk) and return the summary.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}},
    {"name": "flexie_route",
     "description": "Show which Flexie intent a phrase would be routed to, with the confidence. Runs nothing.",
     "inputSchema": {"type": "object", "properties": {"phrase": {"type": "string", "maxLength": MAX_COMMAND}},
                     "required": ["phrase"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}},
    {"name": "flexie_command",
     "description": "Send a spoken-style command to the running Flexie (e.g. 'what's the weather', 'open notepad') "
                    "and return what Flexie said within 15 seconds. Risky commands (delete, send, buy...) are "
                    "refused unless confirm is true, and Flexie then still asks the user on the PC.",
     "inputSchema": {"type": "object",
                     "properties": {"command": {"type": "string", "maxLength": MAX_COMMAND},
                                    "confirm": {"type": "boolean", "default": False}},
                     "required": ["command"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
]


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------------------------------------- backend
class FlexieBackend:
    """Everything that touches the real Flexie. Tests replace it with a fake."""

    def __init__(self, api_url: str = API_URL, udp_addr=UDP_ADDR, log_path: str | None = None):
        self.api_url = api_url.rstrip("/")
        self.udp_addr = udp_addr
        self._log_path = log_path

    # -- files
    def log_path(self) -> str:
        if self._log_path:
            return self._log_path
        try:
            from utils.paths import data_file
            cand = data_file("flexie_activity.log")
            if os.path.exists(cand):
                return cand
        except Exception:  # noqa: BLE001
            pass
        return os.path.join(_project_root(), "flexie_activity.log")

    def _token(self) -> str:
        from utils.udp_auth import get_token
        return get_token(prefer_file=True)

    # -- http
    def _http(self, method: str, path: str, body: dict | None = None, auth: bool = False, timeout: float = 3.0):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.api_url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", f"Bearer {self._token()}")
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback only
            return r.status, json.loads(r.read().decode("utf-8") or "{}")

    def health(self) -> dict | None:
        try:
            code, body = self._http("GET", "/health")
            return body if code == 200 else None
        except Exception:  # noqa: BLE001
            return None

    def log_age(self) -> float | None:
        try:
            return max(0.0, time.time() - os.path.getmtime(self.log_path()))
        except OSError:
            return None

    def pending(self) -> list[str]:
        """Best-effort view of open questions from outside the Flexie process (see core/pending.py)."""
        out = []
        # a confirmation prompt that was the last thing said, under a minute ago
        for _ts, text in self.recent_speech(max_age=60.0):
            if "Say 'confirm'" in text:
                out = [f"confirm: {text}"]
            else:
                out = []
        try:
            from core.persist_state import FILE_NAME
            from utils.paths import data_file
            with open(data_file(FILE_NAME), encoding="utf-8") as f:
                st = json.load(f)
            saved = float(st.get("saved", 0))
            d = st.get("mail_draft")
            if isinstance(d, dict) and time.time() - saved + float(d.get("_age", 0)) < 180:
                out.append(f"mail_draft: send the email to {d.get('to', '?')} (subject: {d.get('subject') or 'none'})?")
            a = st.get("agent_pending")
            if isinstance(a, dict) and time.time() - saved + float(a.get("_age", 0)) < 180:
                asked = next((t[len("ASSISTANT_ASKED: "):] for t in reversed(a.get("transcript") or [])
                              if isinstance(t, str) and t.startswith("ASSISTANT_ASKED: ")), "waiting for an answer")
                out.append(f"agent_question: {asked}")
        except (OSError, ValueError, TypeError):
            pass
        return out

    # -- log tail
    def log_offset(self) -> int:
        try:
            return os.path.getsize(self.log_path())
        except OSError:
            return 0

    def read_speech_since(self, offset: int) -> tuple[int, list[str]]:
        """New 'Speaking:' lines after ``offset``. Returns (new offset, texts)."""
        path = self.log_path()
        try:
            size = os.path.getsize(path)
            if size < offset:                                 # rotated
                offset = 0
            with open(path, "rb") as f:
                f.seek(offset)
                chunk = f.read(256 * 1024)
        except OSError:
            return offset, []
        end = chunk.rfind(b"\n")
        if end < 0:
            return offset, []
        texts: list[str] = []
        cur = None
        for line in chunk[:end].decode("utf-8", errors="replace").splitlines():
            if _LOG_LINE.match(line):
                if cur is not None:
                    texts.append(cur)
                    cur = None
                i = line.find(_SPEAKING)
                if i >= 0:
                    cur = line[i + len(_SPEAKING):]
            elif cur is not None:
                cur += "\n" + line
        if cur is not None:
            texts.append(cur)
        return offset + end + 1, texts

    def recent_speech(self, max_age: float = 60.0) -> list[tuple[float, str]]:
        path = self.log_path()
        try:
            size = os.path.getsize(path)
            start = max(0, size - 32 * 1024)
            with open(path, "rb") as f:
                f.seek(start)
                lines = f.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            return []
        out = []
        now = time.time()
        for line in lines:
            i = line.find(_SPEAKING)
            if i < 0 or not _LOG_LINE.match(line):
                continue
            try:
                ts = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            if now - ts <= max_age:
                out.append((ts, line[i + len(_SPEAKING):]))
        return out

    # -- commands
    def send_command(self, text: str) -> str:
        """Deliver ``text``. Returns the channel used ("api" or "udp"); raises when both fail."""
        try:
            code, _ = self._http("POST", "/api/flexie/commands", {"command": text}, auth=True)
            if code == 200:
                return "api"
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RuntimeError("Flexie's command queue is full; try again shortly") from None
            logger.info("REST API refused the command (HTTP %s); trying UDP", e.code)
        except Exception as e:  # noqa: BLE001
            logger.info("REST API unavailable (%s); trying UDP", type(e).__name__)
        from utils.udp_auth import pack
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(pack(text, prefer_file=True).encode("utf-8"), self.udp_addr)
        return "udp"

    # -- local, in this process
    def doctor(self) -> str:
        from core import doctor
        checks = doctor.run_checks()
        lines = [doctor.summary_text(checks)]
        for c in checks:
            line = f"[{c.status}] {c.name}: {c.detail}"
            if c.fix:
                line += f" (fix: {c.fix})"
            lines.append(line)
        return "\n".join(lines)

    def route(self, phrase: str) -> tuple[str, float]:
        from core.router import IntentRouter
        intent, conf = IntentRouter().route(phrase)
        return str(intent), float(conf)

    def is_dangerous(self, text: str) -> bool:
        from core.danger_gate import DangerGate
        return bool(DangerGate().detect(text))

    def is_approval(self, text: str) -> bool:
        from core.danger_gate import DangerGate
        return bool(DangerGate().is_confirmation(text)) or bool(_SEND_IT.match(text))


# ------------------------------------------------------------------------------------------------- server
class FlexieMCPServer:
    def __init__(self, backend: FlexieBackend | None = None, reply_wait: float = REPLY_WAIT,
                 sleep=time.sleep, clock=time.monotonic):
        self.backend = backend or FlexieBackend()
        self.reply_wait = reply_wait
        self._sleep = sleep
        self._clock = clock
        self.initialized = False

    # -- JSON-RPC plumbing
    @staticmethod
    def _result(mid, result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _error(mid, code, message):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def handle_line(self, line: str):
        """One line in, a response object (or list, or None) out."""
        line = (line or "").strip()
        if not line:
            return None
        try:
            msg = json.loads(line)
        except ValueError:
            return self._error(None, PARSE_ERROR, "Parse error")
        if isinstance(msg, list):
            if not msg:
                return self._error(None, INVALID_REQUEST, "Empty batch")
            out = [r for r in (self.handle(m) for m in msg) if r is not None]
            return out or None
        return self.handle(msg)

    def handle(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            mid = msg.get("id") if isinstance(msg, dict) else None
            if isinstance(msg, dict) and "method" not in msg and ("result" in msg or "error" in msg):
                return None                                 # a response to something we never asked: ignore
            return self._error(mid, INVALID_REQUEST, "Invalid Request")
        method = msg["method"]
        is_note = "id" not in msg
        mid = msg.get("id")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return None if is_note else self._error(mid, INVALID_PARAMS, "params must be an object")
        try:
            if method == "initialize":
                res = self._initialize(params)
            elif method in ("notifications/initialized", "initialized"):
                self.initialized = True
                return None
            elif method.startswith("notifications/"):
                return None
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                res = {"tools": TOOLS}
            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                if not isinstance(name, str) or not isinstance(args, dict):
                    return None if is_note else self._error(mid, INVALID_PARAMS, "name and arguments are required")
                if name not in {t["name"] for t in TOOLS}:
                    return None if is_note else self._error(mid, INVALID_PARAMS, f"Unknown tool: {name}")
                res = self.call_tool(name, args)
            else:
                return None if is_note else self._error(mid, METHOD_NOT_FOUND, f"Method not found: {method}")
        except Exception as e:  # noqa: BLE001
            logger.exception("MCP %s failed", method)
            return None if is_note else self._error(mid, INTERNAL_ERROR, f"{type(e).__name__}: {str(e)[:200]}")
        return None if is_note else self._result(mid, res)

    def _initialize(self, params: dict) -> dict:
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        return {"protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "Tools for the Flexie voice assistant running on this PC. Use flexie_status first; "
                                "flexie_command sends a command and returns what Flexie said."}

    # -- tools
    @staticmethod
    def _text(text: str, error: bool = False) -> dict:
        return {"content": [{"type": "text", "text": text}], "isError": bool(error)}

    def call_tool(self, name: str, args: dict) -> dict:
        try:
            return getattr(self, "_tool_" + name)(args)
        except Exception as e:  # noqa: BLE001
            logger.exception("tool %s failed", name)
            return self._text(f"{name} failed: {type(e).__name__}: {str(e)[:200]}", error=True)

    def _tool_flexie_status(self, args: dict) -> dict:
        b = self.backend
        h = b.health()
        if h is not None:
            running = f"Flexie is running (API reachable; {'listening' if h.get('active') else 'idle'})."
        else:
            age = b.log_age()
            if age is not None and age < 120:
                running = "Flexie seems to be running (recent activity), but its REST API on port 8768 is not reachable."
            else:
                running = "Flexie does not appear to be running."
        pend = b.pending() if (h is not None or "seems" in running) else []
        lines = [running]
        lines.append("Waiting on: " + "; ".join(pend) if pend else "No open questions.")
        return self._text("\n".join(lines))

    def _tool_flexie_doctor(self, args: dict) -> dict:
        return self._text(self.backend.doctor())

    def _tool_flexie_route(self, args: dict) -> dict:
        phrase = args.get("phrase")
        if not isinstance(phrase, str) or not phrase.strip():
            return self._text("phrase is required", error=True)
        intent, conf = self.backend.route(phrase[:MAX_COMMAND])
        return self._text(f"{intent} (confidence {conf:.2f})")

    def _tool_flexie_command(self, args: dict) -> dict:
        cmd = args.get("command")
        confirm = args.get("confirm", False) is True
        if not isinstance(cmd, str) or not cmd.strip():
            return self._text("command is required", error=True)
        cmd = " ".join(cmd.split())
        if len(cmd) > MAX_COMMAND:
            return self._text(f"command is too long (max {MAX_COMMAND} characters)", error=True)
        b = self.backend
        if b.is_approval(cmd):
            return self._text("Refused: approvals and 'send it' must be given by the user at the PC, not over MCP.",
                              error=True)
        if b.is_dangerous(cmd) and not confirm:
            return self._text("Refused: Flexie's danger gate flags this command as destructive or irreversible. "
                              "Ask the user, then call again with confirm=true. Flexie will still ask them on the PC.",
                              error=True)
        offset = b.log_offset()
        channel = b.send_command(cmd)
        replies: list[str] = []
        deadline = self._clock() + self.reply_wait
        last_new = None
        while self._clock() < deadline:
            self._sleep(0.4)
            offset, new = b.read_speech_since(offset)
            if new:
                replies.extend(new)
                last_new = self._clock()
            elif last_new is not None and self._clock() - last_new > 1.5:
                break
        if replies:
            return self._text("\n".join(replies))
        return self._text(f"Sent to Flexie (via {channel}), but it said nothing within {self.reply_wait:.0f} s. "
                          "It may still be working; check flexie_status.")

    # -- loop
    def serve(self, stdin, stdout) -> None:
        for line in stdin:
            resp = self.handle_line(line)
            if resp is None:
                continue
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> int:
    root = _project_root()
    if root not in sys.path:
        sys.path.insert(0, root)
    proto_out = sys.stdout
    sys.stdout = sys.stderr                                  # stray prints from imports must never corrupt the protocol
    logging.basicConfig(stream=sys.stderr, level=os.getenv("FLEXIE_MCP_LOG", "WARNING").upper(),
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        stdin = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
        out = open(proto_out.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    except (OSError, ValueError, AttributeError):
        stdin, out = sys.stdin, proto_out
    FlexieMCPServer().serve(stdin, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
