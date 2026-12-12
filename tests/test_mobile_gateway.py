"""Mobile gateway: pairing, auth, roles, panic switch, rate limits, approvals and the live stream."""
import json
import time

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from interface import mobile_gateway as mg


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "AUDIT_LOG", str(tmp_path / "audit.log"))
    monkeypatch.setattr(mg, "_audit_logger", None)
    store = mg.DeviceStore(str(tmp_path / "store.json"))
    hub = mg.StateHub()
    sent: list[str] = []
    calls: list[tuple[str, str, dict]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content or b"{}")))
        assert request.headers["authorization"].startswith("Bearer ")
        if request.url.path == "/command":
            return httpx.Response(200, json={"status": "queued"})
        if request.url.path == "/api/flexie/status":
            return httpx.Response(200, json={"mode": "general", "active": True})
        if request.url.path == "/api/flexie/jobs":
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(404)

    app = mg.create_app(store=store, hub=hub, udp_send=sent.append, listen_udp=False,
                        allowed_hosts=["testserver"], http_transport=httpx.MockTransport(upstream))
    with TestClient(app, client=("192.168.1.50", 50000)) as client:
        yield type("Env", (), {"client": client, "store": store, "hub": hub, "sent": sent,
                               "calls": calls, "audit": tmp_path / "audit.log"})


def pair(env, role="control", name="pixel"):
    code = env.store.new_pairing_code(role)
    r = env.client.post("/m/pair", json={"code": code, "device_name": name})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


# ── pairing ──
def test_pairing_flow_and_single_use(env):
    code = env.store.new_pairing_code()
    r = env.client.post("/m/pair", json={"code": code.lower().replace("-", " "), "device_name": "pixel"})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "control" and "." in body["token"]
    assert env.client.post("/m/pair", json={"code": code}).status_code == 401   # single use
    assert env.client.get("/m/me", headers=auth(body["token"])).json()["name"] == "pixel"


def test_token_is_stored_hashed(env):
    token = pair(env)
    raw = open(env.store.path, encoding="utf-8").read()
    assert token.split(".", 1)[1] not in raw


def test_expired_code_rejected(env):
    code = env.store.new_pairing_code(ttl=30)
    data = env.store._load()
    data["pairing"]["expires"] = time.time() - 1
    env.store._save(data)
    assert env.client.post("/m/pair", json={"code": code}).status_code == 401


def test_pairing_locks_out_after_repeated_failures(env):
    real = env.store.new_pairing_code()
    for _ in range(mg.PAIR_MAX_FAILS):
        assert env.client.post("/m/pair", json={"code": "WRONG-CODE"}).status_code == 401
    # locked: even the correct code is refused, and the guessed-at code is burned
    assert env.client.post("/m/pair", json={"code": real}).status_code == 429


# ── auth ──
@pytest.mark.parametrize("hdrs", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer a.b"},
                                  {"Authorization": "Basic abc"}])
def test_endpoints_require_valid_token(env, hdrs):
    for method, path in (("get", "/m/status"), ("get", "/m/me"), ("get", "/m/jobs"),
                         ("post", "/m/command"), ("post", "/m/approve")):
        r = getattr(env.client, method)(path, headers=hdrs, **({"json": {"command": "x", "request_id": "r1"}}
                                                              if method == "post" else {}))
        assert r.status_code == 401, (path, r.status_code)


def test_revoked_device_loses_access(env):
    token = pair(env)
    dev_id = token.split(".")[0]
    assert env.client.get("/m/me", headers=auth(token)).status_code == 200
    assert env.store.revoke(dev_id)
    assert env.client.get("/m/me", headers=auth(token)).status_code == 401


def test_expired_device_token_rejected(env):
    token = pair(env)
    data = env.store._load()
    data["devices"][token.split(".")[0]]["expires"] = time.time() - 1
    env.store._save(data)
    assert env.client.get("/m/me", headers=auth(token)).status_code == 401


def test_panic_switch_blocks_everything_instantly(env):
    token = pair(env)
    env.store.set_disabled(True)
    assert env.client.get("/m/status", headers=auth(token)).status_code == 503
    assert env.client.post("/m/pair", json={"code": "x"}).status_code == 503
    assert env.client.get("/m/health").json()["enabled"] is False
    env.store.set_disabled(False)
    assert env.client.get("/m/status", headers=auth(token)).status_code == 200


def test_logout_revokes_own_device(env):
    token = pair(env)
    assert env.client.post("/m/logout", headers=auth(token)).status_code == 200
    assert env.client.get("/m/me", headers=auth(token)).status_code == 401


def test_unknown_host_rejected(env):
    r = env.client.get("/m/health", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_no_http_admin_surface(env):
    for path in ("/m/devices", "/m/panic", "/m/revoke", "/m/pair/new", "/docs", "/openapi.json"):
        assert env.client.get(path).status_code in (404, 405)


# ── commands / roles ──
def test_command_is_proxied_and_audited(env):
    token = pair(env)
    r = env.client.post("/m/command", headers=auth(token), json={"command": "  what time is it  "})
    assert r.status_code == 200 and r.json() == {"status": "queued"}
    assert env.calls[-1] == ("POST", "/command", {"command": "what time is it"})
    log = env.audit.read_text(encoding="utf-8")
    assert "COMMAND" in log and "what time is it" in log and token not in log


def test_empty_and_oversized_commands_rejected(env):
    token = pair(env)
    assert env.client.post("/m/command", headers=auth(token), json={"command": "   "}).status_code == 400
    big = "x" * (mg.MAX_COMMAND_LEN + 1)
    assert env.client.post("/m/command", headers=auth(token), json={"command": big}).status_code == 422


def test_view_only_device_cannot_control(env):
    token = pair(env, role="view")
    assert env.client.get("/m/status", headers=auth(token)).status_code == 200
    assert env.client.post("/m/command", headers=auth(token), json={"command": "hi"}).status_code == 403
    assert env.client.post("/m/approve", headers=auth(token), json={"request_id": "r1"}).status_code == 403
    assert env.sent == []


def test_command_rate_limit(env):
    token = pair(env)
    codes = [env.client.post("/m/command", headers=auth(token), json={"command": "hi"}).status_code
             for _ in range(25)]
    assert codes[:20] == [200] * 20 and 429 in codes[20:]


def test_status_reports_offline_when_flexie_down(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "AUDIT_LOG", str(tmp_path / "a.log"))
    monkeypatch.setattr(mg, "_audit_logger", None)

    def down(request):
        raise httpx.ConnectError("refused")

    store = mg.DeviceStore(str(tmp_path / "s.json"))
    app = mg.create_app(store=store, listen_udp=False, allowed_hosts=["testserver"],
                        http_transport=httpx.MockTransport(down))
    with TestClient(app, client=("192.168.1.50", 50000)) as c:
        token = c.post("/m/pair", json={"code": store.new_pairing_code()}).json()["token"]
        body = c.get("/m/status", headers=auth(token)).json()
        assert body["online"] is False and body["flexie"] is None
        assert c.post("/m/command", headers=auth(token), json={"command": "hi"}).status_code == 502


# ── approvals ──
def test_approve_and_reject_send_signed_udp(env):
    token = pair(env)
    assert env.client.post("/m/approve", headers=auth(token), json={"request_id": "abc-123"}).status_code == 200
    assert env.client.post("/m/reject", headers=auth(token), json={"request_id": "abc-123"}).status_code == 200
    assert env.sent == ["CONFIRM:abc-123", "REJECT:abc-123"]


@pytest.mark.parametrize("bad", ["", "a b", "x:SETTINGS", "id\nDELETE_PREF:x", "../x", "a" * 129])
def test_approval_id_cannot_inject_udp_messages(env, bad):
    token = pair(env)
    assert env.client.post("/m/approve", headers=auth(token), json={"request_id": bad}).status_code in (400, 422)
    assert env.sent == []


# ── stream ──
def test_hub_whitelists_tags_and_tracks_pending_approval():
    hub = mg.StateHub()
    hub.publish("SETTINGS", '{"api_key": "secret"}')
    hub.publish("PREFS", "x")
    assert list(hub.history) == []
    hub.publish("APPROVAL_REQUEST", json.dumps({"id": "r1", "action": "delete"}))
    assert hub.pending_approval["id"] == "r1"
    hub.publish("APPROVAL_RESOLVED", "approved")
    assert hub.pending_approval is None
    assert [e["tag"] for e in hub.history] == ["APPROVAL_REQUEST", "APPROVAL_RESOLVED"]


def test_stream_requires_auth_and_delivers_events(env):
    with pytest.raises(WebSocketDisconnect):
        with env.client.websocket_connect("/m/stream") as ws:
            ws.send_text(json.dumps({"auth": "bad.token"}))
            ws.receive_json()
    token = pair(env)
    env.hub.publish("STATE", "thinking")
    with env.client.websocket_connect("/m/stream") as ws:
        ws.send_text(json.dumps({"auth": token}))
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["role"] == "control"
        assert hello["history"][0]["value"] == "thinking"
        env.hub.publish("SAY", "hello there")
        # events are queued on the loop that owns the hub, so poll briefly
        ev = ws.receive_json()
        assert ev["tag"] == "SAY" and ev["value"] == "hello there"


def test_stream_refused_when_panicking(env):
    token = pair(env)
    env.store.set_disabled(True)
    with pytest.raises(WebSocketDisconnect):
        with env.client.websocket_connect("/m/stream") as ws:
            ws.send_text(json.dumps({"auth": token}))
            ws.receive_json()


# ── CLI ──
def test_cli_refuses_public_bind(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mg, "STORE_FILE", str(tmp_path / "s.json"))
    assert mg.main(["serve", "--host", "0.0.0.0"]) == 2
    assert "Refusing" in capsys.readouterr().out


def test_cli_pair_devices_revoke(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "s.json")
    monkeypatch.setattr(mg.DeviceStore, "__init__", lambda self, p=path: _init(self, p))
    mg.main(["pair", "--role", "view", "--ttl", "60"])
    out = capsys.readouterr().out
    assert "view" in out and "-" in out
    store = mg.DeviceStore(path)
    code = store.new_pairing_code("control")
    _id, token, _ = store.redeem(code, "tab")
    mg.main(["devices"])
    assert "tab" in capsys.readouterr().out
    mg.main(["revoke", _id])
    assert store.authenticate(token) is None
    mg.main(["panic", "on"])
    assert store.is_disabled()


def _init(self, path):
    import threading
    self.path = path
    self._lock = threading.RLock()
    self._fail_times = []
    self._locked_until = 0.0
    self._seen_written = {}


# ── phone web app (PWA) ──
def test_web_app_is_served_with_strict_csp(env):
    r = env.client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    for path, ctype in (("/app.js", "javascript"), ("/style.css", "css"), ("/sw.js", "javascript"),
                        ("/manifest.json", "manifest"), ("/icon-192.png", "png"), ("/icon-512.png", "png")):
        r = env.client.get(path)
        assert r.status_code == 200 and ctype in r.headers["content-type"], path
    assert env.client.get("/sw.js").headers["cache-control"] == "no-store"


def test_web_app_files_cannot_be_traversed(env):
    for path in ("/../mobile_gateway.py", "/..%2fmobile_gateway.py", "/app.js/../../utils/config.py", "/.flexie_mobile.json",
                 "/interface/mobile/app.js"):
        assert env.client.get(path).status_code == 404, path


def test_web_app_has_no_inline_code_and_renders_safely():
    import os
    d = mg.MOBILE_DIR
    html = open(os.path.join(d, "index.html"), encoding="utf-8").read()
    js = open(os.path.join(d, "app.js"), encoding="utf-8").read()
    assert "<script>" not in html and " onclick=" not in html and "style=" not in html
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    manifest = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    sizes = {i["sizes"] for i in manifest["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for i in manifest["icons"]:
        assert os.path.isfile(os.path.join(d, i["src"].lstrip("/")))


# ── LAN mode: private-network filter, local CA, real TLS ──
@pytest.mark.parametrize("host,expected", [
    ("192.168.1.20", True), ("10.1.2.3", True), ("172.16.5.5", True), ("172.31.255.1", True), ("127.0.0.1", True),
    ("::1", True), ("fe80::1%eth0", True), ("::ffff:192.168.0.9", True),
    ("8.8.8.8", False), ("172.32.0.1", False), ("100.64.0.1", False), ("2001:db8::1", False), ("::ffff:8.8.8.8", False),
    ("", False), (None, False), ("testclient", False), ("evil.com", False)])
def test_is_private_host(host, expected):
    assert mg.is_private_host(host) is expected


def test_public_clients_are_refused_before_anything_else(tmp_path):
    store = mg.DeviceStore(str(tmp_path / "s.json"))
    app = mg.create_app(store=store, listen_udp=False, allowed_hosts=["testserver"])
    with TestClient(app, client=("8.8.8.8", 40000)) as c:
        assert c.get("/m/health").status_code == 403
        assert c.get("/").status_code == 403
        assert c.post("/m/pair", json={"code": "x"}).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/m/stream"):
                pass


def test_generate_certs_and_real_tls_handshake(tmp_path):
    import socket
    import ssl
    import threading
    info = mg.generate_certs(str(tmp_path / "certs"), ips=["192.168.77.5"])
    assert info["ips"] == ["192.168.77.5", "127.0.0.1"]
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(info["crt"], info["key"])
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)
    port = lsock.getsockname()[1]
    got = {}

    def serve():
        conn, _ = lsock.accept()
        try:
            with srv_ctx.wrap_socket(conn, server_side=True) as tls:
                got["data"] = tls.recv(5)
                tls.sendall(b"pong!")
        except Exception as e:  # noqa: BLE001
            got["err"] = e

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    ctx = ssl.create_default_context(cafile=info["ca_crt"])        # trusts ONLY our CA
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
            tls.sendall(b"ping!")
            assert tls.recv(5) == b"pong!"
    t.join(5)
    assert got.get("data") == b"ping!"


def test_server_cert_is_untrusted_without_our_ca(tmp_path):
    import socket
    import ssl
    import threading
    info = mg.generate_certs(str(tmp_path / "certs"), ips=[])
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(info["crt"], info["key"])
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)

    def serve():
        conn, _ = lsock.accept()
        try:
            srv_ctx.wrap_socket(conn, server_side=True)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=serve, daemon=True).start()
    with socket.create_connection(("127.0.0.1", lsock.getsockname()[1]), timeout=5) as raw:
        with pytest.raises(ssl.SSLCertVerificationError):
            ssl.create_default_context().wrap_socket(raw, server_hostname="127.0.0.1")


def test_ca_is_name_constrained_to_private_ranges(tmp_path):
    from cryptography import x509
    info = mg.generate_certs(str(tmp_path / "certs"), ips=["10.0.0.7"])
    ca = x509.load_pem_x509_certificate(open(info["ca_crt"], "rb").read())
    nc = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert nc.critical
    nets = {str(g.value) for g in nc.value.permitted_subtrees}
    assert "192.168.0.0/16" in nets and "10.0.0.0/8" in nets and "0.0.0.0/0" not in nets
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.path_length == 0


def test_public_ips_are_never_put_in_the_certificate(tmp_path):
    info = mg.generate_certs(str(tmp_path / "certs"), ips=["8.8.8.8", "192.168.1.9"])
    assert "8.8.8.8" not in info["ips"] and "192.168.1.9" in info["ips"]


def test_reissue_keeps_the_same_ca(tmp_path):
    d = str(tmp_path / "certs")
    a = mg.generate_certs(d, ips=["192.168.1.9"])
    b = mg.generate_certs(d, ips=["192.168.1.10"])
    assert a["ca_fingerprint"] == b["ca_fingerprint"] and b["ips"][0] == "192.168.1.10"
    c = mg.generate_certs(d, ips=["192.168.1.10"], new_ca=True)
    assert c["ca_fingerprint"] != a["ca_fingerprint"]


def test_cli_lan_requires_certificate(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mg, "CERT_DIR", str(tmp_path / "none"))
    assert mg.main(["serve", "--lan"]) == 2
    assert "cert" in capsys.readouterr().out


# ── crypto posture / TLS 1.3 only ──
def test_pq_status_reflects_the_linked_openssl(monkeypatch):
    for ver, info, eol, hybrid in (("OpenSSL 1.1.1q  5 Jul 2022", (1, 1, 1, 17, 15), True, False),
                                   ("OpenSSL 3.0.15 3 Sep 2024", (3, 0, 15, 0, 15), False, False),
                                   ("OpenSSL 3.5.4 30 Sep 2025", (3, 5, 4, 0, 15), False, True),
                                   ("LibreSSL 3.9.0", (3, 9, 0, 0, 15), False, False)):
        monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION", ver)
        monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION_INFO", info)
        st = mg.pq_status()
        assert (st["openssl_eol"], st["hybrid_kex"]) == (eol, hybrid), ver


def test_security_report_is_honest_about_what_is_not_quantum_safe(monkeypatch):
    monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION", "OpenSSL 1.1.1q  5 Jul 2022")
    monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION_INFO", (1, 1, 1, 17, 15))
    old = mg.security_report()
    assert "classical ECDHE only" in old and "end of life" in old and "harvest now" in old.lower()
    assert "No system is 'unbreakable'" in old and "ECDSA P-256" in old and "SHA-256" in old
    monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION", "OpenSSL 3.5.4 30 Sep 2025")
    monkeypatch.setattr(mg.ssl, "OPENSSL_VERSION_INFO", (3, 5, 4, 0, 15))
    new = mg.security_report()
    assert "ML-KEM-768 is offered" in new and "classical ECDHE only" not in new


def test_lan_mode_enforces_tls13_minimum(tmp_path, monkeypatch):
    import uvicorn
    d = str(tmp_path / "certs")
    monkeypatch.setattr(mg, "CERT_DIR", d)
    mg.generate_certs(d, ips=["192.168.1.8"])
    seen = {}

    class FakeServer:
        def __init__(self, config):
            seen["min"] = config.ssl.minimum_version
            seen["host"] = config.host

        def run(self):
            seen["ran"] = True

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(mg, "lan_ips", lambda: ["192.168.1.8"])
    assert mg.main(["serve", "--lan", "--port", "8791"]) == 0
    assert seen["min"] == mg.ssl.TLSVersion.TLSv1_3 and seen["ran"] and seen["host"] == "0.0.0.0"


def test_a_tls12_client_is_refused_by_a_tls13_only_server(tmp_path):
    import socket
    import ssl
    import threading
    info = mg.generate_certs(str(tmp_path / "c"), ips=[])
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain(info["crt"], info["key"])
    srv.minimum_version = ssl.TLSVersion.TLSv1_3
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)

    def serve():
        conn, _ = lsock.accept()
        try:
            srv.wrap_socket(conn, server_side=True)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=serve, daemon=True).start()
    cli = ssl.create_default_context(cafile=info["ca_crt"])
    cli.maximum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection(("127.0.0.1", lsock.getsockname()[1]), timeout=5) as raw:
        with pytest.raises(ssl.SSLError):
            cli.wrap_socket(raw, server_hostname="127.0.0.1")


def test_device_tokens_expire_on_the_configured_short_schedule(env):
    assert mg.DEVICE_TTL_DAYS == 30
    token = pair(env)
    dev = env.store.authenticate(token)
    assert abs((dev["expires"] - dev["created"]) - 30 * 86400) < 5


def test_cli_security_prints_report(capsys):
    assert mg.main(["security"]) == 0
    assert "cryptographic posture" in capsys.readouterr().out
