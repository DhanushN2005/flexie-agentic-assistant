"""Credential stripper (core/security/credential_stripper.py) and its use on cloud prompts in core/brain.py."""
from __future__ import annotations

from collections import OrderedDict
from types import SimpleNamespace

import pytest

import core.brain as brain_mod
from core.brain import Brain
from core.security.credential_stripper import strip, strip_messages
from core.telemetry.usage import UsageTracker, set_tracker
from utils.config import Config

R = "[REDACTED]"


@pytest.mark.parametrize("text", [
    "use sk-abcdefghijklmnop1234567890 for openai",
    "groq gsk_ABCDEFGHIJKLMNOPQRST12345 ok",
    "AIzaSyA1234567890abcdefghijklmnopq is the gemini key",
    "token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "slack xoxb-123456789012-abcdefABCDEF",
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456",
    "AKIAIOSFODNN7EXAMPLE",
    "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "my password: hunter22",
    "api_key=abcd1234efgh5678",
    "the secret is 3f2a9b8c7d6e5f4a3b2c1d0e9f8a7b6c",
    "client secret: Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA==",
])
def test_known_secret_shapes_are_masked(text):
    out = strip(text)
    assert R in out and out != text


def test_password_in_url_is_masked_but_host_kept():
    assert strip("clone https://bob:hunter2@git.example.com/repo") == f"clone https://bob:{R}@git.example.com/repo"


@pytest.mark.parametrize("text", [
    "explain commit 3f2a9b8c7d6e5f4a3b2c1d0e9f8a7b6c3f2a9b8c",          # a hash without a secret word stays
    "what is a PIN code and how does it work",
    "the key to success is consistency",
    "open https://example.com/docs/getting-started",
    "rename MyProjectFinalReport2024Version2Draft.docx",
    "",
])
def test_normal_prompts_are_unchanged(text):
    assert strip(text) == text


def test_non_strings_and_messages():
    assert strip(None) is None and strip(42) == 42
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "key sk-abcdefghijklmnop1234567890"}]
    out = strip_messages(msgs)
    assert out[1]["content"] == f"key {R}" and msgs[1]["content"].startswith("key sk-")   # original untouched


# ------------------------------------------------------------------ brain: cloud prompts are stripped
@pytest.fixture(autouse=True)
def _world(monkeypatch):
    import core.inference.ollama as oll
    oll.reset_health_cache()
    monkeypatch.setattr(brain_mod, "is_online", lambda: True)
    monkeypatch.setattr(oll, "ollama_available", lambda *a, **k: False)
    monkeypatch.setattr(Config, "ACTIVE_PROVIDER", "auto", raising=False)
    monkeypatch.setattr(Config, "LOCAL_FIRST", False, raising=False)
    monkeypatch.setattr(Config, "HEDGE_DELAY", 0, raising=False)
    monkeypatch.setattr(Brain, "_ddg_search", lambda self, p: "ddg-fallback")
    prev = set_tracker(UsageTracker(persist=False))
    yield
    set_tracker(prev)
    oll.reset_health_cache()


def _brain():
    b = Brain.__new__(Brain)
    for name in ("groq_client", "openai_client", "deepseek_client", "mistral_client", "anthropic_client",
                 "gemini_new_client", "gemini_model", "gemini_chat", "provider_manager",
                 "context_compiler", "vector_store", "memory_manager"):
        setattr(b, name, None)
    b.system_prompt = "sys"
    b._cache, b._cache_max, b._cache_ttl = OrderedDict(), 64, 45.0
    return b


def _client(reply="ok"):
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))], usage=None)
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), calls=calls)


def test_brain_strips_keys_from_cloud_prompts_and_history():
    b = _brain()
    b.groq_client = _client("fine")
    hist = [{"role": "user", "content": "my token=ghp_abcdefghijklmnopqrstuvwxyz0123456789"},
            {"role": "assistant", "content": "noted"}]
    assert b.ask("is sk-abcdefghijklmnop1234567890 valid?", history=hist, use_rag=False) == "fine"
    sent = " ".join(m["content"] for m in b.groq_client.calls[0]["messages"])
    assert "sk-abcdefghijklmnop" not in sent and "ghp_abc" not in sent and R in sent


def test_brain_sends_normal_prompts_byte_for_byte():
    b = _brain()
    b.groq_client = _client("fine")
    b.ask("write a haiku about rain", use_rag=False)
    assert b.groq_client.calls[0]["messages"][-1]["content"] == "write a haiku about rain"


def test_brain_error_log_lines_are_stripped(caplog):
    b = _brain()

    def boom(**kw):
        raise RuntimeError("bad request for prompt with sk-abcdefghijklmnop1234567890")
    b.groq_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=boom)))
    with caplog.at_level("WARNING", logger="Flexie.Brain"):
        b._ask_openai_compatible(b.groq_client, "m", "hi", "sys")
    assert "sk-abcdefghijklmnop" not in caplog.text and "REDACTED" in caplog.text
