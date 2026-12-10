"""Page/price monitors: parsing, SSRF guard, change + price checks, backoff, limits. No network (fakes only)."""
import importlib

import pytest

from core import feature_registry as fr
from core.connectors_notes import net


@pytest.fixture
def mon(monkeypatch):
    import core.features.monitors as mod
    if fr.get("monitor_add") is None:
        mod = importlib.reload(mod)
    mod.STORE.reset()                                     # in-memory under pytest: real data files are never touched
    t = {"now": 1_000_000.0}
    monkeypatch.setattr(mod, "_now", lambda: t["now"])
    monkeypatch.setattr(net, "_resolve", lambda host: ["93.184.216.34"])          # no DNS in tests
    mod._t = t
    yield mod
    mod.STORE.reset()


class Orch:
    def __init__(self):
        self.said, self.ui = [], []

    def speak(self, text, **kw):
        self.said.append(text)

    def send_to_ui(self, tag, value):
        self.ui.append((tag, value))


def test_routing():
    import core.features.monitors as mod
    from core.router import IntentRouter
    if fr.get("monitor_add") is None:
        importlib.reload(mod)
    r = IntentRouter()
    cases = {
        "watch https://example.com/page and tell me when it changes": "monitor_add",
        "monitor https://example.com every 30 minutes": "monitor_add",
        "tell me when the price of iphone 15 drops below 50000": "monitor_add",
        "tell me when the price of https://shop.example.com/p/1 drops below 25k": "monitor_add",
        "list my monitors": "monitor_list",
        "stop monitor 2": "monitor_stop",
    }
    for s, want in cases.items():
        assert r.route(s)[0] == want, s
    assert r.route("watch https://youtube.com/watch?v=abc")[0] != "monitor_add"
    assert r.route("play despacito on youtube")[0] == "play_youtube"


def test_ssrf_guard():
    bad = ["http://localhost/x", "http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.3.4/",
           "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://0.0.0.0/", "http://2130706433/", "http://0x7f.1/",
           "file:///c:/windows/win.ini", "ftp://example.com/", "http://router.local/", "http://user:pw@example.com/",
           "http://100.64.1.1/", "http://intranet/"]
    for u in bad:
        assert net.check_url(u, resolve=False), u
    assert net.check_url("https://example.com/a", resolve=False) is None
    assert net.check_url("https://8.8.8.8/", resolve=False) is None


def test_ssrf_dns_rebinding_to_private_is_refused(monkeypatch):
    monkeypatch.setattr(net, "_resolve", lambda host: ["10.1.2.3"])
    assert net.check_url("https://evil.example.com/") is not None


def test_redirect_to_private_is_refused(monkeypatch):
    monkeypatch.setattr(net, "_resolve", lambda host: ["93.184.216.34"])

    class R:
        status_code = 302
        headers = {"Location": "http://127.0.0.1/admin"}
    monkeypatch.setattr(net, "_http_get", lambda url, timeout: R())
    with pytest.raises(net.FetchError):
        net.fetch("https://example.com/")


def test_parse_commands(mon):
    s = mon.parse_command("monitor https://example.com every 5 minutes")
    assert s["kind"] == "change" and s["interval"] == 10 and s["clamped"]
    s = mon.parse_command("watch https://example.com/page and tell me when it changes")
    assert s["kind"] == "change" and s["url"] == "https://example.com/page" and s["interval"] == 60
    s = mon.parse_command("tell me when the price of iPhone 15 drops below 50,000 rupees")
    assert s["kind"] == "price" and s["product"] == "iPhone 15" and s["threshold"] == 50000 and not s["url"]
    s = mon.parse_command("tell me when the price of https://shop.example.com/p/1 drops below 25k every 2 hours")
    assert s["url"] == "https://shop.example.com/p/1" and s["threshold"] == 25000 and s["interval"] == 120
    assert mon.parse_command("tell me when the price of x drops below cheap").get("error")


def test_refuses_private_urls_and_caps_count(mon):
    o = Orch()
    mon.handle_add(o, "watch http://192.168.0.1/ and tell me when it changes")
    assert "can't watch" in o.said[-1] and not mon.STORE.load()["monitors"]
    for i in range(mon.MAX_MONITORS):
        mon.handle_add(o, f"monitor https://example.com/{i}")
    mon.handle_add(o, "monitor https://example.com/extra")
    assert "already have 20" in o.said[-1]
    assert len(mon.STORE.load()["monitors"]) == 20


def test_change_detection_alerts_once_per_change(mon, monkeypatch):
    page = {"body": "<html><body>Version 1 <script>var t=1</script> 10:15 am</body></html>"}
    monkeypatch.setattr(mon, "fetch", lambda url, timeout=8, max_bytes=0: (page["body"], "text/html", url))
    o = Orch()
    mon.handle_add(o, "watch https://example.com/page and tell me when it changes")
    assert mon.run_due(o) == []                                   # baseline
    mon._t["now"] += 3600
    page["body"] = "<html><body>Version 1 <script>var t=2</script> 11:20 am</body></html>"   # only script/clock changed
    assert mon.run_due(o) == []
    mon._t["now"] += 3600
    page["body"] = "<html><body>Version 2</body></html>"
    alerts = mon.run_due(o)
    assert len(alerts) == 1 and "changed" in alerts[0]
    assert o.said[-1] == alerts[0] and ("SAY", alerts[0]) in o.ui
    mon._t["now"] += 10                                           # not due yet: min interval respected
    assert mon.run_due(o) == []


def test_price_monitor_on_url(mon, monkeypatch):
    page = {"body": "<p>Galaxy S23 FE</p><p>Price: ₹ 32,999</p><p>Galaxy S24 ₹ 59,999</p>"}
    monkeypatch.setattr(mon, "fetch", lambda url, timeout=8, max_bytes=0: (page["body"], "text/html", url))
    o = Orch()
    mon.handle_add(o, "tell me when the price of https://shop.example.com/s23fe drops below 30000")
    assert mon.run_due(o) == []
    assert mon.STORE.load()["monitors"][0]["last_price"] == 32999
    mon._t["now"] += 3601
    page["body"] = "<p>Galaxy S23 FE</p><p>Price: ₹ 28,499</p>"
    alerts = mon.run_due(o)
    assert len(alerts) == 1 and "28,499" in alerts[0] and "shop.example.com" in alerts[0]
    mon._t["now"] += 3601
    assert mon.run_due(o) == []                                    # still below: no repeat alert


def test_price_monitor_by_product_name_uses_only_stated_prices(mon, monkeypatch):
    monkeypatch.setattr(mon, "search_web", lambda q, n=5: [{"url": "https://a.example.com/x"}, {"url": "https://b.example.com/y"}])
    pages = {"https://a.example.com/x": "Pixel 8 price: Rs. 52,999. Other phone Rs. 9,999 elsewhere far away " + "x " * 400,
             "https://b.example.com/y": "Nothing about prices here."}
    monkeypatch.setattr(mon, "fetch", lambda url, timeout=8, max_bytes=0: (pages[url], "text/plain", url))
    o = Orch()
    mon.handle_add(o, "tell me when the price of pixel 8 drops below 55000")
    alerts = mon.run_due(o)
    assert len(alerts) == 1 and "52,999" in alerts[0] and "9,999" not in alerts[0].replace("52,999", "")


def test_errors_back_off(mon, monkeypatch):
    def boom(url, timeout=8, max_bytes=0):
        raise net.FetchError("down")
    monkeypatch.setattr(mon, "fetch", boom)
    o = Orch()
    mon.handle_add(o, "monitor https://example.com every 10 minutes")
    mon.run_due(o)
    m = mon.STORE.load()["monitors"][0]
    assert m["errors"] == 1 and m["next_check"] - mon._t["now"] == 2 * 600
    mon._t["now"] = m["next_check"]
    mon.run_due(o)
    m = mon.STORE.load()["monitors"][0]
    assert m["errors"] == 2 and m["next_check"] - mon._t["now"] == 4 * 600


def test_list_and_stop(mon):
    o = Orch()
    mon.handle_list(o, "list my monitors")
    assert "no monitors" in o.said[-1]
    mon.handle_add(o, "monitor https://example.com")
    mon.handle_add(o, "tell me when the price of pixel 8 drops below 50k")
    mon.handle_list(o, "list my monitors")
    assert "2 monitors" in o.said[-1] and "pixel 8" in o.said[-1]
    mon.handle_stop(o, "stop monitor 1")
    assert "Stopped monitor 1" in o.said[-1]
    assert [m["id"] for m in mon.STORE.load()["monitors"]] == [2]
    mon.handle_stop(o, "stop monitor 9")
    assert "couldn't find" in o.said[-1]


def test_startup_hook_starts_daemon_and_returns(mon, monkeypatch):
    monkeypatch.setattr(mon, "LOOP_TICK_S", 3600)
    mon.start(Orch())
    assert mon._thread.daemon and mon._thread.is_alive()
    mon._stop.set()
