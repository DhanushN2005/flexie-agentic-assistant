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
    monkeypatch.setattr(Config, "JOB_BUSY_RETRY_WAIT", 0.0, raising=False)    # no real one-minute waits in tests
    monkeypatch.setenv("FLEXIE_JOB_BROWSER_CHECK", "0")                      # no real browser in build tests
    monkeypatch.setenv("FLEXIE_OLLAMA_AUTOSTART", "0")                       # never start the user's real Ollama
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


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


@pytest.fixture(autouse=True)
def _never_write_the_real_env(tmp_path_factory, monkeypatch):
    """Settings writes (mute, keys, models) go to a temp .env in tests, never the user's real one."""
    import utils.config as cfg
    env = tmp_path_factory.mktemp("envfile") / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr(cfg, "_env_path", lambda: str(env))


@pytest.fixture(autouse=True)
def _no_real_windows(monkeypatch, request):
    """Tests must never open Explorer, an IDE or a browser on the user's screen (a fake snake-game project did)."""
    import os
    import webbrowser
    monkeypatch.setenv("FLEXIE_IDE_CMD", os.path.join(os.sep, "no-ide-in-tests", "none.exe"))   # ide_command() -> None
    monkeypatch.setattr(os, "startfile", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: False)
    monkeypatch.setattr(webbrowser, "open_new_tab", lambda *a, **k: False)
    if "open_url" in request.node.name:
        return                         # tests of the browser opener itself mock its launch step themselves
    try:
        import utils.helpers as _helpers
        monkeypatch.setattr(_helpers, "open_url_in_chrome", lambda *a, **k: False, raising=False)
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def _no_real_speech(monkeypatch):
    """The in-process SAPI voice would really talk through the speakers (and the mic then hears the test)."""
    monkeypatch.setenv("FLEXIE_TTS_INPROC", "0")
    monkeypatch.setenv("FLEXIE_NO_SOUNDS", "1")                 # and the popup chimes must stay silent


@pytest.fixture(autouse=True)
def _keyword_index_in_tmp(tmp_path_factory, monkeypatch):
    """Hybrid search keeps a keyword index next to the memory; tests must never write the real one."""
    monkeypatch.setenv("FLEXIE_KEYWORD_INDEX_DB", str(tmp_path_factory.mktemp("kw") / "kw.db"))
    monkeypatch.setenv("FLEXIE_TURNS_LOG", str(tmp_path_factory.mktemp("turns") / "turns.jsonl"))   # dashboard step history


@pytest.fixture(autouse=True)
def _security_files_in_tmp(tmp_path_factory, monkeypatch):
    """The audit log and key vault (core/security) must never touch the real data files. The subprocess sandbox is
    off by default because many tests replace subprocess.run with fakes; sandbox tests opt in with FLEXIE_SANDBOX=1."""
    sec = tmp_path_factory.mktemp("security")
    monkeypatch.setenv("FLEXIE_AUDIT_LOG", str(sec / "flexie_audit.jsonl"))
    monkeypatch.setenv("FLEXIE_VAULT_PATH", str(sec / "flexie_vault.bin"))
    monkeypatch.setenv("FLEXIE_SANDBOX", "0")


@pytest.fixture
def flexie_ui(monkeypatch):
    """The floating UI, offscreen: no tray, no global hotkeys, fake popup settings, UDP sends recorded."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from interface import ui
    app = QApplication.instance() or QApplication([])
    sent = []
    monkeypatch.setattr(ui.FlexieUI, "_send_udp", lambda self, m: sent.append(m) or True)
    monkeypatch.setattr(ui.HotkeyListener, "start", lambda self: None)
    monkeypatch.setattr(ui.FlexieUI, "_setup_tray", lambda self: None)
    import PyQt6.QtCore as qtcore

    class FakeSettings:                              # never read or write the user's real popup settings
        store: dict = {}

        def __init__(self, *a):
            pass

        def value(self, key, default=None):
            return self.store.get(key, default)

        def setValue(self, key, val):
            self.store[key] = val
    monkeypatch.setattr(qtcore, "QSettings", FakeSettings)
    w = ui.FlexieUI()
    w.move(-5000, -5000)
    yield w, sent, app
    w.close()
    w.panel.close()
