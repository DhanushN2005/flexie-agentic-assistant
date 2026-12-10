"""MCP server: JSON-RPC lines in, responses out, with a fake Flexie backend. No network, no real files."""
import io
import json

from interface import mcp_server as mcp


class FakeBackend:
    def __init__(self, running=True, dangerous=False, replies=None):
        self.running = running
        self.dangerous = dangerous
        self.sent = []
        self.replies = list(replies or [])
        self.reads = 0

    def health(self):
        return {"status": "ok", "active": True} if self.running else None

    def log_age(self):
        return None

    def pending(self):
        return ["confirm: That action is destructive. Say 'confirm' to proceed."]

    def doctor(self):
        return "All 3 checks passed."

    def route(self, phrase):
        return ("weather", 0.9)

    def is_dangerous(self, text):
        return self.dangerous

    def is_approval(self, text):
        return text.lower() in ("yes", "confirm", "send it")

    def log_offset(self):
        return 100

    def send_command(self, text):
        self.sent.append(text)
        return "api"

    def read_speech_since(self, offset):
        self.reads += 1
        if self.replies:
            return offset + 10, [self.replies.pop(0)]
        return offset, []


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def server(backend=None):
    c = Clock()
    return mcp.FlexieMCPServer(backend or FakeBackend(), sleep=c.sleep, clock=c), c


def run(srv, *msgs):
    lines = "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in msgs)
    out = io.StringIO()
    srv.serve(io.StringIO(lines), out)
    return [json.loads(x) for x in out.getvalue().splitlines()]


def req(mid, method, params=None):
    m = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        m["params"] = params
    return m


def call(mid, name, args=None):
    return req(mid, "tools/call", {"name": name, "arguments": args or {}})


def text_of(resp):
    return resp["result"]["content"][0]["text"]


def test_handshake_list_and_ping():
    srv, _ = server()
    out = run(srv,
              req(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "1"}}),
              {"jsonrpc": "2.0", "method": "notifications/initialized"},
              req(2, "tools/list"), req(3, "ping"))
    assert [r["id"] for r in out] == [1, 2, 3]                  # the notification got no reply
    assert out[0]["result"]["protocolVersion"] == "2025-06-18"
    assert out[0]["result"]["capabilities"]["tools"] == {"listChanged": False}
    names = {t["name"] for t in out[1]["result"]["tools"]}
    assert names == {"flexie_status", "flexie_doctor", "flexie_command", "flexie_route"}
    ro = {t["name"]: t["annotations"]["readOnlyHint"] for t in out[1]["result"]["tools"]}
    assert ro["flexie_command"] is False and ro["flexie_status"] is True
    assert out[2]["result"] == {} and srv.initialized


def test_unknown_version_gets_server_version():
    srv, _ = server()
    out = run(srv, req(1, "initialize", {"protocolVersion": "1999-01-01"}))
    assert out[0]["result"]["protocolVersion"] == mcp.PROTOCOL_VERSION


def test_errors():
    srv, _ = server()
    out = run(srv, "{not json", req(2, "nope"), {"id": 3, "method": "ping"}, call(4, "rm_rf"),
              req(5, "tools/call", {"name": "flexie_route", "arguments": "x"}))
    codes = [r["error"]["code"] for r in out]
    assert codes == [mcp.PARSE_ERROR, mcp.METHOD_NOT_FOUND, mcp.INVALID_REQUEST, mcp.INVALID_PARAMS, mcp.INVALID_PARAMS]


def test_batch():
    srv, _ = server()
    out = run(srv, [req(1, "ping"), {"jsonrpc": "2.0", "method": "notifications/initialized"}, req(2, "ping")])
    assert [r["id"] for r in out[0]] == [1, 2]


def test_status_doctor_route():
    srv, _ = server()
    out = run(srv, call(1, "flexie_status"), call(2, "flexie_doctor"), call(3, "flexie_route", {"phrase": "weather?"}))
    assert "running" in text_of(out[0]) and "Say 'confirm'" in text_of(out[0])
    assert text_of(out[1]) == "All 3 checks passed."
    assert text_of(out[2]) == "weather (confidence 0.90)"


def test_status_when_not_running():
    srv, _ = server(FakeBackend(running=False))
    t = text_of(run(srv, call(1, "flexie_status"))[0])
    assert "does not appear to be running" in t and "No open questions" in t


def test_command_returns_what_flexie_said():
    b = FakeBackend(replies=["It's 22 degrees and sunny."])
    srv, clock = server(b)
    out = run(srv, call(1, "flexie_command", {"command": "what's the   weather"}))
    assert b.sent == ["what's the weather"]
    assert text_of(out[0]) == "It's 22 degrees and sunny." and out[0]["result"]["isError"] is False
    assert clock.t < 5                                            # stopped soon after the reply, not at 15 s


def test_command_no_reply_times_out():
    b = FakeBackend()
    srv, clock = server(b)
    t = text_of(run(srv, call(1, "flexie_command", {"command": "open notepad"}))[0])
    assert "said nothing within 15 s" in t and 15 <= clock.t < 16


def test_dangerous_command_needs_confirm_flag():
    b = FakeBackend(dangerous=True, replies=["That action is destructive. Say 'confirm' to proceed."])
    srv, _ = server(b)
    r = run(srv, call(1, "flexie_command", {"command": "delete my documents"}))[0]
    assert r["result"]["isError"] is True and "Refused" in text_of(r) and b.sent == []
    r = run(srv, call(2, "flexie_command", {"command": "delete my documents", "confirm": "true"}))[0]
    assert r["result"]["isError"] is True and b.sent == []        # only a real boolean true counts
    r = run(srv, call(3, "flexie_command", {"command": "delete my documents", "confirm": True}))[0]
    assert b.sent == ["delete my documents"] and "Say 'confirm'" in text_of(r)


def test_approvals_are_never_sent():
    b = FakeBackend()
    srv, _ = server(b)
    for i, word in enumerate(("yes", "confirm", "send it")):
        r = run(srv, call(i, "flexie_command", {"command": word, "confirm": True}))[0]
        assert r["result"]["isError"] is True
    assert b.sent == []


def test_command_validation():
    srv, _ = server()
    assert run(srv, call(1, "flexie_command", {"command": "  "}))[0]["result"]["isError"]
    assert run(srv, call(2, "flexie_command", {"command": "x" * 2000}))[0]["result"]["isError"]


def test_tool_crash_is_an_error_result_not_a_crash():
    class Boom(FakeBackend):
        def doctor(self):
            raise RuntimeError("kaput")
    srv, _ = server(Boom())
    r = run(srv, call(1, "flexie_doctor"), req(2, "ping"))
    assert r[0]["result"]["isError"] and "kaput" in text_of(r[0]) and r[1]["result"] == {}


def test_real_backend_log_tail(tmp_path):
    log = tmp_path / "activity.log"
    log.write_text("2026-01-01 10:00:00,1 [INFO] Speaking: old\n", encoding="utf-8")
    b = mcp.FlexieBackend(log_path=str(log))
    off = b.log_offset()
    with open(log, "a", encoding="utf-8") as f:
        f.write("2026-01-01 10:00:01,1 [INFO] Routing\n2026-01-01 10:00:02,1 [INFO] Speaking: line one\n"
                "line two\n2026-01-01 10:00:03,1 [INFO] other\n2026-01-01 10:00:04,1 [INFO] Speaking: partial")
    off2, texts = b.read_speech_since(off)
    assert texts == ["line one\nline two"]                        # the unfinished last line waits for its newline
    with open(log, "a", encoding="utf-8") as f:
        f.write("\n")
    assert b.read_speech_since(off2)[1] == ["partial"]


def test_real_backend_dangerous_and_approval_detection():
    b = mcp.FlexieBackend()
    assert b.is_approval("send it") and b.is_approval("yes")
    assert not b.is_approval("what's the weather")
    assert b.is_dangerous("delete all my files")
    assert not b.is_dangerous("what's the weather")
