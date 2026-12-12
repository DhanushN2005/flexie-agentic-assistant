"""Dashboard: Features page data, About page, Ollama connection check (local-only, read-only)."""
import re
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")


def test_new_pages_are_in_the_nav_and_exist():
    for v in ("features", "about"):
        assert f'data-v="{v}"' in PAGE and f'id="v-{v}"' in PAGE
    assert "GET_FEATURES" in PAGE and "OLLAMA_CHECK" in PAGE and "OLLAMA_STATUS" in PAGE


def test_about_links_open_safely():
    for a in re.findall(r'<a [^>]*target="_blank"[^>]*>', PAGE):
        assert 'rel="noopener noreferrer"' in a, a


def test_new_page_code_never_parses_html():
    js = PAGE[PAGE.index("var features = null"):PAGE.index("function showView(v) {")]
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


def test_features_payload_is_live():
    from core.capability_answers import features_payload
    f = features_payload()
    assert len(f["groups"]) >= 10 and len(f["commands"]) >= 40
    assert any(c["example"] == "make a 3d model of a mug" for c in f["commands"])
    assert all(set(c) >= {"summary", "example", "online"} for c in f["commands"])


def test_ollama_check_refuses_remote_hosts():
    from core.settings_service import check_ollama
    r = check_ollama("http://8.8.8.8:11434")
    assert not r["ok"] and "home network" in r["error"]
    assert not check_ollama("file:///etc/passwd")["ok"]


def test_ollama_check_lists_models(monkeypatch):
    import requests

    from core import settings_service as ss

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": "qwen3:4b", "size": 2.5e9}, {"name": "gemma3:4b", "size": 3.3e9}]}
    seen = []
    monkeypatch.setattr(requests, "get", lambda url, timeout: seen.append(url) or R())
    r = ss.check_ollama("http://localhost:11434/api/generate")
    assert r["ok"] and [m["name"] for m in r["models"]] == ["qwen3:4b", "gemma3:4b"]
    assert seen == ["http://localhost:11434/api/tags"]                 # read-only endpoint, nothing pulled


def test_ollama_check_down(monkeypatch):
    import requests

    from core import settings_service as ss

    def boom(url, timeout):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(requests, "get", boom)
    r = ss.check_ollama("http://127.0.0.1:11434")
    assert not r["ok"] and "ollama serve" in r["error"]


def test_env_example_has_no_real_keys():
    env = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    for line in env.splitlines():
        if re.match(r"^[A-Z_]*(KEY|TOKEN|PASS)=", line):
            assert line.split("=", 1)[1].strip() == "", line
    assert "OLLAMA_MODEL=qwen3:4b-instruct-2507-q4_K_M" in env


def test_features_have_names_categories_and_safety_flags():
    from core.capability_answers import features_payload
    f = features_payload()
    by = {c["intent"]: c for c in f["commands"]}
    assert by["app_op"]["title"] == "Open or close apps" and by["app_op"]["category"] == "System & PC"
    assert by["power"]["risky"] and by["file_delete"]["risky"] and not by["calc"]["risky"]
    assert by["calendar_confirm"]["follow_up"] and not by["calendar_read"]["follow_up"]
    assert by["mail_check"]["requirement"] == "setup" and by["calc"]["requirement"] == "local"
    names = {g["name"] for g in f["groups"]}
    assert {c["category"] for c in f["commands"]} <= names                # every command sits in a real category


def test_remove_key_writes_an_empty_value(monkeypatch):
    from core import settings_service as ss
    written = {}
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "x" * 30)
    monkeypatch.setattr(ss.Config, "set_many_keys", classmethod(lambda cls, u: written.update(u) or True))
    n, problems = ss.apply({"remove": ["groq", "nope"]})
    assert n == 1 and written == {"GROQ_API_KEY": ""} and problems == ["unknown provider: nope"]


def test_provider_test_reports_status_without_leaking_the_key(monkeypatch):
    from core import settings_service as ss
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert ss.test_provider(object(), "openai")["status"] == "not_configured"
    secret = "gsk_" + "s" * 40
    monkeypatch.setenv("GROQ_API_KEY", secret)

    class PM:
        def _by_name(self, n):
            return object()

        def _call_provider(self, *a, **k):
            raise RuntimeError("401 invalid key " + secret)

    class B:
        provider_manager = PM()
    r = ss.test_provider(B(), "groq")
    assert r["status"] == "failed" and secret not in r["error"] and r["ms"] is not None

    class PM2(PM):
        def _call_provider(self, *a, **k):
            return "OK"
    B.provider_manager = PM2()
    r = ss.test_provider(B(), "groq")
    assert r["ok"] and r["status"] == "connected"


def test_page_never_says_running_for_unknown_services():
    assert "SVC = { ok: ['o', 'Running'" in PAGE and "unknown: ['n', 'Unknown'" in PAGE
    assert "else if (!online) st = 'unknown'" in PAGE                     # offline: provider rows are Unknown, not Running
