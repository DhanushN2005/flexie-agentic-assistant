"""Dashboard extras: chat history, build details/files, agent steps, model comparison, inbox, uploads, the
installable app, chat attachments, and the page wiring (Chat, Inbox, Agent steps, AI models, wizard, shortcuts)."""
import http.client
import json
import os
import pathlib
import sqlite3
import threading
import time
import types
from http.server import ThreadingHTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------------------------- turn log + steps
def test_turn_log_records_steps_cards_and_trims(monkeypatch, tmp_path):
    from core import dashboard_data as dd
    from core import ui_events
    monkeypatch.setenv("FLEXIE_TURNS_LOG", str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(ui_events, "TURN_LOG_MAX", 5)
    o = types.SimpleNamespace(send_to_ui=lambda *a: None)
    for i in range(7):
        ui_events.turn_start(o, f"cmd {i}")
        ui_events.step(o, 1, "route", "running")
        ui_events.step(o, 1, "route", "ok")
        ui_events.step(o, 2, "act", "failed")
        ui_events.card(o, "x", f"Card {i}")
        ui_events.turn_end(o, i % 2 == 0)
    items = dd.steps()["items"]
    assert len(items) == 5 and items[0]["cmd"] == "cmd 6" and items[-1]["cmd"] == "cmd 2"   # newest first, trimmed
    t = items[0]
    assert [s["n"] for s in t["steps"]] == [1, 2] and t["steps"][0]["status"] == "ok" and t["cards"] == ["Card 6"]
    assert t["ok"] is True and t["ms"] >= 0 and t["steps"][0]["end"] >= t["steps"][0]["at"]
    (tmp_path / "t.jsonl").write_text("not json\n" + json.dumps({"cmd": "ok"}) + "\n", encoding="utf-8")
    assert [x["cmd"] for x in dd.steps()["items"]] == ["ok"]                    # a broken line is skipped
    monkeypatch.setenv("FLEXIE_TURNS_LOG", str(tmp_path / "none.jsonl"))
    assert dd.steps()["items"] == [] and "No commands" in dd.steps()["note"]


def test_step_without_a_turn_is_harmless(tmp_path, monkeypatch):
    from core import ui_events
    o = types.SimpleNamespace(send_to_ui=lambda *a: None)
    ui_events.step(o, 1, "x", "ok")
    ui_events.turn_end(o, True)                                                 # no turn_start: nothing logged, no crash
    assert not os.path.exists(ui_events.turn_log_path())


# --------------------------------------------------------------------------------------------- chat + inbox
def _db(tmp_path, monkeypatch):
    from utils.config import Config
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE chat_history (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, content TEXT, ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
                      "CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, trigger_ts REAL, done INTEGER DEFAULT 0);")
    con.executemany("INSERT INTO chat_history(role, content) VALUES(?,?)", [("Sam", "hi"), ("Flexie", "Hello!"), ("Sam", "weather?")])
    now = time.time()
    con.executemany("INSERT INTO reminders(task, trigger_ts, done) VALUES(?,?,?)",
                    [("stretch", now - 60, 0), ("call mom", now + 3600, 0), ("next week", now + 7 * 86400, 0), ("done one", now, 1)])
    con.commit()
    con.close()
    monkeypatch.setattr(Config, "DB_NAME", str(db))
    monkeypatch.setattr(Config, "USER_NAME", "Sam")
    return db


def test_chat_history_reads_both_sides_in_order(tmp_path, monkeypatch):
    from core import dashboard_data as dd
    _db(tmp_path, monkeypatch)
    items = dd.chat()["items"]
    assert [(m["who"], m["text"]) for m in items] == [("you", "hi"), ("flexie", "Hello!"), ("you", "weather?")]
    from utils.config import Config
    monkeypatch.setattr(Config, "DB_NAME", str(tmp_path / "missing.db"))
    assert dd.chat()["items"] == [] and dd.chat()["note"]


def test_inbox_has_failed_builds_and_due_reminders_only(tmp_path, monkeypatch):
    from core import dashboard_data as dd
    _db(tmp_path, monkeypatch)
    monkeypatch.setattr(dd, "builds", lambda orch=None: {"items": [
        {"kind": "flexie", "id": "a", "title": "App A", "status": "failed", "error": "boom", "updated": 5},
        {"kind": "agent", "id": "b", "title": "App B", "status": "done", "updated": 6},
        {"kind": "agent", "id": "c", "title": "App C", "status": "interrupted", "updated": 7}]})
    items = dd.inbox()["items"]
    kinds = sorted((i["kind"], i["title"]) for i in items)
    assert kinds == [("build", "App A"), ("build", "App C"), ("reminder", "call mom"), ("reminder", "stretch")]
    assert next(i for i in items if i["title"] == "stretch")["status"] == "overdue"


# --------------------------------------------------------------------------------------------- build details + files
@pytest.fixture
def a_build(tmp_path, monkeypatch):
    from core import dashboard_data as dd
    folder = tmp_path / "proj"
    (folder / "static").mkdir(parents=True)
    (folder / "app.py").write_text("print('hi')", encoding="utf-8")
    (folder / "static" / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    (folder / "logo.png").write_bytes(b"\x89PNG")
    (folder / ".venv").mkdir()
    (folder / ".venv" / "x.py").write_text("x", encoding="utf-8")
    (folder / "node_modules").mkdir()
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    monkeypatch.setattr(dd, "builds", lambda orch=None: {"items": [
        {"kind": "agent", "id": "r1", "title": "Site", "status": "failed", "folder": str(folder), "summary": "made it", "error": "oops"}]})
    return dd, folder


def test_build_detail_lists_project_files_and_finds_preview(a_build):
    dd, _folder = a_build
    d = dd.build_detail(id="r1")
    paths = [f["path"] for f in d["items"]]
    assert sorted(paths) == ["app.py", "logo.png", "static/index.html"]             # .venv / node_modules skipped
    assert d["preview"] == "static/index.html" and d["folder_exists"]
    assert [entry["output"] for entry in d["log"]] == ["made it", "oops"]
    assert dd.build_detail(id="nope")["note"]


def test_build_file_only_inside_the_project_and_only_text(a_build):
    dd, _folder = a_build
    assert dd.build_file(id="r1", path="app.py")["text"] == "print('hi')"
    for bad in ("../secret.txt", "..\\secret.txt", "", "C:/Windows/win.ini", "static/../../secret.txt"):
        r = dd.build_file(id="r1", path=bad)
        assert "text" not in r and r["note"], bad
    assert "Only text" in dd.build_file(id="r1", path="logo.png")["note"]
    assert "isn't there" in dd.build_file(id="r1", path="gone.py")["note"]
    big = _folder / "big.txt"
    big.write_text("x" * (dd.MAX_VIEW_BYTES + 10), encoding="utf-8")
    r = dd.build_file(id="r1", path="big.txt")
    assert r["truncated"] and len(r["text"]) == dd.MAX_VIEW_BYTES


# --------------------------------------------------------------------------------------------- models
def test_models_compare_and_sort_active_first(monkeypatch):
    from core import dashboard_data as dd
    from core import settings_service
    monkeypatch.setattr(settings_service, "snapshot", lambda: {"active": "groq", "ollama": {"model": "qwen3:4b"}, "providers": [
        {"id": "gemini", "label": "Gemini", "model": "gemini-flash-latest", "models": ["gemini-flash-latest"], "has_key": True},
        {"id": "groq", "label": "Groq", "model": "qwen/qwen3", "models": ["qwen/qwen3", "openai/gpt-oss-20b"], "has_key": True},
        {"id": "openai", "label": "OpenAI", "model": "gpt-x", "models": ["gpt-x"], "has_key": False}]})
    monkeypatch.setattr(dd, "usage", lambda orch=None, days=14: {"rate_limits": 3, "models": {"qwen/qwen3": {"avg_latency": 0.8}},
        "providers": {"groq": {"calls": 90, "failed": 10, "tokens": 5, "cost": 0.01, "avg_latency": 1.0}, "gemini": {"calls": 0, "failed": 4}}})
    d = dd.models()
    ids = [m["id"] for m in d["items"]]
    assert ids[0] == "groq" and ids[-1] in ("openai", "ollama") and "ollama" in ids
    g = d["items"][0]
    assert g["fail_rate"] == 0.1 and g["avg_latency"] == 0.8 and g["active"]
    gem = next(m for m in d["items"] if m["id"] == "gemini")
    assert gem["fail_rate"] == 1.0                                              # every call failed (quota)
    assert next(m for m in d["items"] if m["id"] == "openai")["fail_rate"] is None


# --------------------------------------------------------------------------------------------- bridge: params, upload, app
@pytest.fixture
def bridge(monkeypatch, tmp_path):
    import interface.web_ui_bridge as b
    monkeypatch.setattr(b, "AUTH_TOKEN", "tok123")
    monkeypatch.setenv("FLEXIE_UPLOADS_DIR", str(tmp_path / "up"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), b._AuthedUIHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def _req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hd = {"Host": "localhost:8766"}
    hd.update(headers or {})
    c.request(method, path, body=body, headers=hd)
    r = c.getresponse()
    return r.status, r.getheader("Content-Type") or "", r.read()


def test_dash_query_params_reach_only_allowed_sections(bridge, monkeypatch):
    from core import dashboard_data as dd
    seen = []
    monkeypatch.setitem(dd.SECTIONS, "build_file", lambda orch=None, **kw: seen.append(kw) or {"items": []})
    monkeypatch.setitem(dd.SECTIONS, "chat", lambda orch=None, **kw: seen.append(kw) or {"items": []})
    tok = {"X-Flexie-Token": "tok123"}
    assert _req(bridge, "GET", "/dash/build_file?id=a1&path=src%2Fapp.py&evil=1", headers=tok)[0] == 200
    assert _req(bridge, "GET", "/dash/chat?id=zz", headers=tok)[0] == 200
    assert seen == [{"id": "a1", "path": "src/app.py"}, {}]
    assert _req(bridge, "GET", "/dash/chat")[0] == 403


def test_upload_needs_token_known_type_and_size(bridge, tmp_path):
    tok = {"X-Flexie-Token": "tok123", "X-File-Name": "my%20pic.png"}
    st, _ct, body = _req(bridge, "POST", "/upload", body=b"\x89PNG data", headers=tok)
    assert st == 200
    path = json.loads(body)["path"]
    assert os.path.isfile(path) and path.startswith(str(tmp_path / "up")) and path.endswith("my pic.png")
    assert _req(bridge, "POST", "/upload", body=b"x", headers={"X-File-Name": "a.png"})[0] == 403
    assert _req(bridge, "POST", "/upload", body=b"MZ", headers={**tok, "X-File-Name": "virus.exe"})[0] == 415
    assert _req(bridge, "POST", "/upload", body=b"x", headers={**tok, "X-File-Name": "..%2F..%2Fa.png"})[0] == 200
    assert all(os.path.dirname(p) == str(tmp_path / "up") for p in [str(tmp_path / "up" / f) for f in os.listdir(tmp_path / "up")])
    assert _req(bridge, "POST", "/nope", body=b"x", headers=tok)[0] == 404
    assert _req(bridge, "POST", "/upload", body=b"x", headers={**tok, "Host": "evil.example"})[0] == 421


def test_installable_app_manifest_and_worker(bridge):
    st, ct, body = _req(bridge, "GET", "/manifest.webmanifest")
    m = json.loads(body)
    assert st == 200 and "manifest" in ct and m["display"] == "standalone" and m["start_url"] == "/"
    assert {i["sizes"] for i in m["icons"]} == {"192x192", "512x512"}
    for icon in m["icons"]:
        assert _req(bridge, "GET", icon["src"])[0] == 200
    st, ct, body = _req(bridge, "GET", "/sw.js")
    assert st == 200 and "javascript" in ct and b"caches" not in body                 # never caches the token page


# --------------------------------------------------------------------------------------------- chat attachments
def test_chat_file_text_upload_image_and_outside_paths(monkeypatch, tmp_path):
    from core import ui_actions
    monkeypatch.setenv("FLEXIE_UPLOADS_DIR", str(tmp_path / "up"))
    (tmp_path / "up").mkdir()
    said, asked = [], []
    o = types.SimpleNamespace(speak=lambda t, **k: said.append(t), send_to_ui=lambda *a: None,
                              brain=types.SimpleNamespace(ask=lambda p, **k: asked.append(p) or "Answer."))
    ui_actions._chat_file(o, {"name": "notes.txt", "text": "milk, eggs", "question": "what to buy?"})
    assert said[-1] == "Answer." and "milk, eggs" in asked[-1] and "what to buy?" in asked[-1]
    ui_actions._chat_file(o, {"name": "e.txt", "text": "   "})
    assert "no text" in said[-1]
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    ui_actions._chat_file(o, {"name": "secret.txt", "path": str(tmp_path / "secret.txt")})
    assert "wasn't uploaded" in said[-1] and "private" not in asked[-1]
    (tmp_path / "up" / "d.txt").write_text("doc body", encoding="utf-8")
    ui_actions._chat_file(o, {"name": "d.txt", "path": str(tmp_path / "up" / "d.txt")})
    assert "doc body" in asked[-1] and "Summarise" in asked[-1]
    snips = []
    monkeypatch.setattr(ui_actions, "_snip", lambda orch, p, q: snips.append((p, q)))
    (tmp_path / "up" / "p.png").write_bytes(b"png")
    ui_actions._chat_file(o, {"name": "p.png", "path": str(tmp_path / "up" / "p.png"), "question": ""})
    assert snips == [(os.path.realpath(tmp_path / "up" / "p.png"), "Explain what this shows.")]


# --------------------------------------------------------------------------------------------- page wiring
def test_dashboard_loads_the_extras_safely():
    html = (ROOT / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")
    js = (ROOT / "interface" / "static" / "dash_extras.js").read_text(encoding="utf-8")
    assert '<script src="/static/dash_extras.js" defer></script>' in html and "dash_extras.css" in html
    assert 'rel="manifest"' in html and "manifest-src 'self'" in html and "frame-src blob:" in html
    assert "window.flexieTag" in html and "DASH_RENDER[k]" in html and "card.dataset.id = b.id" in html
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    for page in ("'chat'", "'inbox'", "'steps'", "'models'"):
        assert f"addPage({page}" in js
    for feature in ("openBuild", "X.wizard", "showKeys", "beforeinstallprompt", "flexieLang", "flexieHome", "CHAT_FILE", "PTT:start"):
        assert feature in js, feature
    assert 'sandbox' in js and "allow-same-origin" not in js                     # the preview can never read the token


def test_tamil_and_hindi_cover_every_nav_label():
    import re
    js = (ROOT / "interface" / "static" / "dash_extras.js").read_text(encoding="utf-8")
    html = (ROOT / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")
    navs = [re.sub(r"<[^>]+>", "", m).strip() for m in re.findall(r'<button class="nav"[^>]*>(.*?)</button>', html)]
    navs += ["Chat", "Inbox", "Agent steps", "AI models"]
    for lang in ("ta", "hi"):
        block = re.search(lang + r": \{(.*?)\}", js, re.S).group(1)
        for label in navs:
            assert f"'{label.replace('&amp;', '&')}':" in block, (lang, label)


def test_demo_build_drops_the_live_only_extras():
    demo = (ROOT / "demo" / "demo.html").read_text(encoding="utf-8")
    assert "dash_extras" not in demo and "manifest.webmanifest" not in demo
