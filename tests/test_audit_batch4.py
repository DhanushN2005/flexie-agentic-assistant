"""Batch 4 audit fixes: installer mapping, requirements caps, docs drift."""
import pathlib
from unittest.mock import patch

import utils.installer as inst


# --- 12. installer ---
def test_import_names_separate_pip_from_import():
    assert inst._import_name("google-genai") == "google.genai"
    assert inst._import_name("edge-tts") == "edge_tts"
    assert inst._import_name("pypdf") == "pypdf"
    assert inst._import_name("webrtcvad-wheels") == "webrtcvad"
    assert inst._import_name("python-dotenv") == "dotenv"
    assert inst._import_name("SpeechRecognition") == "speech_recognition"


def test_required_packages_complete():
    for pkg in ("vosk", "openai", "anthropic", "langgraph", "chromadb",
                "onnxruntime", "docker", "pypdf", "pytesseract",
                "webrtcvad-wheels"):
        assert pkg in inst.REQUIRED_PACKAGES, pkg


def test_install_missing_returns_failures():
    with patch.object(inst.importlib.util, "find_spec", return_value=object()):
        assert inst.install_missing() == []
    gaps = {inst._import_name(p) for p in inst.REQUIRED_PACKAGES[:2]}
    with patch.object(inst.importlib.util, "find_spec", side_effect=lambda n: None if n in gaps else object()), \
         patch.object(inst.subprocess, "check_call", side_effect=RuntimeError("no net")):
        failed = inst.install_missing()                 # a few gaps: installed, and failures reported
        assert set(failed) == set(inst.REQUIRED_PACKAGES[:2])


def test_install_missing_stops_in_the_wrong_environment():
    """Nearly everything missing means another Python/venv: stop with advice, never download all of Flexie into it."""
    import pytest
    with patch.object(inst.importlib.util, "find_spec", side_effect=ModuleNotFoundError("No module named 'google'")), \
         patch.object(inst.subprocess, "check_call") as pip:
        with pytest.raises(SystemExit) as e:
            inst.install_missing()
        assert "wrong environment" in str(e.value) and not pip.called


# --- 13. requirements caps ---
def _req_lines():
    return pathlib.Path("requirements.txt").read_text(encoding="utf-8").splitlines()


def test_upper_bound_pins():
    text = "\n".join(_req_lines())
    for pin in ("playwright>=1.52.0,<2.0.0",
                "google-genai>=1.0.0,<3.0.0",
                "groq>=0.4.0,<2.0.0",
                "openai>=1.30.0,<3.0.0",
                "anthropic>=0.40.0,<3.0.0",
                "websockets>=12.0,<17.0.0"):
        assert pin in text, pin
    optional = pathlib.Path("requirements-optional.txt").read_text(encoding="utf-8")
    assert "chromadb>=1.0.0,<2.0.0" in optional                 # heavy: optional, not core
    packages = [ln for ln in _req_lines() if ln.strip() and not ln.strip().startswith("#")]
    assert not any(ln.lower().startswith(("langgraph", "chromadb")) for ln in packages)  # removed / optional


def test_webrtcvad_replaced():
    lines = [entry for entry in _req_lines() if not entry.strip().startswith("#")]
    assert not any(
        entry.startswith("webrtcvad>=") or entry.startswith("webrtcvad==") for entry in lines
    )
    assert any(entry.startswith("webrtcvad-wheels>=") for entry in lines)


def test_major_upgrade_notes_present():
    text = pathlib.Path("requirements.txt").read_text(encoding="utf-8")
    assert "Major-upgrade notes" in text and "requirements-optional.txt" in text


# --- 14. docs drift ---
def test_readme_counts_models_ports():
    text = pathlib.Path("README.md").read_text(encoding="utf-8")
    assert "tests across" in text and "test files" in text
    assert "385" not in text
    assert "1.5-flash" not in text
    assert "gemini-flash-latest" in text          # current Gemini default (2.0-flash is retired)
    assert "openai/gpt-oss-20b" in text
    assert "8765" in text and "9886" in text and "9887" in text


def test_readme_license_and_agpl_note():
    text = pathlib.Path("README.md").read_text(encoding="utf-8")
    assert "## License" in text and "AGPL" in text


def test_features_ports_and_providers():
    text = pathlib.Path("docs/README_FEATURES.md").read_text(encoding="utf-8")
    assert "10000" not in text
    assert "9886" in text and "8765" in text
    assert "DeepSeek" in text and "Anthropic" in text
