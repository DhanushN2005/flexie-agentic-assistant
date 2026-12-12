"""The UI upgrade: popup turns/cards/chips/undo/history, orb rings, dashboard data + pages, themes."""
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------------------------- backend events
class _Orch:
    def __init__(self):
        self.ui = []

    def send_to_ui(self, tag, val):
        self.ui.append((tag, json.loads(val) if val.startswith("{") else val))


def test_turn_events_and_suggestions():
    from core import ui_events
    o = _Orch()
    tid = ui_events.turn_start(o, "play despacito")
    o._last_intent = "play_youtube"
    ui_events.step(o, 1, "play despacito on youtube", "ok")
    ui_events.card(o, "x", "Title", "Body", [{"label": "Open", "cmd": "open it"}] * 6)
    ui_events.turn_end(o, True)
    tags = [t for t, _ in o.ui]
    assert tags == ["TURN", "STEP", "CARD", "TURN", "SUGGEST"]
    assert o.ui[0][1]["phase"] == "start" and o.ui[0][1]["id"] == tid
    assert o.ui[3][1]["ok"] is True and o.ui[3][1]["intent"] == "play_youtube"
    assert len(o.ui[2][1]["actions"]) == 4 and "next song" in o.ui[4][1]["items"]
    o2 = _Orch()
    ui_events.turn_start(o2, "x")
    ui_events.turn_end(o2, False)                       # a failed turn offers no follow-ups
    assert [t for t, _ in o2.ui] == ["TURN", "TURN"]


def test_a_broken_screen_never_breaks_a_command():
    from core import ui_events

    class Bad:
        def send_to_ui(self, *a):
            raise OSError("no socket")
    ui_events.turn_start(Bad(), "x")
    ui_events.turn_end(Bad(), True)


def test_push_undo_tells_the_screen():
    from core.orchestrator import FlexieOrchestrator
    o = object.__new__(FlexieOrchestrator)
    o.undo_stack, o.sent = [], []
    o.send_to_ui = lambda tag, val: o.sent.append((tag, val))
    FlexieOrchestrator.push_undo(o, "the volume change", lambda: "ok")
    assert o.sent and o.sent[0][0] == "UNDO" and "the volume change" in o.sent[0][1]


# --------------------------------------------------------------------------------------------- dashboard data
def test_dashboard_sections_degrade_to_a_note_never_an_exception(monkeypatch):
    from core import dashboard_data as dd

    @dd._safe
    def broken(orch=None):
        raise RuntimeError("db locked")
    out = broken()
    assert out["items"] == [] and "RuntimeError" in out["note"]
    assert set(dd.SECTIONS) == {"builds", "memory", "usage", "routines", "timeline", "models3d",
                                "chat", "build_detail", "build_file", "steps", "models", "inbox"}


def test_routine_save_refuses_risky_steps_and_builtin_names(monkeypatch):
    from core import dashboard_data as dd
    from core.features import routines as rt
    store = {}
    monkeypatch.setattr(rt, "load", lambda: dict(store))
    monkeypatch.setattr(rt, "save", lambda data: store.update(data) or True)
    monkeypatch.setattr(rt, "builtin_routines", lambda orch=None: {"work mode": ["open chrome"]})
    assert dd.routine_save(None, "evening", ["weather", "delete all my files"])[0] is False
    assert dd.routine_save(None, "work mode", ["weather"])[0] is False
    assert dd.routine_save(None, "Evening", ["weather", "play lofi music"]) == (True, "Saved.")
    assert store == {"evening": ["weather", "play lofi music"]}


def test_3d_thumbnail_is_an_svg_data_uri(tmp_path):
    from core.dashboard_data import _thumb_svg
    obj = tmp_path / "cube.obj"
    obj.write_text("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv 0 0 1\nv 1 0 1\nv 1 1 1\nv 0 1 1\n"
                   "f 1 2 3 4\nf 5 6 7 8\nf 1 2 6 5\nf 2 3 7 6\n", encoding="utf-8")
    uri = _thumb_svg(str(obj))
    assert uri.startswith("data:image/svg+xml;base64,")
    import base64
    assert b"<polygon" in base64.b64decode(uri.split(",", 1)[1])


def test_builds_section_never_starts_the_job_or_agent_managers(monkeypatch):
    """Called from the dashboard's own process: starting the managers would run crash recovery on live runs."""
    from core import coding_agents as ca
    from core import dashboard_data as dd
    from core.jobs import manager
    monkeypatch.setattr(manager.JobManager, "get_instance", classmethod(lambda cls, *a: pytest.fail("job manager started")))
    monkeypatch.setattr(ca.CodingAgentManager, "get_instance", classmethod(lambda cls: pytest.fail("agent manager started")))
    assert "items" in dd.builds(None)


# --------------------------------------------------------------------------------------------- bridge route
def test_dash_route_needs_the_run_token():
    import io

    import interface.web_ui_bridge as br

    class H(br._AuthedUIHandler):
        def __init__(self, token):
            self.headers = {"X-Flexie-Token": token} if token else {}
            self.wfile = io.BytesIO()
            self.codes = []

        def send_error(self, code, *a):
            self.codes.append(code)

        def send_response(self, code, *a):
            self.codes.append(code)

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass
    for token, code in ((None, 403), ("wrong", 403)):
        h = H(token)
        h._serve_dash("routines")
        assert h.codes == [code]
    h = H(br.AUTH_TOKEN)
    h._serve_dash("nope")
    assert h.codes == [404]
    h = H(br.AUTH_TOKEN)
    h._serve_dash("routines")
    assert h.codes == [200] and "items" in json.loads(h.wfile.getvalue())


# --------------------------------------------------------------------------------------------- dashboard page
def test_dashboard_has_the_workspace_pages_themes_and_palette():
    html = (ROOT / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")
    for k in ("builds", "memory", "usage", "routines", "timeline", "models3d"):
        assert f'data-v="{k}"' in html and f'id="v-{k}"' in html and f'id="d-{k}"' in html
    assert "connect-src 'self'" in html and "X-Flexie-Token" in html
    assert 'html[data-theme="light"]' in html and 'id="dTheme"' in html and 'id="themeBtn"' in html
    assert "rememberCmd" in html and "palCommands" in html
    assert "rgba(255,255,255" not in html                   # every overlay follows the theme


# --------------------------------------------------------------------------------------------- popup + orb
def test_popup_turn_history_cards_chips_and_undo(flexie_ui):
    w, sent, app = flexie_ui
    m = w._handle_ui_message
    m("TURN:" + json.dumps({"phase": "start", "id": 7, "cmd": "make a 3d rocket"}))
    m("STEP:" + json.dumps({"id": 7, "n": 1, "label": "make a 3d rocket", "status": "ok"}))
    m("CARD:" + json.dumps({"id": 7, "title": "3D model: rocket", "actions": [{"label": "Bigger", "cmd": "make it bigger"}]}))
    m("UNDO:" + json.dumps({"id": 7, "label": "the volume change"}))
    m("SAY:Made a rocket.")
    m("TURN:" + json.dumps({"phase": "end", "id": 7, "ok": True, "ms": 1200, "intent": "model3d_create"}))
    m("SUGGEST:" + json.dumps({"id": 7, "items": ["make it bigger"]}))
    app.processEvents()
    P = w.panel
    assert w._turns[-1]["ok"] is True and "Made a rocket" in w._turns[-1]["reply"]
    assert P._cards_layout.count() == 1 and len(P._chip_buttons) == 1 and not P.btn_undo.isHidden()
    P._chip_buttons[0].click()
    P.btn_undo.click()
    assert sent[-2:] == ["make it bigger", "undo"]
    m("TURN:" + json.dumps({"phase": "start", "id": 8, "cmd": "next"}))   # a new command clears the extras
    assert P._cards_layout.count() == 0 and P.btn_undo.isHidden() and P.history_toggle.text() == "History · 2"


def test_orb_rings_and_dimming(flexie_ui):
    w, _sent, _app = flexie_ui
    w._handle_ui_message("JOB_STARTED:{'title': 'Notes'}")
    w._handle_ui_message("JOB_PHASE_DONE:{'phase': 'scaffold'}")
    assert w.overlay.progress == pytest.approx(0.2) and "Notes" in w._task_label
    w._handle_ui_message("JOB_DONE:{'title': 'Notes'}")
    assert w.overlay.progress is None
    w._handle_ui_message("VOICE_MUTED:1")
    assert w.overlay.muted and w.windowOpacity() < 0.7
    w._handle_ui_message("VOICE_MUTED:0")
    assert not w.overlay.muted and w.windowOpacity() == pytest.approx(1.0)


def test_popup_light_theme_round_trips(flexie_ui):
    w, _sent, _app = flexie_ui
    from interface import ui
    P = w.panel
    dark = P.container.styleSheet()
    P.set_theme(True)
    assert ui._POPUP_LIGHT and "#F8FAFE" in P.container.styleSheet()
    P.set_theme(False)
    assert not ui._POPUP_LIGHT and P.container.styleSheet() == dark


def test_dashboard_build_buttons_act_on_their_own_build(monkeypatch):
    """Resume / Fix used to send "resume build" (= the LATEST build); Continue sent a phrase nothing understood."""
    from core import dashboard_data as dd
    from core.jobs import handler

    class Job:
        def __init__(self, jid, title, error=""):
            self.id, self.title, self.error = jid, title, error

    class Mgr:
        calls = []
        jobs = {"a": Job("a", "Old app", "No module named 'flask'"), "b": Job("b", "Newest app")}

        def get_latest_job(self, job_id=None):
            return self.jobs.get(job_id) if job_id else self.jobs["b"]

        def is_job_live(self, job_id):
            return False

        def resume_job(self, job_id=None):
            Mgr.calls.append(("resume", job_id))
            return True

        def debug_job(self, feedback, job_id=None):
            Mgr.calls.append(("fix", job_id, feedback))
            return True
    monkeypatch.setattr(handler, "job_manager_for", lambda orch: Mgr())
    spoken = []
    orch = type("O", (), {"speak": lambda self, t, **k: spoken.append(t)})()
    assert dd.job_resume(orch, "a")[0] and Mgr.calls[-1] == ("resume", "a")
    assert dd.job_fix(orch, "a")[0] and Mgr.calls[-1] == ("fix", "a", "No module named 'flask'")
    assert dd.job_resume(orch, "zzz") == (False, "That build isn't on record any more.")
    html = (ROOT / "interface" / "web_ui_v2.html").read_text(encoding="utf-8")
    assert "actBtn('Resume', 'job_resume'" in html and "'agent_continue'" in html and "continue the coding agent" not in html
