"""Spotlight, push-to-talk, file drop, snip and ask, context chips, code cards, mini player, toasts, sounds, F1."""
import json
import os
import types
import zipfile

import pytest


# --------------------------------------------------------------------------------------------- pure helpers
def test_fuzzy_rank_prefers_prefix_and_word_starts_and_tolerates_typos():
    from interface.ui_extras import fuzzy_rank
    items = ["what's the weather", "what time is it", "set a timer for 5 minutes", "open notepad", "open Notepad"]
    assert fuzzy_rank("what", items)[:2] == ["what time is it", "what's the weather"]
    assert fuzzy_rank("timer", items) == ["set a timer for 5 minutes"]
    assert fuzzy_rank("wthr", items) == ["what's the weather"]                 # letters in order
    assert fuzzy_rank("open note", items) == ["open notepad"]                   # duplicates (any case) once
    assert fuzzy_rank("zzz", items) == [] and fuzzy_rank("", items) == []


def test_code_blocks_risk_and_runnable():
    from interface.ui_extras import code_blocks, code_risk, runnable
    md = "Here:\n```python\nprint('hi')\n```\nand\n```\n\n```\nthen ```bash\nls -la\n```"
    assert code_blocks(md) == [("python", "print('hi')"), ("bash", "ls -la")]   # empty block skipped
    assert code_blocks("no code") == [] and code_blocks("```py\nunclosed") == []
    assert runnable("python", "print(1)") and runnable("", "import os\nprint(os.name)")
    assert not runnable("bash", "ls") and not runnable("", "just words") and not runnable("python", "$ pip install x")
    assert not runnable("python", ">>> 1 + 1")
    assert code_risk("print(1)") == []
    assert "deletes files" in code_risk("import shutil\nshutil.rmtree('C:/x')")
    assert "runs other programs" in code_risk("import subprocess")
    assert "sends data over the network" in code_risk("requests.post(url)")


def test_save_snippet_extension_and_location(tmp_path):
    from interface.ui_extras import save_snippet
    p = save_snippet("javascript", "console.log(1)", folder=str(tmp_path))
    assert p.endswith(".js") and open(p, encoding="utf-8").read() == "console.log(1)\n"
    assert save_snippet("klingon", "x", folder=str(tmp_path)).endswith(".txt")


def test_chimes_are_small_valid_wavs_and_stay_silent_in_tests(tmp_path, monkeypatch):
    import wave

    from interface.ui_extras import Sounds, chime_wav
    data = chime_wav([880.0, 1175.0])
    p = tmp_path / "c.wav"
    p.write_bytes(data)
    with wave.open(str(p)) as w:
        assert w.getnchannels() == 1 and w.getnframes() > 1000
    assert len(data) < 30000
    s = Sounds(enabled=True)
    assert s.play("listen") is False                        # FLEXIE_NO_SOUNDS=1 from conftest
    assert Sounds(enabled=False).play("done") is False and s.play("nonsense") is False


# --------------------------------------------------------------------------------------------- file drop / snip
class _Brain:
    def __init__(self, answer="A summary."):
        self.answer, self.prompts = answer, []

    def ask(self, prompt, **kw):
        self.prompts.append(prompt)
        return self.answer


class _Refs:
    def __init__(self):
        self.pushed, self.forgot = [], []

    def push(self, kind, value):
        self.pushed.append((kind, value))

    def forget(self, text):
        self.forgot.append(text)
        return 1


def _orch(answer="A summary."):
    o = types.SimpleNamespace(said=[], ui=[], brain=_Brain(answer), ctx=types.SimpleNamespace(refs=_Refs()))
    o.speak = lambda t, **k: o.said.append(t)
    o.send_to_ui = lambda tag, val: o.ui.append((tag, val))
    return o


def test_drop_menu_matches_the_file_type(tmp_path):
    from core.ui_actions import actions_for
    names = lambda p: [a for a, _ in actions_for(str(p))]   # noqa: E731
    (tmp_path / "a.py").write_text("x=1")
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    (tmp_path / "a.png").write_bytes(b"png")
    (tmp_path / "m.obj").write_text("v 0 0 0")
    (tmp_path / "a.exe").write_bytes(b"MZ")
    assert names(tmp_path / "a.py")[:3] == ["explain", "summarize", "search"]
    assert names(tmp_path / "a.pdf") == ["summarize", "search", "open"]
    assert names(tmp_path / "a.png")[0] == "ocr" and names(tmp_path / "m.obj")[0] == "view3d"
    assert names(tmp_path / "a.exe") == ["open"]                 # unknown type: never "run" it, just open
    assert names(tmp_path) == ["open", "summarize"]


def test_read_text_handles_txt_docx_pdf_big_and_broken(tmp_path, monkeypatch):
    from core import ui_actions
    (tmp_path / "a.txt").write_text("hello world", encoding="utf-8")
    assert ui_actions.read_text(str(tmp_path / "a.txt")) == "hello world"
    d = tmp_path / "a.docx"
    with zipfile.ZipFile(d, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:p><w:t>Line one</w:t></w:p><w:p><w:t>Line two</w:t></w:p></w:document>")
    assert ui_actions.read_text(str(d)).split() == ["Line", "one", "Line", "two"]
    (tmp_path / "bad.docx").write_bytes(b"not a zip")
    assert ui_actions.read_text(str(tmp_path / "bad.docx")) == ""
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "PDF text here")
    doc.save(str(tmp_path / "a.pdf"))
    assert "PDF text here" in ui_actions.read_text(str(tmp_path / "a.pdf"))
    monkeypatch.setattr(ui_actions, "MAX_BYTES", 3)
    assert ui_actions.read_text(str(tmp_path / "a.txt")) == ""          # too big: never loaded


def test_file_actions_summary_search_missing_empty_and_offline(tmp_path):
    from core import ui_actions
    f = tmp_path / "notes.txt"
    f.write_text("Buy milk\nCall Ravi at 5\nbuy bread", encoding="utf-8")
    o = _orch()
    ui_actions._file_action(o, str(f), "summarize")
    assert o.said == ["A summary."] and "notes.txt" in o.brain.prompts[0] and o.ctx.refs.pushed[0][0] == "file"
    o = _orch()
    ui_actions._file_action(o, str(f), "search", "BUY")
    assert "2 times" in o.said[0] and "Buy milk" in o.ui[0][1] and not o.brain.prompts    # found: no AI needed
    o = _orch("Not in the document.")
    ui_actions._file_action(o, str(f), "search", "invoice")
    assert o.said == ["Not in the document."]
    o = _orch()
    ui_actions._file_action(o, str(f), "search", "  ")
    assert "What should I look for" in o.said[0]
    o = _orch()
    ui_actions._file_action(o, str(tmp_path / "gone.txt"), "summarize")
    assert "can't find gone.txt" in o.said[0]
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    o = _orch()
    ui_actions._file_action(o, str(tmp_path / "empty.txt"), "summarize")
    assert "couldn't read any text" in o.said[0]
    o = _orch("")                                                          # every AI provider down
    ui_actions._file_action(o, str(f), "explain")
    assert "try again" in o.said[0]
    o = _orch()
    ui_actions._file_action(o, str(tmp_path), "summarize")                 # a folder: its listing
    assert o.said == ["A summary."] and "notes.txt" in o.brain.prompts[0]


def test_snip_question_with_text_without_text_and_lost_file(tmp_path, monkeypatch):
    from core import ui_actions
    img = tmp_path / "s.png"
    img.write_bytes(b"png")
    monkeypatch.setattr(ui_actions, "ocr_image", lambda p: "TypeError: x is undefined")
    o = _orch("x was never set.")
    ui_actions._snip(o, str(img), "why?")
    assert o.said == ["x was never set."] and "TypeError" in o.brain.prompts[0] and "why?" in o.brain.prompts[0]
    card = json.loads([v for t, v in o.ui if t == "CARD"][0])
    assert card["image"] == str(img)
    o = _orch("")
    ui_actions._snip(o, str(img), "")                                      # AI down: still shows what it read
    assert "here is the text" in o.said[0] and any("TypeError" in v for t, v in o.ui if t == "SAY")
    monkeypatch.setattr(ui_actions, "ocr_image", lambda p: "")
    o = _orch()
    ui_actions._snip(o, str(img), "what is it")
    assert "couldn't read any text" in o.said[0] and not o.brain.prompts
    o = _orch()
    ui_actions._snip(o, str(tmp_path / "nope.png"), "x")
    assert "lost" in o.said[0]


def test_forget_context_chip():
    from core import ui_actions
    o = _orch()
    assert ui_actions.forget_context(o, "report.pdf") == 1 and o.ctx.refs.forgot == ["report.pdf"]
    assert ui_actions.forget_context(o, "   ") == 0


# --------------------------------------------------------------------------------------------- orchestrator
def test_push_to_talk_wakes_for_one_command_then_restores_sleep():
    from core.orchestrator import FlexieOrchestrator as O
    stopped = []
    o = types.SimpleNamespace(active=False, ui=[], voice=types.SimpleNamespace(is_speaking=True, stop=lambda: stopped.append(1)))
    o.send_to_ui = lambda tag, val: o.ui.append((tag, val))
    O._push_to_talk(o, True)
    assert o.active and o._ptt_armed and stopped and ("STATE", "LISTENING") in o.ui
    O._push_to_talk(o, True)                              # key repeat: remembers the ORIGINAL sleep state
    O._push_to_talk(o, False)
    O._ptt_used(o)
    assert o.active is False and not o._ptt_armed
    o.active = True
    O._push_to_talk(o, True)
    O._ptt_used(o)
    assert o.active is True                               # was awake: stays awake


def test_media_event_and_card_image():
    from core import ui_events
    o = _orch()
    ui_events.media(o, "lofi beats " * 20, "playing")
    ui_events.card(o, "snip", "Snip", image="C:/x.png")
    tag, val = o.ui[0]
    assert tag == "MEDIA" and json.loads(val)["state"] == "playing" and len(json.loads(val)["title"]) <= 90
    assert json.loads(o.ui[1][1])["image"] == "C:/x.png"
    ui_events.card(o, "x", "No image")
    assert "image" not in json.loads(o.ui[2][1])


# --------------------------------------------------------------------------------------------- Qt
def test_spotlight_ranks_history_first_and_runs_choice(flexie_ui):
    w, sent, app = flexie_ui
    w._turns.append({"cmd": "play lofi beats"})
    bar = w.spotlight_bar
    bar.open()
    assert bar.list.item(0).text() == "play lofi beats"           # empty box: your recent commands first
    bar.edit.setText("weath")
    assert bar.list.currentItem().text() == "what's the weather"
    bar._submit()
    assert sent[-1] == "what's the weather" and not bar.isVisible()
    bar.open()
    bar.edit.setText("search the web for ")
    bar.list.setCurrentRow(-1)
    bar._submit()
    assert bar.isVisible() and sent[-1] == "what's the weather"   # a template is completed, not sent half-done
    bar.edit.setText("tell me a joke about cats")
    bar.list.setCurrentRow(-1)
    bar._submit()
    assert sent[-1] == "tell me a joke about cats"
    w._on_hotkey_action("spotlight")
    w._on_hotkey_action("spotlight")
    assert not bar.isVisible()


def test_push_to_talk_button_sends_start_and_stop_once(flexie_ui):
    w, sent, _app = flexie_ui
    w.panel.btn_ptt.pressed.emit()
    w.panel.btn_ptt.pressed.emit()
    w.panel.btn_ptt.released.emit()
    assert [m for m in sent if m.startswith("PTT")] == ["PTT:start", "PTT:stop"]


def test_context_chips_and_media_bar(flexie_ui):
    w, sent, _app = flexie_ui
    chips = w.panel.context_chips
    w._handle_ui_message("CONTEXT:" + json.dumps([{"kind": "file", "label": "report.pdf", "age": 5},
                                                   {"kind": "url", "label": "a very long page title that goes on and on", "age": 9}]))
    assert not chips.isHidden() and len(chips.items) == 2
    btn = [chips._lay.itemAt(i).widget() for i in range(chips._lay.count()) if chips._lay.itemAt(i).widget()][1]
    btn.click()
    assert sent[-1] == "CTX_FORGET:report.pdf"
    assert "open report.pdf" in w._spotlight_items()
    w._handle_ui_message("CONTEXT:[]")
    assert chips.isHidden()
    w._handle_ui_message("CONTEXT:not json")                         # junk never breaks the popup
    bar = w.panel.media_bar
    w._handle_ui_message("MEDIA:" + json.dumps({"title": "Lofi", "state": "playing"}))
    assert not bar.isHidden() and bar.state == "playing" and not bar.btn_play.icon().isNull()
    bar.btn_play.click()
    assert sent[-1] == "pause the video"
    w._handle_ui_message("MEDIA:" + json.dumps({"title": "", "state": "paused"}))
    bar.btn_play.click()
    assert sent[-1] == "resume the video" and bar.title.text() == "Lofi"
    w._handle_ui_message("MEDIA:" + json.dumps({"title": "", "state": "stopped"}))
    assert bar.isHidden()


def test_code_in_a_reply_becomes_a_card_with_copy_save_run(flexie_ui, monkeypatch, tmp_path):
    w, _sent, app = flexie_ui
    w._offer_code("Try:\n```python\nprint('hi')\n```\n```bash\nls\n```")
    w._offer_code("Try:\n```python\nprint('hi')\n```\n```bash\nls\n```")      # the same reply: no duplicate cards
    assert w.panel._cards_layout.count() == 2
    w._code_action({"copy": "print('hi')"})
    assert app.clipboard().text() == "print('hi')"
    from interface import ui_extras
    ran = []
    monkeypatch.setattr(ui_extras, "run_python_snippet", lambda code: ran.append(code) or "x.py")
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.No)
    w._code_action({"run": "print(1)"})
    assert ran == []                                                         # said no: nothing runs
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Yes)
    w._code_action({"run": "print(1)"})
    assert ran == ["print(1)"]


def test_toasts_only_when_the_popup_is_closed_and_at_most_three(flexie_ui):
    w, _sent, app = flexie_ui
    w.panel.hide()
    for i in range(5):
        w._handle_ui_message("CARD:" + json.dumps({"kind": "build", "title": f"Build {i}", "actions": [{"label": "Open", "cmd": "x"}]}))
    assert len(w.toasts._toasts) == 3 and "Build 4" in w.toasts._toasts[-1].findChildren(type(w.panel.heard_label))[0].text()
    w._handle_ui_message("CARD:" + json.dumps({"kind": "weather", "title": "Sunny"}))
    assert len(w.toasts._toasts) == 3                                        # everyday answers never pop up
    for t in list(w.toasts._toasts):
        t.close()
    assert w.toasts._toasts == []


def test_undo_counts_down_then_hides(flexie_ui):
    w, _sent, _app = flexie_ui
    P = w.panel
    P.show_undo("closing Notepad")
    assert "(10s)" in P.btn_undo.text()
    for _ in range(9):
        P._undo_tick()
    assert "(1s)" in P.btn_undo.text() and not P.btn_undo.isHidden()
    P._undo_tick()
    assert P.btn_undo.isHidden()


def test_drop_a_file_and_snip_send_the_right_messages(flexie_ui, tmp_path, monkeypatch):
    w, sent, _app = flexie_ui
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    w._file_action(str(f), "summarize")
    assert json.loads(sent[-1].split(":", 1)[1]) == {"path": str(f), "action": "summarize", "query": ""}
    from PyQt6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))
    n = len(sent)
    w._file_action(str(f), "search")                                         # cancelled: nothing sent
    w._ask_about_snip(str(f))
    assert len(sent) == n
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("  ", True)))
    w._ask_about_snip(str(f))
    assert json.loads(sent[-1].split(":", 1)[1])["question"] == "Explain this"


def test_shortcuts_sheet_lists_every_shortcut():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication, QLabel

    from interface.ui_extras import SHORTCUTS, ShortcutsSheet
    app = QApplication.instance() or QApplication([])          # keep a reference: a dropped app crashes Qt
    sheet = ShortcutsSheet()
    text = " ".join(lb.text() for lb in sheet.findChildren(QLabel))
    assert all(k.split(" (")[0] in text for k, _ in SHORTCUTS) and app is not None
