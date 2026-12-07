"""Shared test isolation.

Build jobs create a workspace folder (and run ``git init`` in it) under
``Config.CODE_OUTPUT_DIR``, which defaults to the user's Downloads folder. Without this
fixture every test run left new ``full-stack-web-app-<id>`` folders there.
"""
import pytest


@pytest.fixture(autouse=True)
def _isolated_code_output_dir(tmp_path_factory, monkeypatch):
    from utils.config import Config
    out = tmp_path_factory.mktemp("code_output")
    monkeypatch.setattr(Config, "CODE_OUTPUT_DIR", str(out), raising=False)
    monkeypatch.setenv("FLEXIE_CODE_OUTPUT_DIR", str(out))


@pytest.fixture(autouse=True)
def _coding_agent_gate_off_by_default(monkeypatch):
    """The coding-agent gate depends on which CLIs are installed; tests opt in explicitly."""
    monkeypatch.setenv("FLEXIE_CODING_AGENT_ENABLED", "0")


@pytest.fixture(autouse=True)
def _agent_layer_off_by_default(monkeypatch):
    """The agent layer calls a language model; tests of the keyword path must stay hermetic. Agent tests opt in."""
    monkeypatch.setenv("FLEXIE_AGENT", "off")


@pytest.fixture(autouse=True)
def _laya_off_by_default(monkeypatch):
    """Laya runs as a localhost sidecar; tests of everything else must not depend on it. Decision tests opt in."""
    monkeypatch.setenv("FLEXIE_LAYA", "off")
    monkeypatch.setenv("FLEXIE_TRANSLATOR", "off")
