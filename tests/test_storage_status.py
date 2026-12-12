"""Storage status feature (core/features/storage.py): scan, safe/review/keep rating, HTML report, voice intent."""
from __future__ import annotations

import importlib
import os
import time

import pytest

from core import feature_registry as fr


@pytest.fixture
def st(monkeypatch):
    fr._reset_for_tests()
    fr._loaded = True
    import core.features.storage as mod
    mod = importlib.reload(mod)
    monkeypatch.setattr(mod, "RECORD_MIN", 1000)
    monkeypatch.setattr(mod, "ROW_MIN", 1000)
    monkeypatch.setattr(mod, "EXPAND_MIN", 5000)
    monkeypatch.setattr(mod, "LARGE_FILE_MIN", 20_000)
    yield mod
    fr._reset_for_tests()


def _file(path, size, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\0" * size)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


def _tree(root):
    """A fake drive: temp cache, an old and a fresh project, a big archive, personal files."""
    u = os.path.join(root, "Users", "me")
    _file(os.path.join(u, "AppData", "Local", "Temp", "a.tmp"), 4000)
    _file(os.path.join(u, "AppData", "Local", "pip", "cache", "wheel.bin"), 3000)
    _file(os.path.join(root, "work", "old", "node_modules", "lib", "x.js"), 6000, age_days=90)
    _file(os.path.join(root, "work", "old", "node_modules", "lib", "deep", "node_modules", "y.js"), 2000, age_days=90)
    _file(os.path.join(root, "work", "new", ".venv", "site.py"), 5000, age_days=1)
    _file(os.path.join(root, "work", "new", ".next", "cache.bin"), 2500, age_days=1)
    _file(os.path.join(u, "Downloads", "setup.zip"), 25_000)
    _file(os.path.join(u, "Documents", "notes.txt"), 1500)


def test_scan_sizes_dev_folders_and_large_files(st, tmp_path):
    _tree(str(tmp_path))
    scan = st.scan_drives(roots=[str(tmp_path)])
    assert scan.dirs[str(tmp_path)] == 4000 + 3000 + 6000 + 2000 + 5000 + 2500 + 25_000 + 1500
    names = sorted(os.path.basename(p) for p, _, _ in scan.dev)
    assert names == [".next", ".venv", "node_modules"]          # the nested node_modules is not listed twice
    assert [os.path.basename(p) for _, p, _ in scan.files] == ["setup.zip"]


def test_ratings(st, tmp_path):
    _tree(str(tmp_path))
    scan = st.scan_drives(roots=[str(tmp_path)])
    projects = {os.path.basename(r.path): r for r in st.project_rows(scan)}
    assert projects["node_modules"].verdict == st.SAFE and projects["node_modules"].age_days >= 89
    assert projects[".venv"].verdict == st.REVIEW                  # in recent use
    assert projects[".next"].verdict == st.SAFE                    # build output always rebuilds
    wins = {os.path.basename(r.path) for r in st.quick_wins(scan)}
    assert {"Temp", "cache", "node_modules", ".next"} <= wins and ".venv" not in wins
    assert st.classify(r"C:\Windows").verdict == st.KEEP
    assert st.classify(r"C:\Windows\SoftwareDistribution\Download").verdict == st.SAFE
    assert st.classify(r"C:\pagefile.sys", is_file=True).category == "Page file"
    assert st.classify(r"C:\Users\me\Downloads").verdict == st.REVIEW
    assert st.classify(r"C:\Windows\MEMORY.DMP", is_file=True).verdict == st.SAFE
    assert st.classify(r"C:\$WINDOWS.~BT").category == "Windows upgrade leftovers"


def test_app_and_global_libraries_are_never_safe(st):
    old = time.time() - 400 * 86400
    for path in (r"C:\Users\me\AppData\Roaming\npm\node_modules",
                 r"E:\Antigravity IDE\resources\app\node_modules",
                 r"C:\Users\me\AppData\Local\Programs\Some App\node_modules",
                 r"C:\Program Files\Tool\lib\node_modules"):
        assert st._dev_row(path, 10 ** 9, old, time.time()).verdict == st.KEEP, path
    assert st._dev_row(r"E:\work\site\node_modules", 10 ** 9, old, time.time()).verdict == st.SAFE


def test_quick_wins_do_not_double_count(st, tmp_path):
    _file(os.path.join(tmp_path, "Users", "me", "AppData", "Local", "Temp", "x", "__pycache__", "a.pyc"), 3000)
    scan = st.scan_drives(roots=[str(tmp_path)])
    wins = st.quick_wins(scan)
    assert [os.path.basename(w.path) for w in wins] == ["Temp"]
    assert sum(w.size for w in wins) == 3000


def test_breakdown_rows_do_not_overlap(st, tmp_path):
    _tree(str(tmp_path))
    scan = st.scan_drives(roots=[str(tmp_path)])
    rows = st.breakdown(scan)
    real = [r.path for r in rows if r.kind != "rest"]
    for a in real:
        for b in real:
            if a != b:
                assert not a.lower().startswith(b.lower().rstrip("\\") + os.sep), (a, b)
    assert sum(r.size for r in rows) <= scan.dirs[str(tmp_path)]


def test_report_html(st, tmp_path):
    _tree(str(tmp_path))
    scan = st.scan_drives(roots=[str(tmp_path)])
    apps = [{"name": "Tool <x>", "publisher": "Acme", "size": 5 * st.GB, "installed": "2026-01-02", "location": "",
             "verdict": st.REVIEW, "note": "Uninstall if unused."}]
    doc, summary = st.build_report(scan, apps)
    assert doc.startswith("<!DOCTYPE html>") and "Quick wins" in doc and "Installed apps" in doc
    assert "Tool &lt;x&gt;" in doc and "node_modules" in doc and "Safe to delete" in doc
    assert summary["safe_total"] == sum(r.size for r in summary["wins"]) > 0


def test_intent_routes(st):
    for text in ("storage status", "show my storage status", "disk usage", "storage report of e drive",
                 "what's using my storage", "what is taking up space on c drive", "my disk is full", "analyze my storage",
                 "how much space is left"):
        assert fr.match(text) and fr.match(text)[0] == "storage_status", text
    assert fr.match("open the storage folder") is None
    assert fr.get("storage_status").effect == "read"


def test_handler_writes_and_opens_report(st, tmp_path, monkeypatch):
    _tree(str(tmp_path / "drive"))
    real_scan = st.scan_drives
    monkeypatch.setattr(st, "scan_drives", lambda letters=None: real_scan(roots=[str(tmp_path / "drive")]))
    monkeypatch.setattr(st, "installed_apps", lambda: [])
    monkeypatch.setenv("FLEXIE_REPORTS_DIR", str(tmp_path / "reports"))
    opened = []
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)

    class Orch:
        said: list = []

        def speak(self, t, **k):
            self.said.append(t)

    o = Orch()
    assert fr.dispatch(o, "storage_status", "storage status")
    reports = os.listdir(tmp_path / "reports")
    assert len(reports) == 1 and reports[0].startswith("storage_status_")
    assert opened and opened[0].startswith("file:")
    assert "safe to delete" in o.said[-1] and "opened the full report" in o.said[-1]
