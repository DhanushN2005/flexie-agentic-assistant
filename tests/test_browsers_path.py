"""Playwright browsers next to the project (../ms-playwright) are used unless PLAYWRIGHT_BROWSERS_PATH is set."""
import os

import utils.config as config


def test_explicit_setting_wins(monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", r"X:\somewhere")
    config._default_browsers_path()
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == r"X:\somewhere"


def test_sibling_folder_is_used_when_present(monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(config.__file__))))
    expected = os.path.join(root, "ms-playwright")
    real_isdir = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: True if p == expected else real_isdir(p))
    config._default_browsers_path()
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == expected


def test_nothing_set_when_folder_missing(monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(os.path, "isdir", lambda p: False)
    config._default_browsers_path()
    assert "PLAYWRIGHT_BROWSERS_PATH" not in os.environ
