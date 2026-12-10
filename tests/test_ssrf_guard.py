"""SSRF guard (core/security/ssrf.py) and its call sites (agent tools, browser navigate). No network."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.security import ssrf
from core.security.ssrf import guard, in_model_origin, is_safe_url, model_origin

PUBLIC = lambda host: ["93.184.216.34"]          # noqa: E731  fake resolver: a public address
PRIVATE = lambda host: ["10.1.2.3"]              # noqa: E731
FAILS = lambda host: None                        # noqa: E731


@pytest.mark.parametrize("url", [
    "http://localhost:8080/", "http://127.0.0.1/", "http://127.9.9.9", "http://10.0.0.5/admin", "http://172.16.3.4",
    "http://172.31.255.255", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]:80/",
    "http://[fd00::1]/", "http://[fe80::1]/", "http://0.0.0.0:8000", "http://[::ffff:127.0.0.1]/",
    "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/", "http://127.1/", "http://0xa9fea9fe/",
    "http://metadata.google.internal/", "http://printer.local/", "http://foo.localhost/",
])
def test_private_and_disguised_hosts_are_blocked(url):
    ok, why = is_safe_url(url, resolver=PUBLIC)
    assert not ok and why


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "javascript:alert(1)", "ftp://example.com/x",
                                 "data:text/html,hi", "chrome://settings"])
def test_only_http_and_https(url):
    assert is_safe_url(url, resolver=PUBLIC)[0] is False


def test_credentials_in_url_are_blocked():
    ok, why = is_safe_url("https://user:pass@example.com/", resolver=PUBLIC)
    assert not ok and "credential" in why
    assert is_safe_url("https://user@example.com/", resolver=PUBLIC)[0] is False


def test_public_urls_pass_and_bare_domains_are_understood():
    assert is_safe_url("https://example.com/path?q=1", resolver=PUBLIC) == (True, "")
    assert is_safe_url("example.com/docs", resolver=PUBLIC) == (True, "")
    assert is_safe_url("http://8.8.8.8/", resolver=PUBLIC) == (True, "")


def test_hostname_resolving_to_private_is_blocked_and_resolution_failure_allowed(caplog):
    assert is_safe_url("https://rebind.example.com/", resolver=PRIVATE)[0] is False
    with caplog.at_level("INFO", logger="Flexie.SSRF"):
        assert is_safe_url("https://no-such-host.example/", resolver=FAILS) == (True, "")
    assert "could not resolve" in caplog.text


def test_resolver_times_out(monkeypatch):
    import time as _t

    def slow(*a, **k):
        _t.sleep(1.0)
        return []
    monkeypatch.setattr(ssrf.socket, "getaddrinfo", slow)
    t0 = _t.monotonic()
    assert ssrf._resolve("slow.example", timeout=0.1) is None
    assert _t.monotonic() - t0 < 0.9


def test_allow_private_keeps_scheme_and_credential_checks():
    assert is_safe_url("http://localhost:3000", allow_private=True) == (True, "")
    assert is_safe_url("file:///etc/passwd", allow_private=True)[0] is False
    assert is_safe_url("http://a:b@localhost/", allow_private=True)[0] is False


def test_guard_only_strict_for_model_originated_urls():
    assert guard("http://localhost:3000") == (True, "")                   # the user's own URL: unchanged
    assert not in_model_origin()
    with model_origin("search the web for cats"):
        assert in_model_origin()
        assert guard("http://169.254.169.254/latest", resolver=PUBLIC)[0] is False
        assert guard("http://localhost:3000", resolver=PUBLIC)[0] is False
        assert guard("https://example.com", resolver=PUBLIC) == (True, "")
    assert not in_model_origin()


def test_guard_allows_a_private_host_the_user_named_themselves():
    with model_origin("open my dev server on localhost 3000"):
        assert guard("http://localhost:3000") == (True, "")
        assert guard("http://192.168.1.1")[0] is False                    # the user never named the router
    with model_origin("open 192.168.1.1 router page"):
        assert guard("http://192.168.1.1/") == (True, "")


# ------------------------------------------------------------------ call sites
def test_browser_navigate_blocks_model_urls_but_not_user_urls(monkeypatch):
    from engines.browser import BrowserEngine
    b = BrowserEngine()                                                 # real worker thread: the context must cross it
    calls = []
    b._ensure_session = lambda: calls.append("session") or False      # stop right after the guard
    assert b.navigate("localhost:3000") == "Failed to open browser."    # user typed: reaches the session step
    with model_origin("look up the weather"):
        res = b.navigate("http://169.254.169.254/latest/meta-data/")
        assert res.startswith("Blocked URL") and calls == ["session"]
        assert b.navigate("file:///C:/secret.txt").startswith("Blocked URL")


def test_agent_open_url_refuses_private_hosts(monkeypatch):
    import webbrowser

    from core.agent import tools
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda u: opened.append(u) or True)
    assert tools._open_url("http://127.0.0.1:9000/x") is False and opened == []
    assert tools._open_url("https://calendar.google.com/calendar/render?action=TEMPLATE") is True and opened


def test_run_command_marks_model_origin_with_the_users_words():
    from core.agent import tools
    seen = {}

    class Ctl:
        def execute(self, cmd, **k):
            seen["origin"] = in_model_origin()
            seen["strict"] = guard("http://10.0.0.1/", resolver=PUBLIC)[0]
            seen["user_host"] = guard("http://localhost:5173/")[0]
            return "ok"

    orch = SimpleNamespace(controller=Ctl(), last_command_name="open my app on localhost 5173",
                           _resolve_route=lambda c: ("browser_navigate", 0.97, True))
    res = tools._run_command(orch, {"command": "open localhost:5173"})
    assert res.ok and seen == {"origin": True, "strict": False, "user_host": True}
    assert not in_model_origin()                                       # never leaks past the tool call
