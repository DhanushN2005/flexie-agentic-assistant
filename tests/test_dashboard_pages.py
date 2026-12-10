"""Dashboard: Features page data, About page, Ollama connection check (local-only, read-only)."""
import re
from pathlib import Path

import pytest

PAGE = (Path(__file__).resolve().parents[1] / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")


def test_new_pages_are_in_the_nav_and_exist():
    for v in ("features", "about"):
        assert f'data-v="{v}"' in PAGE and f'id="v-{v}"' in PAGE
    assert "GET_FEATURES" in PAGE and "OLLAMA_CHECK" in PAGE and "OLLAMA_STATUS" in PAGE


def test_about_links_open_safely():
    for a in re.findall(r'<a [^>]*target="_blank"[^>]*>', PAGE):
        assert 'rel="noopener noreferrer"' in a, a


def test_new_page_code_never_parses_html():
    js = PAGE[PAGE.index("var features = null;"):PAGE.index("function showView(v) {")]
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
