"""Extra pieces of the floating UI, kept out of ui.py so each stays readable.

* SpotlightBar   - Alt+Space command bar with live matches (commands, your history, things Flexie has in mind)
* SnipOverlay    - drag a box on the screen; the picture goes to Flexie with a question
* ToastStack     - Flexie's own notifications (bottom-right) with real buttons, used while the popup is closed
* MediaBar       - mini player for what Flexie is playing
* ContextChips   - what Flexie is holding in mind, each with a ✕ to make it forget
* Sounds         - tiny generated chimes (no files shipped, nothing downloaded)
* code_blocks / code_risk / run_python_snippet - Copy / Save / Run for code in replies
* SHORTCUTS / ShortcutsSheet - every keyboard shortcut on one screen (F1)

Pure helpers (fuzzy_rank, code_blocks, code_risk, chime_wav) have no Qt dependency so the tests can use them directly.
"""
from __future__ import annotations

import io
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import wave

# ------------------------------------------------------------------ pure helpers

COMMANDS = [
    "what's the weather", "what time is it", "play some music", "pause the video", "next song",
    "volume up", "volume down", "mute your voice", "unmute your voice", "mute your voice for 10 minutes",
    "take a screenshot", "show screenshot", "open the web ui", "open notepad", "open chrome", "open downloads",
    "remind me in 10 minutes to stretch", "set a timer for 5 minutes", "what's on my calendar today",
    "read my emails", "summarize my unread emails", "latest news", "check system health", "battery status",
    "build a todo app", "build a 3d model of a chair", "status of the coding agent", "resume build", "fix the build",
    "search the web for ", "? ", "translate hello to tamil", "convert 10 km to miles", "calculate 15% of 2400",
    "what do you remember about me", "what did you do last", "undo", "go to sleep", "wake up",
    "lock the computer", "open settings", "clear the clipboard", "read the text on my screen",
]


def fuzzy_score(query: str, cand: str) -> float:
    """0 = no match. Every query word must appear in the candidate (as a word start beats inside a word)."""
    q = query.lower().strip()
    c = cand.lower()
    if not q:
        return 0.0
    if c.startswith(q):
        return 100.0 - len(c) / 100
    score = 0.0
    for w in q.split():
        i = c.find(w)
        if i < 0:
            # letters in order ("wthr" -> weather) as a weak last resort
            it = iter(c)
            if not all(ch in it for ch in w):
                return 0.0
            score += 1
        else:
            score += 6 if (i == 0 or not c[i - 1].isalnum()) else 3
    return score - len(c) / 200


def fuzzy_rank(query: str, items: list[str], limit: int = 8) -> list[str]:
    seen, scored = set(), []
    for it in items:
        key = it.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        s = fuzzy_score(query, it)
        if s > 0:
            scored.append((s, it))
    scored.sort(key=lambda x: -x[0])
    return [it for _, it in scored[:limit]]


_FENCE = re.compile(r"```[ \t]*([\w+#.-]*)[^\n]*\n(.*?)```", re.S)


def code_blocks(markdown: str, limit: int = 3) -> list[tuple[str, str]]:
    """[(language, code)] for fenced blocks of at least one real line."""
    out = []
    for m in _FENCE.finditer(markdown or ""):
        code = m.group(2).rstrip()
        if code.strip():
            out.append(((m.group(1) or "").lower(), code))
        if len(out) >= limit:
            break
    return out


_RISKY = [
    (r"\bshutil\.rmtree\b|\bos\.(?:remove|unlink|rmdir|removedirs)\b|\.unlink\(|\brmdir\b", "deletes files"),
    (r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b|\bPopen\b", "runs other programs"),
    (r"\bformat\s+[a-z]:|\bdiskpart\b|\bbcdedit\b|\breg\s+(?:add|delete)\b|\bwinreg\b", "changes the system"),
    (r"\brequests\.(?:post|put|delete)\b|\bsmtplib\b|\bsocket\b|\burllib\.request\b", "sends data over the network"),
    (r"\bctypes\b|\beval\(|\bexec\(|__import__", "runs low-level or hidden code"),
    (r"\bshutdown\b|\brestart\b.*\bcomputer\b", "can shut down the PC"),
]


def code_risk(code: str) -> list[str]:
    """Plain reasons this snippet needs a closer look before running (empty = nothing alarming found)."""
    return [why for pat, why in _RISKY if re.search(pat, code or "", re.I)]


def runnable(lang: str, code: str) -> bool:
    """Only Python is run, and only when it looks like Python (no shell session pasted as 'python')."""
    if lang not in ("", "py", "python", "python3"):
        return False
    if lang == "" and not re.search(r"^\s*(?:import |from \w+ import |def |print\(|for |if |class )", code, re.M):
        return False
    return not re.search(r"^\s*(?:\$|>>>|PS [A-Z]:\\|pip install)", code, re.M)


def snippet_dir() -> str:
    d = os.path.join(os.path.expanduser("~"), "Documents", "Flexie snippets")
    os.makedirs(d, exist_ok=True)
    return d


def save_snippet(lang: str, code: str, folder: str | None = None) -> str:
    ext = {"python": "py", "py": "py", "javascript": "js", "js": "js", "typescript": "ts", "html": "html",
           "css": "css", "json": "json", "bash": "sh", "sh": "sh", "powershell": "ps1", "ps1": "ps1",
           "sql": "sql", "java": "java", "c": "c", "cpp": "cpp", "csharp": "cs", "go": "go", "rust": "rs"}.get(lang, "txt")
    path = os.path.join(folder or snippet_dir(), time.strftime(f"snippet_%Y%m%d_%H%M%S.{ext}"))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(code + "\n")
    return path


def run_python_snippet(code: str) -> str:
    """Save and run in its OWN console window (the user sees output and can close it). Returns the file path."""
    path = save_snippet("python", code)
    exe = sys.executable.replace("pythonw.exe", "python.exe")
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(["cmd", "/k", exe, path], cwd=os.path.dirname(path), creationflags=flags)  # noqa: S603,S607
    return path


def chime_wav(freqs: list[float], ms: int = 140, volume: float = 0.22, rate: int = 22050) -> bytes:
    """A short soft chime (each frequency in turn, fade in/out). Returns WAV bytes."""
    frames = bytearray()
    n = int(rate * ms / 1000)
    for f in freqs:
        for i in range(n):
            env = min(1.0, i / (rate * 0.008)) * (1 - i / n) ** 2
            frames += struct.pack("<h", int(32767 * volume * env * math.sin(2 * math.pi * f * i / rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


class Sounds:
    """listen / done / error chimes. Written once to a small cache folder (about 20 KB), played asynchronously."""
    TONES = {"listen": [880.0, 1175.0], "done": [784.0, 1046.5], "error": [330.0, 247.0], "note": [1046.5]}

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._dir = os.path.join(tempfile.gettempdir(), "flexie_sounds")
        self._last = 0.0

    def path(self, name: str) -> str:
        p = os.path.join(self._dir, f"{name}.wav")
        if not os.path.exists(p):
            os.makedirs(self._dir, exist_ok=True)
            with open(p, "wb") as f:
                f.write(chime_wav(self.TONES[name]))
        return p

    def play(self, name: str) -> bool:
        if not self.enabled or name not in self.TONES or os.environ.get("FLEXIE_NO_SOUNDS") == "1":
            return False
        now = time.monotonic()
        if now - self._last < 0.35:              # never a burst of chimes
            return False
        self._last = now
        try:
            import winsound
            winsound.PlaySound(self.path(name), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return True
        except Exception:  # noqa: BLE001
            return False


SHORTCUTS = [
    ("Alt+Space", "Spotlight: type any command from anywhere"),
    ("Ctrl+Alt+Space (hold)", "Push to talk: speak without the wake word, release when done"),
    ("Ctrl+Alt+S", "Snip and ask: drag a box on the screen, then ask about it"),
    ("Ctrl+Alt+F", "Open or close the popup"),
    ("Esc", "Close the popup / Spotlight / snip"),
    ("Ctrl+L", "Jump to the command box in the popup"),
    ("F1", "This list"),
    ("Drop a file on the orb", "Summarise, explain, search inside, read text"),
    ("Right-click the orb", "Open the popup"),
    ("Right-click the mute button", "Mute for a set time"),
    ("Dashboard: Ctrl+K", "Command palette"),
    ("Dashboard: ?", "Dashboard shortcuts"),
]


# ------------------------------------------------------------------ Qt widgets
try:
    from PyQt6.QtCore import QRect, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
    from PyQt6.QtWidgets import (
        QDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ImportError:  # pragma: no cover - the helpers above stay importable without Qt
    QWidget = object  # type: ignore[assignment,misc]

_PANEL_CSS = """
QFrame#XPanel { background: rgba(10,19,36,245); border: 1px solid #23406B; border-radius: 16px; }
QLabel { color: #DDE8FF; background: transparent; }
QLabel#XHint { color: #8FA3C7; font-size: 11px; }
QLineEdit { background: transparent; border: none; color: #FFFFFF; font-size: 20px; padding: 6px 4px; }
QListWidget { background: transparent; border: none; color: #DDE8FF; font-size: 14px; outline: none; }
QListWidget::item { padding: 7px 10px; border-radius: 8px; }
QListWidget::item:selected { background: #17345E; color: #FFFFFF; }
QPushButton { background: #14284A; color: #DDE8FF; border: 1px solid #23406B; border-radius: 9px; padding: 5px 11px; }
QPushButton:hover { border-color: #3FA2FF; color: #FFFFFF; }
"""


_PANEL_CSS_LIGHT = """
QFrame#XPanel { background: rgba(255,255,255,250); border: 1px solid #D5DEEC; border-radius: 16px; }
QLabel { color: #0F172A; background: transparent; }
QLabel#XHint { color: #64748B; font-size: 11px; }
QLineEdit { background: transparent; border: none; color: #0F172A; font-size: 20px; padding: 6px 4px; }
QListWidget { background: transparent; border: none; color: #1E293B; font-size: 14px; outline: none; }
QListWidget::item { padding: 7px 10px; border-radius: 8px; }
QListWidget::item:selected { background: #E3EDFF; color: #0B3B8C; }
QPushButton { background: #F1F5FC; color: #1E293B; border: 1px solid #D5DEEC; border-radius: 9px; padding: 5px 11px; }
QPushButton:hover { border-color: #3F8CFF; color: #0B3B8C; }
"""
_LIGHT = False
_STYLED: list = []          # live floating windows that restyle when the theme changes


def set_light(light: bool) -> None:
    """Light or dark for Spotlight, notifications and the shortcuts sheet (follows the popup's theme)."""
    global _LIGHT
    _LIGHT = bool(light)
    for w in list(_STYLED):
        try:
            w.setStyleSheet(_PANEL_CSS_LIGHT if _LIGHT else _PANEL_CSS)
        except RuntimeError:              # already deleted
            _STYLED.remove(w)


def _panel(parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame(parent)
    frame.setObjectName("XPanel")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(16, 12, 16, 12)
    lay.setSpacing(8)
    outer = QVBoxLayout(parent)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addWidget(frame)
    parent.setStyleSheet(_PANEL_CSS_LIGHT if _LIGHT else _PANEL_CSS)
    _STYLED.append(parent)
    del _STYLED[:-50]
    return frame, lay


class SpotlightBar(QWidget):
    """Centred command bar. Enter runs the highlighted match (or exactly what you typed)."""
    submitted = pyqtSignal(str)

    def __init__(self, sources):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._sources = sources                 # callable -> list[str] (history first)
        _, lay = _panel(self)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Ask Flexie or type a command…")
        lay.addWidget(self.edit)
        self.list = QListWidget()
        self.list.setMaximumHeight(300)
        lay.addWidget(self.list)
        hint = QLabel("Enter run  ·  ↑↓ choose  ·  Tab complete  ·  start with ? for deep research  ·  Esc close")
        hint.setObjectName("XHint")
        lay.addWidget(hint)
        self.setFixedWidth(640)
        self.edit.textChanged.connect(self._refresh)
        self.edit.returnPressed.connect(self._submit)
        self.list.itemActivated.connect(lambda it: self._submit(it.text()))
        self.edit.installEventFilter(self)

    def open(self):
        screen = QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        self.edit.clear()
        self._refresh("")
        self.adjustSize()
        self.move(g.center().x() - self.width() // 2, g.top() + int(g.height() * 0.22))
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()

    def _refresh(self, text: str):
        self.list.clear()
        items = list(self._sources() or [])
        matches = fuzzy_rank(text, items) if text.strip() else items[:6]
        for m in matches:
            self.list.addItem(m)
        if matches:
            self.list.setCurrentRow(0 if text.strip() else -1)
        self.list.setVisible(bool(matches))
        row = self.list.sizeHintForRow(0) if matches else 0
        self.list.setFixedHeight(min(300, max(row, 30) * len(matches) + 8) if matches else 0)   # no empty space below
        self.adjustSize()

    def _submit(self, chosen: str | None = None):
        typed = self.edit.text()
        cur = self.list.currentItem()
        text = chosen or (cur.text() if cur is not None and self.list.currentRow() >= 0 else typed)
        if text in COMMANDS and text.endswith(" "):           # a template ("search the web for "): let them finish it
            self.edit.setText(text)
            return
        if not text.strip():
            return
        self.hide()
        self.submitted.emit(text.strip())

    def eventFilter(self, obj, ev):
        if obj is self.edit and ev.type() == ev.Type.KeyPress:
            k = ev.key()
            if k == Qt.Key.Key_Escape:
                self.hide()
                return True
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.list.count():
                row = self.list.currentRow() + (1 if k == Qt.Key.Key_Down else -1)
                self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
                return True
            if k == Qt.Key.Key_Tab and self.list.currentItem() is not None:
                self.edit.setText(self.list.currentItem().text())
                return True
        return super().eventFilter(obj, ev)

    def focusOutEvent(self, ev):  # noqa: N802
        super().focusOutEvent(ev)

    def changeEvent(self, ev):  # noqa: N802
        if ev.type() == ev.Type.ActivationChange and not self.isActiveWindow() and self.isVisible():
            QTimer.singleShot(120, lambda: self.hide() if not self.isActiveWindow() else None)
        super().changeEvent(ev)


class SnipOverlay(QWidget):
    """Freeze the screen under the mouse, drag a box, get the picture. Esc or a tiny box cancels."""
    snipped = pyqtSignal(str)

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._shot: QPixmap | None = None
        self._a = self._b = None

    def start(self):
        screen = QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()
        self._shot = screen.grabWindow(0)
        self._a = self._b = None
        self.setGeometry(screen.geometry())
        self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, _):  # noqa: N802
        p = QPainter(self)
        if self._shot is not None:
            p.drawPixmap(self.rect(), self._shot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if self._a and self._b:
            r = QRect(self._a, self._b).normalized()
            if self._shot is not None:
                sx = self._shot.width() / max(1, self.width())
                sy = self._shot.height() / max(1, self.height())
                src = QRect(int(r.x() * sx), int(r.y() * sy), int(r.width() * sx), int(r.height() * sy))
                p.drawPixmap(r, self._shot, src)
            p.setPen(QPen(QColor("#3FA2FF"), 2))
            p.drawRect(r)
        else:
            p.setPen(QColor("#FFFFFF"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Drag a box around what you want to ask about  ·  Esc to cancel")

    def mousePressEvent(self, e):  # noqa: N802
        self._a = self._b = e.position().toPoint()
        self.update()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._a is not None:
            self._b = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._a is None or self._shot is None:
            return
        r = QRect(self._a, e.position().toPoint()).normalized()
        self.hide()
        if r.width() < 8 or r.height() < 8:
            return
        sx = self._shot.width() / max(1, self.width())
        sy = self._shot.height() / max(1, self.height())
        crop = self._shot.copy(int(r.x() * sx), int(r.y() * sy), int(r.width() * sx), int(r.height() * sy))
        folder = os.path.join(tempfile.gettempdir(), "flexie_snips")
        os.makedirs(folder, exist_ok=True)
        for old in sorted(os.listdir(folder))[:-20]:          # keep only the last 20 snips
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
        path = os.path.join(folder, time.strftime("snip_%Y%m%d_%H%M%S.png"))
        if crop.save(path, "PNG"):
            self.snipped.emit(path)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.hide()


class _Toast(QWidget):
    closed = pyqtSignal(object)

    def __init__(self, title: str, body: str, actions: list, on_action, seconds: int):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        _, lay = _panel(self)
        head = QHBoxLayout()
        t = QLabel(f"<b>{_esc(title)}</b>")
        t.setWordWrap(True)
        head.addWidget(t, 1)
        x = QPushButton("✕")
        x.setFixedWidth(30)
        x.clicked.connect(self.close)
        head.addWidget(x)
        lay.addLayout(head)
        if body:
            b = QLabel(_esc(body[:220]))
            b.setObjectName("XHint")
            b.setWordWrap(True)
            lay.addWidget(b)
        if actions:
            row = QHBoxLayout()
            for a in actions[:3]:
                btn = QPushButton(str(a.get("label", ""))[:24])
                btn.clicked.connect(lambda _=False, act=a: (on_action(act), self.close()))
                row.addWidget(btn)
            row.addStretch(1)
            lay.addLayout(row)
        self.setFixedWidth(340)
        self._timer = QTimer(self, singleShot=True, timeout=self.close)
        self._timer.start(seconds * 1000)

    def enterEvent(self, e):  # noqa: N802 - hovering keeps it open
        self._timer.stop()
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._timer.start(4000)
        super().leaveEvent(e)

    def closeEvent(self, e):  # noqa: N802
        self.closed.emit(self)
        super().closeEvent(e)


class ToastStack:
    """Bottom-right notifications with buttons; at most 3 on screen, newest at the bottom."""
    MAX = 3

    def __init__(self, on_action):
        self._on_action = on_action
        self._toasts: list[_Toast] = []

    def show(self, title: str, body: str = "", actions: list | None = None, seconds: int = 10):
        while len(self._toasts) >= self.MAX:
            self._toasts[0].close()
        t = _Toast(title, body, actions or [], self._on_action, seconds)
        t.closed.connect(self._gone)
        self._toasts.append(t)
        t.adjustSize()
        t.show()
        self._place()
        return t

    def _gone(self, t):
        if t in self._toasts:
            self._toasts.remove(t)
            self._place()

    def _place(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        g = screen.availableGeometry()
        y = g.bottom() - 12
        for t in reversed(self._toasts):
            t.adjustSize()
            y -= t.height()
            t.move(g.right() - t.width() - 12, y)
            y -= 8


class MediaBar(QFrame):
    """⏮ ⏯ ⏭ 🔉 🔊 ✕ for what Flexie is playing. Hidden when nothing plays."""
    def __init__(self, run_cmd, glyph=None):
        super().__init__()
        self._glyph = glyph                     # ui._glyph: line icons that follow the theme (text symbols if None)
        self._buttons: dict = {}
        self.setObjectName("MediaBar")
        self.setStyleSheet("QFrame#MediaBar { background: rgba(17,31,57,170); border: 1px solid #1D3153; border-radius: 12px; }"
                           "QLabel { color: #DDE8FF; background: transparent; }"
                           "QPushButton { background: transparent; color: #DDE8FF; border: none; font-size: 15px; padding: 2px 6px; }"
                           "QPushButton:hover { color: #3FA2FF; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 6, 4)
        lay.setSpacing(2)
        self.title = QLabel("")
        self.title.setMinimumWidth(80)
        lay.addWidget(QLabel("♪"))
        lay.addWidget(self.title, 1)
        self._state = "stopped"
        self.btn_play = None
        for icon, glyph, tip, cmd in (("prev", "⏮", "Previous", "previous song"), ("pause", "⏯", "Play / pause", None),
                                      ("next", "⏭", "Next", "next song"), ("vol_down", "−", "Volume down", "volume down"),
                                      ("vol_up", "+", "Volume up", "volume up"), ("close", "✕", "Close the player", "close youtube")):
            b = QPushButton("" if self._glyph else glyph)
            self._buttons[icon] = b
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if cmd is None:
                self.btn_play = b
                b.clicked.connect(lambda: run_cmd("pause the video" if self._state == "playing" else "resume the video"))
            else:
                b.clicked.connect(lambda _=False, c=cmd: run_cmd(c))
            lay.addWidget(b)
        self.hide()
        self.recolor("#C9D6F2")

    def recolor(self, color: str):
        self._color = color
        if not self._glyph:
            return
        from PyQt6.QtCore import QSize
        from PyQt6.QtGui import QIcon
        for name, b in self._buttons.items():
            if name == "pause":
                name = "pause" if self._state == "playing" else "play"
            b.setIcon(QIcon(self._glyph(name, 16, color)))
            b.setIconSize(QSize(16, 16))

    def set_media(self, title: str, state: str):
        self._state = state
        if state == "stopped":
            self.hide()
            return
        if title:
            self.title.setText(title[:42] + ("…" if len(title) > 42 else ""))
            self.title.setToolTip(title)
        if self._glyph:
            self.recolor(getattr(self, "_color", "#C9D6F2"))
        else:
            self.btn_play.setText("⏸" if state == "playing" else "▶")
        self.show()

    @property
    def state(self) -> str:
        return self._state


class ContextChips(QFrame):
    """"What I know": the things 'it' / 'that' can mean right now. ✕ makes Flexie forget one."""
    def __init__(self, forget):
        super().__init__()
        self._forget = forget
        self.setStyleSheet("QPushButton { background: rgba(17,31,57,160); color: #B9C9E8; border: 1px solid #1D3153; "
                           "border-radius: 10px; padding: 2px 8px; font-size: 11px; } "
                           "QPushButton:hover { border-color: #FF6B6B; color: #FFFFFF; } QLabel { color: #8FA3C7; font-size: 11px; }")
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(4, 0, 4, 0)
        self._lay.setSpacing(5)
        self.items: list[dict] = []
        self.hide()

    ICONS = {"screenshot": "🖼", "file": "📄", "folder": "📁", "project": "🛠", "url": "🔗", "media": "♪"}

    def set_items(self, items: list[dict]):
        while self._lay.count():
            w = self._lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.items = [i for i in (items or []) if isinstance(i, dict) and i.get("label")][:4]
        if not self.items:
            self.hide()
            return
        self._lay.addWidget(QLabel("In mind:"))
        for it in self.items:
            label = str(it["label"])
            b = QPushButton(f"{self.ICONS.get(it.get('kind'), '•')} {label[:22]}{'…' if len(label) > 22 else ''}  ✕")
            b.setToolTip(f"Flexie will take 'it' / 'that' to mean this {it.get('kind', 'item')}. Click to make it forget.")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, lb=label: self._forget(lb))
            self._lay.addWidget(b)
        self._lay.addStretch(1)
        self.show()


class ShortcutsSheet(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        _, lay = _panel(self)
        lay.addWidget(QLabel("<b style='font-size:15px'>Flexie shortcuts</b>"))
        for keys, what in SHORTCUTS:
            row = QHBoxLayout()
            k = QLabel(f"<code style='color:#7CC4FF'>{_esc(keys)}</code>")
            k.setFixedWidth(190)
            row.addWidget(k)
            w = QLabel(_esc(what))
            w.setWordWrap(True)
            row.addWidget(w, 1)
            lay.addLayout(row)
        ok = QPushButton("Close (Esc)")
        ok.clicked.connect(self.accept)
        lay.addWidget(ok, alignment=Qt.AlignmentFlag.AlignRight)
        self.setFixedWidth(560)


class PushToTalkWatcher:
    """Ctrl+Alt+Space held: on press start, poll the real key state and report the release."""
    VK_SPACE = 0x20

    def __init__(self, on_change):
        self._on_change = on_change
        self.held = False
        self._timer = QTimer(interval=80, timeout=self._poll)
        self._since = 0.0

    def pressed(self):
        if self.held:
            return
        self.held = True
        self._since = time.monotonic()
        self._on_change(True)
        self._timer.start()

    def _poll(self):
        try:
            import ctypes
            down = bool(ctypes.windll.user32.GetAsyncKeyState(self.VK_SPACE) & 0x8000)
        except Exception:  # noqa: BLE001
            down = False
        if not down or time.monotonic() - self._since > 30:
            self.release()

    def release(self):
        if not self.held:
            return
        self.held = False
        self._timer.stop()
        self._on_change(False)


def _esc(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def image_label(path: str, width: int = 300):
    """A scaled picture for a card, or None when the file is missing or not an image."""
    if not path or not os.path.isfile(path):
        return None
    pm = QPixmap(path)
    if pm.isNull():
        return None
    lab = QLabel()
    lab.setPixmap(pm.scaledToWidth(min(width, pm.width()), Qt.TransformationMode.SmoothTransformation))
    lab.setToolTip(os.path.basename(path))
    return lab


__all__ = ["COMMANDS", "SHORTCUTS", "ContextChips", "MediaBar", "PushToTalkWatcher", "ShortcutsSheet", "SnipOverlay",
           "Sounds", "SpotlightBar", "ToastStack", "chime_wav", "code_blocks", "code_risk", "fuzzy_rank", "image_label",
           "run_python_snippet", "runnable", "save_snippet"]

