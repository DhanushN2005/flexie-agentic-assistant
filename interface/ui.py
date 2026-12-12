# Enhanced version with NEXT-GEN GLASSMORPHISM UI improvements
# Silence system-level rendering warnings from Qt C++ core
import ctypes
import logging
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes

import psutil

# ── Project root on sys.path ────────────────────────────────────────────────
# This file is launched AS A SCRIPT (``python interface/ui.py``, spawned by
# main.py), so Python puts ``interface/`` on sys.path — not the project root.
# Without this bootstrap every in-function ``from utils...`` import below would
# raise ModuleNotFoundError. That is fatal for connectivity: utils.udp_auth
# would be unavailable, so commands would be sent to the orchestrator WITHOUT
# the per-run token and silently rejected ("UDP: rejected message without valid
# token") — i.e. typing into the assistant appeared to do nothing.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from PyQt6.QtCore import (
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSequentialAnimationGroup,
    Qt,
    QThread,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PyQt6.QtNetwork import QHostAddress, QUdpSocket
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

sys.stderr = open(os.devnull, 'w')


_BRIDGE_PROC = None
_BRIDGE_CLEANUP_REGISTERED = False


def _terminate_bridge():
    """Stop the dashboard bridge subprocess this UI started (no stale bridges)."""
    global _BRIDGE_PROC
    proc, _BRIDGE_PROC = _BRIDGE_PROC, None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception as _e:
                logging.debug("[ui] bridge kill failed: %s", _e)


def _register_bridge_cleanup():
    global _BRIDGE_CLEANUP_REGISTERED
    if not _BRIDGE_CLEANUP_REGISTERED:
        import atexit
        atexit.register(_terminate_bridge)
        _BRIDGE_CLEANUP_REGISTERED = True


def _open_safe_link(url):
    """Open a clicked link only when it is http(s); file:, ms-msdt:, search-ms: and the rest are ignored."""
    try:
        if url.scheme().lower() in ("http", "https"):
            webbrowser.open(url.toString())
        else:
            logging.warning("blocked a %s: link in assistant text", url.scheme())
    except Exception as _e:  # noqa: BLE001
        logging.debug("[ui:link] %s", _e)


class HotkeyListener(QThread):
    hotkey_signal = pyqtSignal()          # Ctrl+Alt+F: popup
    action_signal = pyqtSignal(str)       # "spotlight" | "ptt" | "snip"
    # (id, modifiers, key, action, fallback modifiers). MOD_ALT 1, MOD_CONTROL 2, MOD_SHIFT 4, MOD_NOREPEAT 0x4000.
    # Plain Ctrl+F took Find away from every other app, so everything uses Ctrl+Alt or Alt.
    KEYS = ((99, 0x0003, 0x46, "popup", None),
            (98, 0x4001, 0x20, "spotlight", 0x4006),      # Alt+Space, or Ctrl+Shift+Space if another app owns it
            (97, 0x4003, 0x20, "ptt", None),              # Ctrl+Alt+Space (hold)
            (96, 0x4003, 0x53, "snip", None))             # Ctrl+Alt+S
    registered: dict = {}

    def run(self):
        user32 = ctypes.windll.user32
        actions = {}
        for hid, mods, vk, name, alt in self.KEYS:
            ok = user32.RegisterHotKey(None, hid, mods, vk)
            if not ok and alt is not None:
                ok = user32.RegisterHotKey(None, hid, alt, vk)
                mods = alt if ok else mods
            if ok:
                actions[hid] = name
                HotkeyListener.registered[name] = mods
            else:
                logging.info("[hotkeys] %s shortcut is taken by another app", name)
        if not actions:
            return
        try:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312:  # WM_HOTKEY
                    name = actions.get(int(msg.wParam))
                    if name == "popup":
                        self.hotkey_signal.emit()
                    elif name:
                        self.action_signal.emit(name)
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hid in actions:
                user32.UnregisterHotKey(None, hid)

class FlexieConfig:
    MODES = {
        "professional": {"accent": "#00BFFF", "glow": 25, "speed": 2000, "bg_tint": (10, 20, 30, 220), "secondary": "#0080FF"},
        "developer":    {"accent": "#00FF87", "glow": 25, "speed": 2200, "bg_tint": (5, 25, 18, 220), "secondary": "#00A85A"},
        "hacker":       {"accent": "#FF003C", "glow": 35, "speed": 1200, "bg_tint": (25, 5, 10, 220), "secondary": "#8B0018"},
        "minimal":      {"accent": "#C0C0C0", "glow": 20, "speed": 1800, "bg_tint": (15, 15, 15, 230), "secondary": "#707070"},
        "focus":        {"accent": "#A970FF", "glow": 25, "speed": 2200, "bg_tint": (18, 10, 30, 220), "secondary": "#5B2EA6"},
    }

class ModernSlider(QSlider):
    def __init__(self, orientation, parent=None, c1="#2F8CFF", c2="#18C8F0"):
        super().__init__(orientation, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(22)
        self.setStyleSheet(f"""
            QSlider {{ background: transparent; }}
            QSlider::groove:horizontal {{
                height: 6px;
                background: #1A2848;
                border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                background: #FFFFFF;
                width: 16px;
                height: 16px;
                margin: -6px 0;
                border-radius: 9px;
                border: 1px solid #DDE5F5;
            }}
            QSlider::handle:horizontal:hover {{ border: 2px solid {c2}; }}
            QSlider::sub-page:horizontal {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c1}, stop:1 {c2});
                border-radius: 3px;
            }}
        """)


class CustomProgressBar(QProgressBar):
    def __init__(self, c1="#2F8CFF", c2="#18D6E8", parent=None):
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setTextVisible(False)
        self.setRange(0, 100)
        self._colors = None
        self.set_colors(c1, c2)

    def set_colors(self, c1, c2):
        if self._colors == (c1, c2):
            return
        self._colors = (c1, c2)
        self.setStyleSheet(_themed(f"""
            QProgressBar {{
                border: none;
                background: #1A2848;
                border-radius: 4px;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c1}, stop:1 {c2});
                border-radius: 4px;
            }}
        """))

class ApiKeysDialog(QDialog):
    """Glassmorphism settings dialog for all LLM provider API keys + model picker."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Flexie — AI Provider Keys & Models")
        self.setModal(True)
        self.setMinimumWidth(580)
        self.setMaximumWidth(660)
        self.setStyleSheet("""
            QDialog { background: rgba(8,12,20,248); border-radius: 16px; border: 1px solid rgba(0,255,100,55); }
            QLabel { color: rgba(255,255,255,200); font-size: 11px; }
            QLabel#DialogTitle { color: #FFFFFF; font-size: 16px; font-weight: 800; letter-spacing: 2px; }
            QLabel#Help { color: rgba(0,255,100,180); font-size: 10px; }
            QLabel#Status { color: #00FF41; font-size: 11px; font-weight: 600; }
            QLineEdit { background: rgba(0,0,0,90); border: 1px solid rgba(0,255,100,22); border-radius: 8px; color: #FFFFFF; padding: 8px 10px; font-size: 11px; }
            QLineEdit:focus { border: 1px solid rgba(0,255,100,90); background: rgba(0,255,100,6); }
            QComboBox { background: rgba(0,0,0,90); border: 1px solid rgba(0,255,100,22); border-radius: 8px; color: #FFFFFF; padding: 6px 10px; font-size: 11px; }
            QComboBox:hover { border: 1px solid rgba(0,255,100,70); }
            QComboBox QAbstractItemView { background: rgba(8,14,22,252); color: #FFFFFF; selection-background-color: rgba(0,255,100,30); border: 1px solid rgba(0,255,100,30); }
            QPushButton { background: rgba(0,255,100,6); color: #FFFFFF; border-radius: 8px; padding: 8px 14px; font-weight: 600; border: 1px solid rgba(0,255,100,18); }
            QPushButton:hover { background: rgba(0,255,100,20); border: 1px solid rgba(0,255,100,60); }
            QPushButton#SaveBtn { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #00CC55, stop:1 #006622); border: 1px solid rgba(0,255,100,60); padding: 10px; font-size: 13px; }
            QPushButton#SaveBtn:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #00FF66, stop:1 #008833); }
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(12)
        title = QLabel("🔑  AI PROVIDER KEYS  +  MODELS")
        title.setObjectName("DialogTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(title)
        subtitle = QLabel("Keys + model per provider. ACTIVE picks who answers. AUTO = fallback Groq → OpenAI → DeepSeek → Gemini → Claude → Ollama")
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: rgba(255,255,255,120); font-size: 10px;")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(subtitle)
        # Active provider selector
        active_row = QHBoxLayout()
        active_row.addWidget(QLabel("⚡ Active Provider:"))
        self.active_combo = QComboBox()
        self.active_combo.addItems(["auto (fallback chain)", "groq", "openai", "deepseek", "gemini", "anthropic", "mistral", "ollama"])
        self.active_combo.setMinimumHeight(32)
        active_row.addWidget(self.active_combo, 1)
        outer.addLayout(active_row)
        # Search filter
        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("🔍 Filter providers (groq, openai, deepseek...)")
        self.search_edit.setMinimumHeight(30)
        self.search_edit.setStyleSheet("QLineEdit { background: rgba(255,255,255,8); border-radius: 8px; padding: 6px 12px; }")
        search_row.addWidget(self.search_edit, 1)
        self.search_clear = QPushButton("✕")
        self.search_clear.setFixedSize(28, 28)
        self.search_clear.clicked.connect(lambda: self.search_edit.clear())
        search_row.addWidget(self.search_clear)
        outer.addLayout(search_row)
        # Priority hint
        prio = QLabel("Priority: Groq(1) → OpenAI(2) → DeepSeek(3) → Gemini(4) → Claude(5) → Ollama(fallback)")
        prio.setStyleSheet("color: rgba(255,255,255,70); font-size: 9px;")
        prio.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(prio)
        # Scroll area for providers
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QWidget#ScrollContent { background: transparent; }")
        scroll.setMaximumHeight(460)
        content = QFrame()
        content.setObjectName("ScrollContent")
        self.form_layout = QVBoxLayout(content)
        self.form_layout.setSpacing(14)
        self.form_layout.setContentsMargins(4, 4, 4, 4)
        self.fields = {}
        self.model_combos = {}
        self.provider_boxes = {}
        self.status_label = QLabel("")
        self.status_label.setObjectName("Status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.hide()
        try:
            from utils.config import SUPPORTED_PROVIDERS
            providers = list(SUPPORTED_PROVIDERS.items())
        except Exception:
            providers = []
        _icons = {"groq":"⚡","gemini":"✦","openai":"🤖","deepseek":"🧠","anthropic":"◆","mistral":"🌬️","cohere":"🌀","together":"🔗","ollama":"💻"}
        for pid, meta in providers:
            box = QFrame()
            box.setStyleSheet("QFrame { background: rgba(255,255,255,6); border: 1px solid rgba(255,255,255,10); border-radius: 10px; }")
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(10, 10, 10, 10)
            box_layout.setSpacing(6)
            header = QHBoxLayout()
            icon = _icons.get(pid, "●")
            prio_num = list(SUPPORTED_PROVIDERS.keys()).index(pid) + 1 if pid in SUPPORTED_PROVIDERS else 99
            lbl = QLabel(f"{icon}  {meta['label']}  (#{prio_num} • {meta['env']})")
            lbl.setStyleSheet("font-weight: 700; color: #FFFFFF; font-size: 11px; background: transparent; border: none;")
            header.addWidget(lbl)
            header.addStretch()
            # Live key status dot
            _dot = QLabel("●")
            _dot.setStyleSheet("color: rgba(255,255,255,40); font-size: 10px; background: transparent; border: none;")
            _dot.setObjectName(f"dot_{pid}")
            header.addWidget(_dot)
            help_lbl = QLabel(f"↗ {meta['help']}")
            help_lbl.setStyleSheet("color: rgba(0,210,255,90); font-size: 9px; background: transparent; border: none;")
            header.addWidget(help_lbl)
            box_layout.addLayout(header)
            # Key row
            key_row = QHBoxLayout()
            key_row.addWidget(QLabel("Key:"))
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText(meta['placeholder'] + " — leave empty to keep")
            edit.setMinimumHeight(32)
            key_row.addWidget(edit, 1)
            toggle = QPushButton("👁")
            toggle.setFixedSize(32, 32)
            toggle.setCheckable(True)
            def make_toggle(e=edit, b=toggle):
                def _t(checked):
                    e.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
                    b.setText("🙈" if checked else "👁")
                return _t
            toggle.toggled.connect(make_toggle())
            key_row.addWidget(toggle)
            box_layout.addLayout(key_row)
            # Model row
            model_row = QHBoxLayout()
            model_row.addWidget(QLabel("Model:"))
            combo = QComboBox()
            combo.setEditable(True)
            combo.setMinimumHeight(30)
            models = meta.get("models", [meta.get("default_model","")])
            for m in models:
                combo.addItem(m)
            combo.setPlaceholderText(meta.get("default_model",""))
            model_row.addWidget(combo, 1)
            box_layout.addLayout(model_row)
            self.form_layout.addWidget(box)
            self.fields[pid] = edit
            self.model_combos[pid] = combo
            self.provider_boxes[pid] = box
            # Live validation wiring
            def make_validate(p=pid, e=edit, d=_dot, meta=meta):
                def _v(txt):
                    prefix = meta.get("prefix","")
                    has = bool(txt.strip())
                    if not has:
                        # Show saved state
                        try:
                            from utils.config import Config as _C
                            has_saved = bool(_C.get_api_key(p))
                            d.setStyleSheet("color: #00FF41; font-size: 10px; background: transparent; border: none;" if has_saved else "color: rgba(255,255,255,40); font-size: 10px; background: transparent; border: none;")
                        except Exception as _e:
                            logging.debug("[interface/ui.py:291] Swallowed exception: %s: %s", type(_e).__name__, _e)
                        e.setStyleSheet("background: rgba(0,0,0,80); border: 1px solid rgba(255,255,255,15); border-radius: 8px;")
                    elif prefix and not txt.strip().startswith(prefix):
                        d.setStyleSheet("color: #FFD700; font-size: 10px; background: transparent; border: none;")
                        e.setStyleSheet("background: rgba(255,215,0,10); border: 1px solid rgba(255,215,0,50); border-radius: 8px;")
                    else:
                        d.setStyleSheet("color: #00FF41; font-size: 10px; background: transparent; border: none;")
                        e.setStyleSheet("background: rgba(0,0,0,80); border: 1px solid rgba(0,255,65,40); border-radius: 8px;")
                return _v
            edit.textChanged.connect(make_validate())
        # Ollama section
        ollama_box = QFrame()
        ollama_box.setStyleSheet("QFrame { background: rgba(255,255,255,6); border: 1px solid rgba(255,255,255,10); border-radius: 10px; }")
        ollama_layout = QVBoxLayout(ollama_box)
        ollama_layout.setContentsMargins(10, 10, 10, 10)
        ollama_layout.setSpacing(6)
        ollama_header = QHBoxLayout()
        ollama_lbl = QLabel("Ollama (Local)")
        ollama_lbl.setStyleSheet("font-weight: 700; color: #FFFFFF; font-size: 11px; background: transparent; border: none;")
        ollama_header.addWidget(ollama_lbl)
        ollama_header.addStretch()
        ollama_help = QLabel("↗ ollama.com")
        ollama_help.setStyleSheet("color: rgba(0,210,255,90); font-size: 9px; background: transparent; border: none;")
        ollama_header.addWidget(ollama_help)
        ollama_layout.addLayout(ollama_header)
        ollama_url_row = QHBoxLayout()
        ollama_url_row.addWidget(QLabel("URL:"))
        self.ollama_edit = QLineEdit()
        self.ollama_edit.setPlaceholderText("http://localhost:11434/api/generate")
        self.ollama_edit.setMinimumHeight(30)
        ollama_url_row.addWidget(self.ollama_edit, 1)
        ollama_layout.addLayout(ollama_url_row)
        ollama_model_row = QHBoxLayout()
        ollama_model_row.addWidget(QLabel("Model:"))
        self.ollama_model_combo = QComboBox()
        self.ollama_model_combo.setEditable(True)
        self.ollama_model_combo.addItems(["tinyllama:latest", "llama3:latest", "llama3.1:latest", "mistral:latest", "gemma2:latest", "qwen2.5:latest", "phi3:latest"])
        self.ollama_model_combo.setMinimumHeight(30)
        ollama_model_row.addWidget(self.ollama_model_combo, 1)
        ollama_layout.addLayout(ollama_model_row)
        self.form_layout.addWidget(ollama_box)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        outer.addWidget(self.status_label)
        btn_row = QHBoxLayout()
        self.btn_test = QPushButton("🧪 Test")
        self.btn_save = QPushButton("💾 Save & Reload")
        self.btn_save.setObjectName("SaveBtn")
        self.btn_cancel = QPushButton("Cancel")
        btn_row.addWidget(self.btn_test)
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_cancel)
        outer.addLayout(btn_row)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save.clicked.connect(self._save)
        self.btn_test.clicked.connect(self._test)
        # Search filter wiring
        def _filter(txt):
            q = txt.lower().strip()
            for pid, box in self.provider_boxes.items():
                show = not q or q in pid or q in box.findChild(QLabel).text().lower() if box.findChild(QLabel) else True
                # Simpler: check pid and label
                try:
                    from utils.config import SUPPORTED_PROVIDERS as _SP
                    meta = _SP[pid]
                    show = not q or q in pid or q in meta['label'].lower() or q in meta['env'].lower()
                except Exception as _e:
                    logging.debug("[interface/ui.py:357] Swallowed exception: %s: %s", type(_e).__name__, _e)
                box.setVisible(show)
        self.search_edit.textChanged.connect(_filter)
        self._load_existing()
        # Init dot colors
        try:
            from utils.config import Config as _C
            for pid, dot in [(p, self.findChild(QLabel, f"dot_{p}")) for p in self.fields]:
                if dot:
                    has = bool(_C.get_api_key(pid))
                    dot.setStyleSheet("color: #00FF41; font-size: 10px; background: transparent; border: none;" if has else "color: rgba(255,255,255,40); font-size: 10px; background: transparent; border: none;")
        except Exception as _e:
            logging.debug("[interface/ui.py:368] Swallowed exception: %s: %s", type(_e).__name__, _e)

    def _load_existing(self):
        try:
            from utils.config import SUPPORTED_PROVIDERS, Config
            # Active provider
            active = getattr(Config, 'ACTIVE_PROVIDER', 'auto')
            idx = self.active_combo.findText(active, 0) if active != "auto" else 0
            # find auto entry
            for i in range(self.active_combo.count()):
                if self.active_combo.itemText(i).startswith("auto"):
                    if active == "auto":
                        idx = i
                        break
                elif self.active_combo.itemText(i) == active:
                    idx = i
                    break
            self.active_combo.setCurrentIndex(max(0, idx))
            for pid in self.fields:
                meta = SUPPORTED_PROVIDERS[pid]
                raw = Config.get_api_key(pid)
                if raw:
                    self.fields[pid].setPlaceholderText(raw[:4] + "•" * max(4, len(raw)-8) + raw[-4:] + "  (saved)")
                self.fields[pid].setText("")
                # Model
                cur_model = Config.get_model(pid)
                combo = self.model_combos[pid]
                # Ensure cur_model is in combo
                if cur_model and combo.findText(cur_model) == -1:
                    combo.addItem(cur_model)
                combo.setCurrentText(cur_model or meta.get("default_model",""))
            from utils.config import Config as C
            self.ollama_edit.setText(C.OLLAMA_URL if C.OLLAMA_URL != "http://localhost:11434/api/generate" else "")
            self.ollama_edit.setPlaceholderText(C.OLLAMA_URL)
            self.ollama_model_combo.setCurrentText(C.OLLAMA_MODEL)
        except Exception as _e:
            logging.debug("[interface/ui.py:421] Swallowed exception: %s: %s", type(_e).__name__, _e)

    def _collect_updates(self) -> dict:
        updates = {}
        for pid, edit in self.fields.items():
            txt = edit.text().strip()
            if txt:
                from utils.config import SUPPORTED_PROVIDERS
                env = SUPPORTED_PROVIDERS[pid]["env"]
                updates[env] = txt
        # Models
        for pid, combo in self.model_combos.items():
            txt = combo.currentText().strip()
            if txt:
                from utils.config import SUPPORTED_PROVIDERS
                menv = SUPPORTED_PROVIDERS[pid]["model_env"]
                # Only save if changed from default or current
                from utils.config import Config
                cur = Config.get_model(pid)
                if txt != cur:
                    updates[menv] = txt
        ollama_txt = self.ollama_edit.text().strip()
        if ollama_txt:
            updates["OLLAMA_URL"] = ollama_txt
        om = self.ollama_model_combo.currentText().strip()
        if om:
            from utils.config import Config
            if om != Config.OLLAMA_MODEL:
                updates["OLLAMA_MODEL"] = om
        # Active provider
        active_txt = self.active_combo.currentText().strip()
        active_val = "auto" if active_txt.startswith("auto") else active_txt
        from utils.config import Config as C
        if active_val != getattr(C, 'ACTIVE_PROVIDER', 'auto'):
            updates["ACTIVE_PROVIDER"] = active_val
        return updates

    def _save(self):
        updates = self._collect_updates()
        if not updates:
            self._show_status("No changes to save.", "#FFD700")
            return
        try:
            from utils.config import Config
            ok = Config.set_many_keys(updates)
            if ok:
                try:
                    import socket

                    from utils.udp_auth import pack as _udp_pack
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.sendto(_udp_pack("RELOAD_BRAIN").encode("utf-8"), ("127.0.0.1", 9887))
                    s.close()
                except Exception as _e:
                    logging.debug("[interface/ui.py:452] Swallowed exception: %s: %s", type(_e).__name__, _e)
                self._show_status(f"Saved {len(updates)} change(s). Reloading brain…", "#00FF41")
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(1200, self.accept)
            else:
                self._show_status("Failed to write .env — check permissions.", "#FF3B30")
        except Exception as e:
            self._show_status(f"Error: {e}", "#FF3B30")

    def _test(self):
        try:
            from utils.config import Config as C
            preview = []
            from utils.config import SUPPORTED_PROVIDERS
            for pid, meta in SUPPORTED_PROVIDERS.items():
                edit_txt = self.fields[pid].text().strip()
                has = bool(edit_txt or C.get_api_key(pid))
                icon = "✅" if has else "⚪"
                model = self.model_combos[pid].currentText().strip() or C.get_model(pid)
                preview.append(f"{icon} {meta['label']}:{model}")
            active = self.active_combo.currentText()
            msg = f"Active: {active} | " + " | ".join(preview[:4])
            self._show_status(msg, "#00D2FF")
        except Exception as e:
            self._show_status(f"Test error: {e}", "#FF3B30")

    def _show_status(self, msg: str, color: str):
        self.status_label.setText(msg)
        self.status_label.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")
        self.status_label.show()

# ── Control panel (right-click the orb) ─────────────────────────────────────
# Colours match the web dashboard so the two look like one product.
_PAL = {
    "bg": "#0A1122", "bg2": "#070D1B", "card": "#0E1930", "card2": "#111F39",
    "border": "#1D3153", "blue": "#258BFF", "violet": "#8050FF", "cyan": "#18D6E8",
    "green": "#10D9A0", "orange": "#FFB547", "bad": "#FF5575", "text": "#EAF1FF",
    "muted": "#8A9BBE",
}

# state -> (title, hint, colour key)
# Light theme for the popup: the dark palette's colours mapped to light ones ("white" text on coloured buttons stays).
_LIGHT_MAP = [
    ("#0C1530", "#F8FAFE"), ("#080F22", "#FFFFFF"), ("#0B1030", "#F3F5FC"),
    ("rgba(17, 31, 57, 170)", "rgba(255, 255, 255, 235)"), ("rgba(17,31,57,150)", "rgba(255,255,255,235)"),
    ("rgba(14, 25, 48, 220)", "#FFFFFF"), ("rgba(20, 36, 70, 230)", "#F2F6FD"), ("rgba(10, 18, 36, 200)", "#FFFFFF"),
    ("rgba(8, 14, 30, 220)", "#FFFFFF"), ("rgba(10,18,36,240)", "rgba(255,255,255,245)"), ("#0E1930", "#FFFFFF"),
    ("#1D3153", "#DCE3F0"), ("#2A4270", "#C2CDE3"), ("#4A6FB0", "#93A9D6"), ("#1A2848", "#E2E8F2"),
    ("rgba(255,255,255,6)", "rgba(15,23,42,6)"), ("rgba(255,255,255,18)", "rgba(15,23,42,14)"),
    ("#EAF1FF", "#0F172A"), ("color: #FFFFFF", "color: #0F172A"), ("#A9B8D6", "#475569"), ("#C9D6F2", "#334155"),
    ("#8A9BBE", "#64748B"), ("#9FB0D0", "#475569"), ("#8FB4FF", "#2563EB"), ("#9FF0D4", "#047857"),
    ("rgba(255,255,255,70)", "rgba(15,23,42,90)"), ("#6E7FA3", "#64748B"),
    # mini player, "in mind" chips, code cards (interface/ui_extras.py)
    ("rgba(17,31,57,170)", "rgba(241,245,252,240)"), ("rgba(17,31,57,160)", "#F1F5FC"), ("#DDE8FF", "#1E293B"),
    ("#B9C9E8", "#334155"), ("#8FA3C7", "#64748B"), ("color: #CFE3FF", "color: #0F172A"), ("rgba(0,0,0,90)", "#EEF3FB"),
]
_POPUP_LIGHT = False


def _themed(css: str) -> str:
    if not _POPUP_LIGHT or not css:
        return css
    for dark, light in _LIGHT_MAP:
        css = css.replace(dark, light)
    return css


_STATE_TEXT = {
    "LISTENING":  ("Listening…", "Say something or ask a question", "green"),
    "WAKE":       ("Listening…", "Go ahead, I'm listening", "green"),
    "PROCESSING": ("Thinking…", "Working on your request", "blue"),
    "THINKING":   ("Thinking…", "Working on your request", "blue"),
    "SPEAKING":   ("Speaking…", "Here's what I found", "violet"),
    "IDLE":       ("Ready", "Type below or say the wake word", "cyan"),
    "SUCCESS":    ("Done", "That's finished", "green"),
    "WARNING":    ("Heads up", "Something needs your attention", "orange"),
    "ALERT":      ("Attention", "Something needs your attention", "bad"),
    "ERROR":      ("Something went wrong", "Check the dashboard for details", "bad"),
    "SLEEP":      ("Resting", "Click the orb or say the wake word", "muted"),
    "MINIMIZED":  ("Resting", "Click the orb or say the wake word", "muted"),
}
_ACTIVE_STATES = {"LISTENING", "WAKE", "PROCESSING", "THINKING", "SPEAKING"}


def _glyph(name, size=18, color="#FFFFFF"):
    """Small line icon drawn with QPainter (no image files, no downloads)."""
    dpr = 2
    px = QPixmap(size * dpr, size * dpr)
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    u = size / 24.0
    c = QColor(color)
    pen = QPen(c, max(1.5, 1.8 * u))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    def R(x, y, w, h):
        return QRectF(x * u, y * u, w * u, h * u)

    def L(x1, y1, x2, y2):
        p.drawLine(QPointF(x1 * u, y1 * u), QPointF(x2 * u, y2 * u))

    def poly(points, fill=True):
        path = QPainterPath()
        path.moveTo(points[0][0] * u, points[0][1] * u)
        for x, y in points[1:]:
            path.lineTo(x * u, y * u)
        path.closeSubpath()
        if fill:
            p.fillPath(path, c)
        else:
            p.drawPath(path)

    if name == "cpu":
        p.drawRoundedRect(R(5, 5, 14, 14), 2.5 * u, 2.5 * u)
        p.fillRect(R(9, 9, 6, 6), c)
        for k in (9, 12, 15):
            L(k, 1.5, k, 4)
            L(k, 20, k, 22.5)
            L(1.5, k, 4, k)
            L(20, k, 22.5, k)
    elif name == "ram":
        p.drawRoundedRect(R(2, 7, 20, 10), 2 * u, 2 * u)
        for k in (6, 10, 14, 18):
            p.fillRect(R(k - 1.2, 10, 2.4, 4), c)
        for k in (5, 9, 15, 19):
            L(k, 17, k, 20)
    elif name == "battery":
        p.drawRoundedRect(R(6.5, 4, 11, 18), 2.5 * u, 2.5 * u)
        p.fillRect(R(9.5, 1.8, 5, 2.2), c)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(R(9, 9, 6, 10.5), 1 * u, 1 * u)
    elif name == "chat":
        path = QPainterPath()
        path.addRoundedRect(R(2.5, 3.5, 19, 14), 4.5 * u, 4.5 * u)
        p.drawPath(path)
        poly([(7, 17.2), (5.5, 21.5), (11.5, 17.2)], fill=False)
        L(7, 8.5, 17, 8.5)
        L(7, 12.5, 14, 12.5)
    elif name == "send":
        poly([(2.5, 11), (21.5, 2.5), (14, 21.5), (11, 13)])
        p.setPen(QPen(QColor(0, 0, 0, 70), 1.4 * u))
        L(11, 13, 21.5, 2.5)
    elif name == "gear":
        cx, cy = 12 * u, 12 * u
        p.setPen(QPen(c, 3.2 * u, cap=Qt.PenCapStyle.FlatCap))
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(QPointF(cx + math.cos(a) * 6.5 * u, cy + math.sin(a) * 6.5 * u),
                       QPointF(cx + math.cos(a) * 10 * u, cy + math.sin(a) * 10 * u))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawEllipse(QPointF(cx, cy), 7.5 * u, 7.5 * u)
        p.setBrush(QColor(_PAL["card"]))
        p.drawEllipse(QPointF(cx, cy), 3 * u, 3 * u)
    elif name in ("speaker", "speaker_off"):
        poly([(3, 9), (7, 9), (12, 4.5), (12, 19.5), (7, 15), (3, 15)])
        if name == "speaker":
            p.drawArc(R(9, 8, 6, 8), -60 * 16, 120 * 16)
            p.drawArc(R(9, 4.5, 11, 15), -60 * 16, 120 * 16)
        else:
            L(15.5, 9, 21, 15)
            L(21, 9, 15.5, 15)
    elif name == "sun":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawEllipse(QPointF(12 * u, 12 * u), 4.5 * u, 4.5 * u)
        p.setPen(pen)
        for i in range(8):
            a = math.radians(i * 45)
            L(12 + math.cos(a) * 7.5, 12 + math.sin(a) * 7.5, 12 + math.cos(a) * 10, 12 + math.sin(a) * 10)
    elif name == "brain":
        p.drawRoundedRect(R(2.5, 4, 9, 16), 4.5 * u, 4.5 * u)
        p.drawRoundedRect(R(12.5, 4, 9, 16), 4.5 * u, 4.5 * u)
        p.drawArc(R(4.5, 7, 5, 4), 0, -180 * 16)
        p.drawArc(R(14.5, 7, 5, 4), 0, -180 * 16)
        p.drawArc(R(5, 13, 5, 4), 0, 180 * 16)
        p.drawArc(R(14, 13, 5, 4), 0, 180 * 16)
    elif name == "play":
        poly([(7, 4), (20, 12), (7, 20)])
    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(R(6, 4.5, 4, 15), 1.2 * u, 1.2 * u)
        p.drawRoundedRect(R(14, 4.5, 4, 15), 1.2 * u, 1.2 * u)
    elif name in ("next", "prev"):
        pts = [(5, 5), (15, 12), (5, 19)] if name == "next" else [(19, 5), (9, 12), (19, 19)]
        poly(pts)
        L(18.5, 5, 18.5, 19) if name == "next" else L(5.5, 5, 5.5, 19)
    elif name in ("vol_down", "vol_up"):
        poly([(3, 9), (7, 9), (12, 4.5), (12, 19.5), (7, 15), (3, 15)])
        L(15.5, 12, 21, 12)
        if name == "vol_up":
            L(18.25, 9.25, 18.25, 14.75)
    elif name == "mic":
        p.drawRoundedRect(R(9, 2.5, 6, 11), 3 * u, 3 * u)
        p.drawArc(R(5, 6, 14, 11), 0, -180 * 16)
        L(12, 17, 12, 21)
        L(8.5, 21, 15.5, 21)
    elif name == "mic_off":
        p.drawRoundedRect(R(9, 2.5, 6, 11), 3 * u, 3 * u)
        p.drawArc(R(5, 6, 14, 11), 0, -180 * 16)
        L(12, 17, 12, 21)
        L(8.5, 21, 15.5, 21)
        L(3.5, 3.5, 20.5, 20.5)
    elif name == "pin":
        poly([(9, 3), (15, 3), (14, 10), (17, 13), (7, 13), (10, 10)], fill=False)
        L(12, 13, 12, 21)
    elif name == "min":
        L(6, 12, 18, 12)
    elif name == "max":
        p.drawRoundedRect(R(6, 6, 12, 12), 1.5 * u, 1.5 * u)
    elif name == "close":
        L(6.5, 6.5, 17.5, 17.5)
        L(17.5, 6.5, 6.5, 17.5)
    elif name == "bolt":
        poly([(13.5, 2), (4.5, 13.5), (11, 13.5), (10, 22), (19.5, 9.5), (13, 9.5)])
    elif name == "clip":
        p.drawRoundedRect(R(5, 4.5, 14, 17), 2.5 * u, 2.5 * u)
        p.fillRect(R(9, 2.5, 6, 4), c)
        L(8.5, 12, 15.5, 12)
        L(8.5, 16, 13.5, 16)
    elif name == "camera":
        p.drawRoundedRect(R(2.5, 7, 19, 13), 3 * u, 3 * u)
        p.drawEllipse(QPointF(12 * u, 13.5 * u), 3.8 * u, 3.8 * u)
        L(8.5, 7, 10, 4.5)
        L(10, 4.5, 14, 4.5)
        L(14, 4.5, 15.5, 7)
    elif name == "key":
        p.drawEllipse(QPointF(7.5 * u, 12 * u), 4.5 * u, 4.5 * u)
        L(12, 12, 21.5, 12)
        L(18.5, 12, 18.5, 15.5)
        L(21.5, 12, 21.5, 15)
    elif name == "refresh":
        p.drawArc(R(4, 4, 16, 16), 40 * 16, 290 * 16)
        poly([(17.5, 2.5), (19.8, 8.6), (13.6, 8)])
    elif name == "chevron":
        L(7, 9.5, 12, 14.5)
        L(12, 14.5, 17, 9.5)
    elif name == "moon":
        path = QPainterPath()
        path.addEllipse(R(4, 4, 16, 16))
        cut = QPainterPath()
        cut.addEllipse(R(9, 1, 16, 16))
        p.fillPath(path.subtracted(cut), c)
    elif name == "check":
        L(5, 12.5, 10, 17.5)
        L(10, 17.5, 19, 7)
    p.end()
    return px


def _icon_label(name, size=18, color="#FFFFFF"):
    lbl = QLabel()
    lbl.setPixmap(_glyph(name, size, color))
    lbl.setFixedSize(size + 4, size + 4)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet("background: transparent; border: none;")
    return lbl


def _dot_icon(color, size=12):
    px = QPixmap(size * 2, size * 2)
    px.setDevicePixelRatio(2)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QRadialGradient(QPointF(size / 2 - 1, size / 2 - 1), size / 2)
    g.setColorAt(0, QColor(color).lighter(140))
    g.setColorAt(1, QColor(color))
    p.setBrush(g)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QRectF(1, 1, size - 2, size - 2))
    p.end()
    return QIcon(px)


def _html_escape(text) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _flexie_icon_pixmap(size: int) -> QPixmap:
    """The Flexie logo (ring + spark on a dark tile), from interface/static/icon-512.png. Empty if missing."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "icon-512.png")
    pm = QPixmap(path)
    if pm.isNull():
        return pm
    dpr = 2.0
    out = pm.scaled(int(size * dpr), int(size * dpr), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    out.setDevicePixelRatio(dpr)
    return out


class _LogoMark(QWidget):
    """The Flexie logo: a gradient ring around a glowing spark, on a dark tile (reads on light and dark popups)."""

    def __init__(self, size=40, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._pm = _flexie_icon_pixmap(size)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._pm.isNull():
            p.drawPixmap(self.rect(), self._pm)
            return
        g = QLinearGradient(0, 0, self.width(), self.height())          # fallback: the ring alone
        g.setColorAt(0, QColor(_PAL["blue"]))
        g.setColorAt(1, QColor(_PAL["violet"]))
        p.setPen(QPen(QBrush(g), max(2.0, self.width() / 9), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        m = self.width() / 5
        p.drawArc(QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m), 100 * 16, 300 * 16)


class _StatusOrb(QWidget):
    """Ring with a little voice waveform. The bars move only while Flexie is busy."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(76, 76)
        self._color = QColor(_PAL["cyan"])
        self._active = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_state(self, color, active):
        self._color = QColor(color)
        self._active = bool(active)
        if self._active and self.isVisible():
            self._timer.start(60)
        else:
            self._timer.stop()
        self.update()

    def showEvent(self, e):
        if self._active:
            self._timer.start(60)
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    _level = 0.0

    def set_level(self, level: float):
        """Mic level 0-100 while the user talks: the waveform follows the voice."""
        self._level = max(self._level, min(1.0, float(level) / 100.0))
        if not self._timer.isActive() and self.isVisible():
            self._timer.start(60)

    def _tick(self):
        self._phase += 0.35
        self._level *= 0.82                       # decays between level messages
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        halo = QRadialGradient(c, 38)
        col = QColor(self._color)
        col.setAlpha(60)
        halo.setColorAt(0.55, col)
        halo.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(c, 38, 38)
        p.setBrush(QColor("#0B1630"))
        p.drawEllipse(c, 28, 28)
        ring = QConicalGradient(c, 90)
        ring.setColorAt(0.0, QColor(_PAL["cyan"]))
        ring.setColorAt(0.5, QColor(_PAL["blue"]))
        ring.setColorAt(0.8, QColor(_PAL["violet"]))
        ring.setColorAt(1.0, QColor(_PAL["cyan"]))
        p.setPen(QPen(QBrush(ring), 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, 27, 27)
        outer = QColor(self._color)
        outer.setAlpha(70)
        p.setPen(QPen(outer, 1.2))
        p.drawEllipse(c, 34, 34)
        base = (0.45, 0.75, 1.0, 0.75, 0.45)
        p.setPen(Qt.PenStyle.NoPen)
        bar_col = QColor(self._color) if self._active else QColor(_PAL["cyan"])
        for i, b in enumerate(base):
            amp = b * (0.65 + 0.35 * math.sin(self._phase + i * 1.1)) if self._active else b * 0.8
            if self._level > 0.03:
                amp = b * (0.35 + 0.65 * self._level * (0.75 + 0.25 * math.sin(self._phase * 1.7 + i * 1.3)))
            h = 22 * amp
            x = c.x() + (i - 2) * 6 - 1.75
            p.setBrush(bar_col)
            p.drawRoundedRect(QRectF(x, c.y() - h / 2, 3.5, h), 1.75, 1.75)


class _ClickFrame(QFrame):
    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _Combo(QComboBox):
    """Combo box that draws its own chevron (QSS cannot without an image file)."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.drawPixmap(self.width() - 28, (self.height() - 16) // 2, _glyph("chevron", 16, "#C9D6F2"))


class ControlPopup(QWidget):
    layout_changed = pyqtSignal()
    media_cmd = pyqtSignal(str)      # mini player button -> command
    forget_ctx = pyqtSignal(str)     # context chip ✕ -> forget that item

    STYLE = """
        QFrame#MainContainer {
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0C1530, stop:0.6 #080F22, stop:1 #0B1030);
            border: 1px solid %(accent_border)s;
            border-radius: 22px;
        }
        QLabel { color: #EAF1FF; font-family: 'Inter', 'Segoe UI', sans-serif; font-size: 13px; background: transparent; border: none; }
        QLabel#Title { font-size: 24px; font-weight: 800; color: #FFFFFF; }
        QLabel#Sub { font-size: 12px; color: #9FB0D0; }
        QLabel#Muted { font-size: 12px; color: #8A9BBE; }
        QLabel#StateTitle { font-size: 24px; font-weight: 800; color: #FFFFFF; }
        QLabel#Hint { font-size: 12px; color: #A9B8D6; }
        QLabel#CardTitle { font-size: 14px; font-weight: 700; color: #FFFFFF; }
        QLabel#Value { font-size: 13px; font-weight: 700; color: #FFFFFF; }
        QLabel#RowName { font-size: 12px; color: #C9D6F2; }
        QLabel#Stamp { font-size: 10px; color: rgba(255,255,255,70); letter-spacing: 1px; }
        QFrame#Card {
            background: rgba(17, 31, 57, 170);
            border: 1px solid #1D3153;
            border-radius: 16px;
        }
        QFrame#Card QLabel { border: none; }
        QFrame#InputCard {
            background: rgba(14, 25, 48, 220);
            border: 2px solid rgba(37, 139, 255, 130);
            border-radius: 18px;
        }
        QFrame#InputCard[focus="true"] { border: 2px solid #3FA2FF; background: rgba(20, 36, 70, 230); }
        QFrame#Pill { background: rgba(16, 217, 160, 22); border: 1px solid rgba(16, 217, 160, 70); border-radius: 13px; }
        QFrame#ProvPill { background: rgba(10, 18, 36, 200); border: 1px solid #2A4270; border-radius: 14px; }
        QFrame#ProvPill:hover { border: 1px solid #3FA2FF; }
        QFrame#VLine { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(37,139,255,0), stop:0.5 #258BFF, stop:1 rgba(128,80,255,0)); border: none; }
        QFrame#HLine { background: #1D3153; border: none; }
        QLineEdit#Spot { background: transparent; border: none; color: #FFFFFF; font-size: 14px; padding: 6px 4px; selection-background-color: #258BFF; }
        QPushButton { color: #EAF1FF; font-family: 'Inter', 'Segoe UI', sans-serif; font-size: 12px; font-weight: 600;
                      background: rgba(255,255,255,6); border: 1px solid #1D3153; border-radius: 12px; padding: 9px 12px; }
        QPushButton:hover { background: rgba(37,139,255,30); border: 1px solid #3FA2FF; }
        QPushButton:pressed { background: rgba(37,139,255,55); }
        QPushButton#Win { background: transparent; border: none; border-radius: 8px; padding: 0; }
        QPushButton#Win:hover { background: rgba(255,255,255,18); }
        QPushButton#Win:checked { background: rgba(37,139,255,40); }
        QPushButton#WinClose:hover { background: rgba(255,85,117,60); }
        QPushButton#Send { border: none; border-radius: 22px; padding: 0; color: white;
                           background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2FA0FF, stop:1 #1468E8); }
        QPushButton#Send:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4DB0FF, stop:1 #2A7BFF); }
        QPushButton#Dash { border: none; border-radius: 23px; font-size: 15px; font-weight: 800; letter-spacing: 1px; padding: 12px; color: white;
                           background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #10C8F0, stop:0.5 #2A6BFF, stop:1 #8A3CFF); }
        QPushButton#Dash:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3AD6F5, stop:0.5 #4A82FF, stop:1 #9C58FF); }
        QPushButton#Mute { border-radius: 23px; font-size: 15px; font-weight: 800; letter-spacing: 1px; padding: 12px;
                           background: rgba(10, 18, 36, 200); border: 1.5px solid #4A6FB0; }
        QPushButton#Mute:hover { border: 1.5px solid #8FB4FF; background: rgba(37,139,255,25); }
        QPushButton#Mute:checked { border: 1.5px solid #FF5575; color: #FFB3C1; }
        QPushButton#Chip { border-radius: 12px; padding: 7px 6px; font-size: 12px; }
        QPushButton#WakeButton { border: none; border-radius: 12px; padding: 7px 6px; font-size: 12px;
                                 background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 %(accent)s, stop:1 %(secondary)s); color: white; }
        QPushButton#Icon { padding: 0; border-radius: 9px; }
        QPushButton#Apply { padding: 0; border-radius: 9px; background: rgba(16,217,160,30); border: 1px solid rgba(16,217,160,90); }
        QComboBox { background: rgba(8, 14, 30, 220); color: #FFFFFF; border: 1px solid #1D3153; border-radius: 12px;
                    padding: 6px 34px 6px 12px; font-size: 13px; }
        QComboBox:hover { border: 1px solid #3FA2FF; }
        QComboBox:disabled { color: #6E7FA3; }
        QComboBox::drop-down { border: none; width: 30px; }
        QComboBox::down-arrow { image: none; width: 0; height: 0; }
        QComboBox QAbstractItemView { background: #0E1930; color: #EAF1FF; border: 1px solid #1D3153;
                                      selection-background-color: #258BFF; outline: 0; padding: 4px; }
        QComboBox QLineEdit { background: transparent; border: none; color: #FFFFFF; padding: 0; }
        QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
        QScrollBar::handle:vertical { background: #2A4270; border-radius: 4px; min-height: 24px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.WindowStaysOnTopHint |
                            Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(460)
        self.setMaximumWidth(720)          # room for long answers
        self._minimal = False
        self._muted_from = 0
        self._accent = "#00BFFF"
        self._secondary = "#0080FF"

        self.container = QFrame(self)
        self.container.setObjectName("MainContainer")
        self.container.setMinimumWidth(424)
        self._apply_style()

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(18, 14, 18, 22)     # room for the soft shadow
        self.main_layout.addWidget(self.container)

        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)

        # ── Header: logo, name, live status, window buttons ──
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(_LogoMark(40))
        names = QVBoxLayout()
        names.setSpacing(0)
        title = QLabel("Flexie")
        title.setObjectName("Title")
        self.subtitle = QLabel("Your AI Automation Assistant")
        self.subtitle.setObjectName("Sub")
        names.addWidget(title)
        names.addWidget(self.subtitle)
        header.addLayout(names)
        header.addStretch(1)

        self.status_pill = QFrame()
        self.status_pill.setObjectName("Pill")
        pill = QHBoxLayout(self.status_pill)
        pill.setContentsMargins(10, 4, 12, 4)
        pill.setSpacing(6)
        self.status_indicator = QFrame()
        self.status_indicator.setFixedSize(8, 8)
        self.status_indicator.setStyleSheet(f"background-color: {_PAL['green']}; border-radius: 4px;")
        self.pill_text = QLabel("Ready")
        self.pill_text.setStyleSheet(f"color: {_PAL['green']}; font-size: 12px; font-weight: 600;")
        pill.addWidget(self.status_indicator)
        pill.addWidget(self.pill_text)
        header.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        def win_btn(icon, tip, checkable=False, close=False):
            b = QPushButton()
            b.setObjectName("WinClose" if close else "Win")
            if close:
                b.setStyleSheet("QPushButton { background: transparent; border: none; border-radius: 8px; padding: 0; }"
                                "QPushButton:hover { background: rgba(255,85,117,60); }")
            b.setIcon(QIcon(_glyph(icon, 16, "#C9D6F2")))
            b.setFixedSize(28, 28)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            return b

        self.btn_theme = win_btn("sun", "Light theme")
        header.addWidget(self.btn_theme, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_pin = win_btn("pin", "Keep on top", checkable=True)
        self.btn_pin.setChecked(True)
        self.btn_min = win_btn("min", "Compact view")
        self.btn_close = win_btn("close", "Hide panel", close=True)
        for b in (self.btn_pin, self.btn_min, self.btn_close):
            header.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_close.clicked.connect(self.hide_animated)

        self.header_container = QWidget()
        self.header_container.setLayout(header)
        layout.addWidget(self.header_container)

        # ── Status card: orb, state, active AI provider ──
        self.status_card = self._card()
        sc = QHBoxLayout(self.status_card)
        sc.setContentsMargins(12, 10, 14, 10)
        sc.setSpacing(14)
        self.status_orb = _StatusOrb()
        sc.addWidget(self.status_orb)
        vline = QFrame()
        vline.setObjectName("VLine")
        vline.setFixedWidth(2)
        vline.setFixedHeight(56)
        sc.addWidget(vline)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        cap = QLabel("Status")
        cap.setObjectName("Muted")
        self.state_title = QLabel("Ready")
        self.state_title.setObjectName("StateTitle")
        self.status_label = QLabel(_STATE_TEXT["IDLE"][1])
        self.status_label.setObjectName("Hint")
        self.status_label.setWordWrap(True)
        texts.addStretch(1)
        texts.addWidget(cap)
        texts.addWidget(self.state_title)
        texts.addWidget(self.status_label)
        texts.addStretch(1)
        sc.addLayout(texts, 1)

        self.provider_badge = _ClickFrame()
        self.provider_badge.setObjectName("ProvPill")
        self.provider_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.provider_badge.setToolTip("Switch AI provider or model")
        pb = QHBoxLayout(self.provider_badge)
        pb.setContentsMargins(12, 8, 10, 8)
        pb.setSpacing(8)
        self.provider_dot = QLabel("●")
        self.provider_dot.setStyleSheet(f"color: {_PAL['green']}; font-size: 14px;")
        pcol = QVBoxLayout()
        pcol.setSpacing(0)
        self.provider_label = QLabel("AUTO")
        self.provider_label.setStyleSheet("color: #FFFFFF; font-size: 14px; font-weight: 800;")
        self.provider_model_label = QLabel("—")
        self.provider_model_label.setStyleSheet("color: #A9B8D6; font-size: 11px;")
        self.provider_model_label.setMaximumWidth(150)
        pcol.addWidget(self.provider_label)
        pcol.addWidget(self.provider_model_label)
        self.provider_chevron = _icon_label("chevron", 14, "#C9D6F2")
        pb.addWidget(self.provider_dot, 0, Qt.AlignmentFlag.AlignTop)
        pb.addLayout(pcol)
        pb.addWidget(self.provider_chevron)
        sc.addWidget(self.provider_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.status_card)

        # ── AI provider drawer (opens from the provider pill) ──
        self.quick_ai_container = self._card()
        qa = QVBoxLayout(self.quick_ai_container)
        qa.setContentsMargins(14, 12, 14, 12)
        qa.setSpacing(10)
        qhead = QHBoxLayout()
        qhead.setSpacing(8)
        qhead.addWidget(_icon_label("brain", 16, _PAL["violet"]))
        qt = QLabel("AI provider")
        qt.setObjectName("CardTitle")
        qhead.addWidget(qt)
        qhead.addStretch(1)
        self.btn_provider_refresh = QPushButton()
        self.btn_provider_refresh.setObjectName("Icon")
        self.btn_provider_refresh.setIcon(QIcon(_glyph("refresh", 14, "#C9D6F2")))
        self.btn_provider_refresh.setFixedSize(30, 30)
        self.btn_provider_refresh.setToolTip("Refresh provider status")
        qhead.addWidget(self.btn_provider_refresh)
        qa.addLayout(qhead)

        self.provider_dots_row = QGridLayout()
        self.provider_dots_row.setHorizontalSpacing(6)
        self.provider_dots_row.setVerticalSpacing(6)
        self.provider_dots_row.setContentsMargins(0, 0, 0, 0)
        self.provider_dots_widgets = {}
        self.dots_container = QWidget()
        self.dots_container.setLayout(self.provider_dots_row)
        self.dots_container.setStyleSheet("background: transparent;")
        try:
            from utils.config import SUPPORTED_PROVIDERS as _SP  # noqa: F401 - availability check
            _names = {"openai": "OpenAI", "deepseek": "DeepSeek"}
            for _i, _pid in enumerate(["groq", "openai", "deepseek", "gemini", "anthropic", "mistral", "ollama"]):
                _lbl = QLabel(_names.get(_pid, _pid.capitalize()))
                _lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.provider_dots_widgets[_pid] = _lbl
                self.provider_dots_row.addWidget(_lbl, _i // 4, _i % 4)
        except Exception as _e:
            logging.debug("[ui:provider dots] %s: %s", type(_e).__name__, _e)
        qa.addWidget(self.dots_container)

        quick_ai_row = QHBoxLayout()
        quick_ai_row.setSpacing(8)
        self.quick_provider_combo = _Combo()
        self.quick_provider_combo.addItems(["auto", "groq", "openai", "deepseek", "gemini", "anthropic", "mistral", "ollama"])
        self.quick_provider_combo.setToolTip("Provider")
        quick_ai_row.addWidget(self.quick_provider_combo, 1)
        self.quick_model_combo = _Combo()
        self.quick_model_combo.setEditable(True)
        self.quick_model_combo.setPlaceholderText("model")
        self.quick_model_combo.setToolTip("Model")
        quick_ai_row.addWidget(self.quick_model_combo, 2)
        self.btn_quick_apply = QPushButton()
        self.btn_quick_apply.setObjectName("Apply")
        self.btn_quick_apply.setIcon(QIcon(_glyph("check", 16, _PAL["green"])))
        self.btn_quick_apply.setFixedSize(38, 38)
        self.btn_quick_apply.setToolTip("Use this provider and model")
        quick_ai_row.addWidget(self.btn_quick_apply)
        qa.addLayout(quick_ai_row)

        self.btn_keys = QPushButton("  Manage API keys")
        self.btn_keys.setIcon(QIcon(_glyph("key", 16, _PAL["orange"])))
        qa.addWidget(self.btn_keys)
        self.quick_ai_container.hide()
        layout.addWidget(self.quick_ai_container)
        self.provider_badge.clicked.connect(self.toggle_provider_drawer)

        # ── System usage ──
        self.metrics_frame = self._card()
        ml = QVBoxLayout(self.metrics_frame)
        ml.setContentsMargins(14, 10, 14, 12)
        ml.setSpacing(8)
        mhead = QHBoxLayout()
        mhead.setSpacing(10)
        mhead.addWidget(_icon_label("cpu", 18, _PAL["cyan"]))
        mt = QLabel("System Usage")
        mt.setObjectName("CardTitle")
        mhead.addWidget(mt)
        mhead.addStretch(1)
        live = QFrame()
        live.setObjectName("Pill")
        lv = QHBoxLayout(live)
        lv.setContentsMargins(8, 2, 10, 2)
        lv.setSpacing(5)
        ld = QFrame()
        ld.setFixedSize(7, 7)
        ld.setStyleSheet(f"background: {_PAL['green']}; border-radius: 3px;")
        lt = QLabel("Live")
        lt.setStyleSheet(f"color: {_PAL['green']}; font-size: 11px; font-weight: 600;")
        lv.addWidget(ld)
        lv.addWidget(lt)
        mhead.addWidget(live)
        ml.addLayout(mhead)
        ml.addWidget(self._hline())

        self._bar_colors = {}

        def stat_row(key, icon, name, c1, c2):
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(_icon_label(icon, 18, c1))
            lbl = QLabel(name)
            lbl.setObjectName("RowName")
            lbl.setFixedWidth(62)
            row.addWidget(lbl)
            bar = CustomProgressBar(c1, c2)
            row.addWidget(bar, 1)
            val = QLabel("—")
            val.setObjectName("Value")
            val.setFixedWidth(54)
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(val)
            ml.addLayout(row)
            self._bar_colors[key] = (c1, c2)
            return val, bar

        self.cpu_value, self.cpu_progress = stat_row("cpu", "cpu", "CPU", "#2F8CFF", "#18D6E8")
        self.ram_value, self.ram_progress = stat_row("ram", "ram", "RAM", "#6A4CFF", "#B04CFF")
        self.batt_value, self.batt_progress = stat_row("batt", "battery", "Battery", "#10D9A0", "#3BF07A")
        layout.addWidget(self.metrics_frame)

        # ── Command input ──
        self.input_card = QFrame()
        self.input_card.setObjectName("InputCard")
        ic = QHBoxLayout(self.input_card)
        ic.setContentsMargins(14, 6, 6, 6)
        ic.setSpacing(12)
        ic.addWidget(_icon_label("chat", 22, "#3FA2FF"))
        sep = QFrame()
        sep.setObjectName("HLine")
        sep.setFixedSize(1, 30)
        ic.addWidget(sep)
        self.spotlight = QLineEdit()
        self.spotlight.setObjectName("Spot")
        self.spotlight.setPlaceholderText("Type a command or ask a question…")
        self.spotlight.installEventFilter(self)
        ic.addWidget(self.spotlight, 1)
        self.btn_ptt = QPushButton()
        self.btn_ptt.setIcon(QIcon(_glyph("mic", 18, "#C9D6F2")))
        self.btn_ptt.setObjectName("Chip")
        self.btn_ptt.setFixedSize(40, 40)
        self.btn_ptt.setToolTip("Hold to talk: speak without the wake word, release when done (Ctrl+Alt+Space)")
        self.btn_ptt.setCursor(Qt.CursorShape.PointingHandCursor)
        ic.addWidget(self.btn_ptt)
        self.btn_send = QPushButton()
        self.btn_send.setObjectName("Send")
        self.btn_send.setIcon(QIcon(_glyph("send", 20, "#FFFFFF")))
        self.btn_send.setFixedSize(44, 44)
        self.btn_send.setToolTip("Send (Enter)  •  start with ? for deep web research")
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        ic.addWidget(self.btn_send)
        from interface.ui_extras import ContextChips, MediaBar
        self.media_bar = MediaBar(lambda c: self.media_cmd.emit(c), glyph=_glyph)
        layout.addWidget(self.media_bar)
        self.context_chips = ContextChips(lambda label: self.forget_ctx.emit(label))
        layout.addWidget(self.context_chips)
        layout.addWidget(self.input_card)
        self.heard_label = QLabel("")
        self.heard_label.setObjectName("Muted")
        self.heard_label.setWordWrap(True)
        self.heard_label.setStyleSheet("font-style: italic; color: #8FB4FF; padding: 0 8px;")
        self.heard_label.hide()
        layout.addWidget(self.heard_label)

        # ── Answer area ──
        self.result_area = QTextBrowser()
        self.result_area.setOpenExternalLinks(False)      # assistant text can carry links from web pages or mail
        self.result_area.setOpenLinks(False)
        self.result_area.anchorClicked.connect(_open_safe_link)
        self.result_area.setReadOnly(True)
        self.result_area.hide()
        self.result_area.setStyleSheet("""
            QTextBrowser {
                background: rgba(17, 31, 57, 170);
                border: 1px solid #1D3153;
                border-left: 3px solid #258BFF;
                padding: 12px 14px;
                color: #EAF1FF;
                font-size: 13px;
                font-family: 'Inter', 'Segoe UI';
                border-radius: 14px;
            }
        """)
        self.result_area.setMaximumHeight(400)
        self.result_area.setFixedHeight(0)
        layout.addWidget(self.result_area)

        # live steps of a multi-step task ("opened Chrome ✓, searching… ⟳")
        self.steps_box = self._card()
        self._steps_layout = QVBoxLayout(self.steps_box)
        self._steps_layout.setContentsMargins(12, 8, 12, 8)
        self._steps_layout.setSpacing(4)
        self._step_rows: dict[int, QLabel] = {}
        self.steps_box.hide()
        layout.addWidget(self.steps_box)
        # result cards with buttons (3D model, build, reminder, approval...)
        self.cards_box = QWidget()
        self._cards_layout = QVBoxLayout(self.cards_box)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(8)
        self.cards_box.hide()
        layout.addWidget(self.cards_box)
        # undo + one-tap follow-ups
        self.actions_box = QWidget()
        actions_v = QVBoxLayout(self.actions_box)
        actions_v.setContentsMargins(0, 0, 0, 0)
        actions_v.setSpacing(6)
        self.btn_undo = QPushButton("  Undo")
        self.btn_undo.setObjectName("Chip")
        self.btn_undo.setIcon(QIcon(_glyph("refresh", 14, _PAL["orange"])))
        self.btn_undo.hide()
        undo_row = QHBoxLayout()
        undo_row.addWidget(self.btn_undo)
        undo_row.addStretch(1)
        actions_v.addLayout(undo_row)
        self._actions_layout = QHBoxLayout()
        self._actions_layout.setSpacing(6)
        self._chip_buttons: list[QPushButton] = []
        self._actions_layout.addStretch(1)
        actions_v.addLayout(self._actions_layout)
        self.actions_box.hide()
        layout.addWidget(self.actions_box)
        # today's conversation, collapsible
        self.history_toggle = QPushButton("History")
        self.history_toggle.setObjectName("Chip")
        self.history_toggle.setCheckable(True)
        self.history_toggle.setToolTip("Today's commands and Flexie's replies")
        self.history_toggle.hide()
        layout.addWidget(self.history_toggle)
        self.history_area = QScrollArea()
        self.history_area.setWidgetResizable(True)
        self.history_area.setFrameShape(QFrame.Shape.NoFrame)
        self.history_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.history_area.setFixedHeight(80)
        self._history_inner = QWidget()
        self._history_inner.setObjectName("HistoryInner")
        self._history_inner.setStyleSheet("QWidget#HistoryInner { background: transparent; }")
        self._history_layout = QVBoxLayout(self._history_inner)
        self._history_layout.setContentsMargins(0, 0, 4, 0)
        self._history_layout.setSpacing(6)
        self._history_layout.addStretch(1)
        self.history_area.setWidget(self._history_inner)
        self.history_area.hide()
        layout.addWidget(self.history_area)
        self.history_toggle.toggled.connect(self._toggle_history)

        # ── Hardware settings ──
        self.hardware_card = self._card()
        hl = QVBoxLayout(self.hardware_card)
        hl.setContentsMargins(14, 10, 14, 12)
        hl.setSpacing(8)
        hhead = QHBoxLayout()
        hhead.setSpacing(10)
        hhead.addWidget(_icon_label("gear", 18, "#C9D6F2"))
        ht = QLabel("Hardware Settings")
        ht.setObjectName("CardTitle")
        hhead.addWidget(ht)
        hhead.addStretch(1)
        hl.addLayout(hhead)
        hl.addWidget(self._hline())

        def slider_row(icon, icon_color, name, init_val, c1, c2):
            w = QWidget()
            row = QHBoxLayout(w)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(12)
            row.addWidget(_icon_label(icon, 18, icon_color))
            lbl = QLabel(name)
            lbl.setObjectName("RowName")
            lbl.setFixedWidth(84)
            row.addWidget(lbl)
            slider = ModernSlider(Qt.Orientation.Horizontal, c1=c1, c2=c2)
            slider.setRange(0, 100)
            slider.setValue(init_val)
            row.addWidget(slider, 1)
            val = QLabel(f"{init_val}%")
            val.setObjectName("Value")
            val.setFixedWidth(44)
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(lambda v, lab=val: lab.setText(f"{v}%"))
            row.addWidget(val)
            hl.addWidget(w)
            return w, slider

        self.vol_container, self.vol_slider = slider_row("speaker", "#C9D6F2", "Volume", 50, "#2F8CFF", "#18C8F0")
        self.bri_container, self.bri_slider = slider_row("sun", _PAL["orange"], "Brightness", 70, "#6A4CFF", "#A24CFF")
        self.hardware_header = self.hardware_card            # kept for older callers
        layout.addWidget(self.hardware_card)

        # ── AI mode ──
        self.mode_container = self._card()
        mc = QHBoxLayout(self.mode_container)
        mc.setContentsMargins(14, 8, 8, 8)
        mc.setSpacing(12)
        mc.addWidget(_icon_label("brain", 22, "#9B6BFF"))
        ml2 = QLabel("AI Core")
        ml2.setObjectName("CardTitle")
        ml2.setFixedWidth(84)
        mc.addWidget(ml2)
        self.mode_combo = _Combo()
        for m in ["Professional", "Developer", "Hacker", "Minimal", "Focus"]:
            self.mode_combo.addItem(_dot_icon(FlexieConfig.MODES[m.lower()]["accent"]), m)
        self.mode_combo.setToolTip("Flexie's personality and colour theme")
        mc.addWidget(self.mode_combo, 1)
        self.ai_core_header = self.mode_container            # kept for older callers
        layout.addWidget(self.mode_container)

        # ── Quick actions ──
        quick_grid = QGridLayout()
        quick_grid.setContentsMargins(0, 0, 0, 0)
        quick_grid.setHorizontalSpacing(8)
        quick_grid.setVerticalSpacing(8)
        self.wake_btn = QPushButton("  Wake")
        self.wake_btn.setObjectName("WakeButton")
        self.wake_btn.setIcon(QIcon(_glyph("bolt", 15, "#FFFFFF")))
        self.wake_btn.setToolTip("Wake Flexie and start listening")
        self.btn_clip = QPushButton("  Clipboard")
        self.btn_clip.setIcon(QIcon(_glyph("clip", 15, "#C9D6F2")))
        self.btn_clip.setToolTip("Send what you copied to Flexie")
        self.btn_snap = QPushButton("  Screen")
        self.btn_snap.setIcon(QIcon(_glyph("camera", 15, "#C9D6F2")))
        self.btn_snap.setToolTip("Let Flexie look at your screen")
        self.btn_snip = QPushButton("  Snip")
        self.btn_snip.setIcon(QIcon(_glyph("camera", 15, "#C9D6F2")))
        self.btn_snip.setToolTip("Snip and ask: drag a box on the screen, then ask about it (Ctrl+Alt+S)")
        for i, b in enumerate((self.wake_btn, self.btn_clip, self.btn_snap, self.btn_snip)):
            if b is not self.wake_btn:
                b.setObjectName("Chip")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            quick_grid.addWidget(b, 0, i)
        self.grid_container = QWidget()
        self.grid_container.setLayout(quick_grid)
        layout.addWidget(self.grid_container)

        # ── Main actions ──
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.setSpacing(14)
        self.btn_dash = QPushButton("  DASH")
        self.btn_dash.setObjectName("Dash")
        self.btn_dash.setIcon(QIcon(_glyph("play", 18, "#FFFFFF")))
        self.btn_dash.setToolTip("Open the Flexie dashboard")
        self.btn_mute = QPushButton("  MUTE")
        self.btn_mute.setObjectName("Mute")
        self.btn_mute.setCheckable(True)
        self.btn_mute.setIcon(QIcon(_glyph("mic_off", 18, "#C9A5FF")))
        self.btn_mute.setToolTip("Mute Flexie's voice: replies appear here as text instead.\n"
                                 "Right-click for a timed mute (5 min, 15 min, 1 hour). Say 'voice on' to undo.")
        for b in (self.btn_dash, self.btn_mute):
            b.setMinimumHeight(46)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.btn_dash, 1)
        bottom.addWidget(self.btn_mute, 1)
        self.bottom_container = QWidget()
        self.bottom_container.setLayout(bottom)
        layout.addWidget(self.bottom_container)

        self.ver_stamp = QLabel("Flexie 2.0  •  Ctrl+F for quick commands")
        self.ver_stamp.setObjectName("Stamp")
        self.ver_stamp.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.ver_stamp)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 170))
        self.container.setGraphicsEffect(shadow)

        self.anim_group = QParallelAnimationGroup(self)
        self.pos_anim = QPropertyAnimation(self, b"pos")
        self.op_anim = QPropertyAnimation(self, b"windowOpacity")
        self.anim_group.addAnimation(self.pos_anim)
        self.anim_group.addAnimation(self.op_anim)
        self.pos_anim.setDuration(380)
        self.op_anim.setDuration(320)
        self.pos_anim.setEasingCurve(QEasingCurve.Type.OutQuart)

        # Everything below the header scrolls, so a long answer + cards + history never pushes the panel off-screen
        self.body = QWidget()
        self.body.setObjectName("PopupBody")
        self.body.setStyleSheet("QWidget#PopupBody { background: transparent; }")   # scoped: never repaint children
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 4, 0)
        body_layout.setSpacing(layout.spacing())
        while layout.count() > 1:                              # index 0 is the header
            item = layout.takeAt(1)
            if item.widget() is not None:
                body_layout.addWidget(item.widget())
            elif item.layout() is not None:
                body_layout.addLayout(item.layout())
        self.body_scroll = QScrollArea()
        self.body_scroll.setWidget(self.body)
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.body_scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(self.body_scroll)

        self._init_provider_quick_switch()
        self.refresh_provider_badge()
        self.set_state("IDLE")
        self.fit_to_content()

    # ── helpers ──
    @staticmethod
    def _card():
        f = QFrame()
        f.setObjectName("Card")
        return f

    @staticmethod
    def _hline():
        f = QFrame()
        f.setObjectName("HLine")
        f.setFixedHeight(1)
        return f

    def _apply_style(self):
        border = QColor(self._accent)
        border.setAlpha(110)
        self.container.setStyleSheet(_themed(self.STYLE % {
            "accent": self._accent, "secondary": self._secondary,
            "accent_border": f"rgba({border.red()}, {border.green()}, {border.blue()}, 110)",
        }))

    def set_theme(self, light: bool):
        """Light or dark popup. Widget-level styles are remapped too (their dark originals are kept to go back)."""
        global _POPUP_LIGHT
        _POPUP_LIGHT = bool(light)
        self._apply_style()
        for w in self.container.findChildren(QWidget):
            orig = w.property("_dark_css")
            if orig is None:
                orig = w.styleSheet()
                if not orig:
                    continue
                w.setProperty("_dark_css", orig)
            w.setStyleSheet(_themed(orig))
        self.result_area.setStyleSheet(_themed(self.result_area.property("_dark_css") or self.result_area.styleSheet()))
        icon_col = "#334155" if light else "#C9D6F2"
        if hasattr(self, "media_bar"):
            self.media_bar.recolor(icon_col)
        if hasattr(self, "btn_ptt"):
            self.btn_ptt.setIcon(QIcon(_glyph("mic", 18, icon_col)))
        if hasattr(self, "btn_theme"):
            self.btn_theme.setIcon(QIcon(_glyph("moon" if light else "sun", 16, icon_col)))
            self.btn_theme.setToolTip("Dark theme" if light else "Light theme")
        self.btn_pin.setIcon(QIcon(_glyph("pin", 16, icon_col)))
        self.btn_close.setIcon(QIcon(_glyph("close", 16, icon_col)))
        self.btn_min.setIcon(QIcon(_glyph("max" if self._minimal else "min", 16, icon_col)))
        for bar in (self.cpu_progress, self.ram_progress, self.batt_progress):
            c1, c2 = bar._colors
            bar._colors = None
            bar.set_colors(c1, c2)                 # re-theme the track
        self.set_state(getattr(self, "_state_key", "IDLE"))

    def apply_accent(self, accent, secondary):
        """Mode colour: the panel edge and the Wake button follow the chosen mode."""
        self._accent, self._secondary = accent, secondary
        self._apply_style()

    def eventFilter(self, obj, event):
        if obj is self.spotlight and event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.input_card.setProperty("focus", event.type() == event.Type.FocusIn)
            self.input_card.style().unpolish(self.input_card)
            self.input_card.style().polish(self.input_card)
        return super().eventFilter(obj, event)

    def fit_to_content(self):
        if hasattr(self, "body_scroll"):
            self.body.setMinimumHeight(0)
            self.body.adjustSize()
            want = self.body.sizeHint().height()
            self.body.setMinimumHeight(want)          # scroll, never squash cards/steps to their minimum
            sb = self.body_scroll.verticalScrollBar().sizeHint().width()
            self.body_scroll.setMinimumWidth(self.body.minimumSizeHint().width() + sb + 6)   # content never clipped
            screen = self.screen() or QApplication.primaryScreen()
            room = (screen.availableGeometry().height() - 150) if screen is not None else 760
            self.body_scroll.setFixedHeight(max(120, min(want, room)))   # scrolls only when taller than the screen
        self.container.adjustSize()
        m = self.main_layout.contentsMargins()
        self.setFixedHeight(self.container.sizeHint().height() + m.top() + m.bottom())
        screen = self.screen() if self.isVisible() else None
        if screen is not None:                       # grew past the bottom of the screen: slide up
            area = screen.availableGeometry()
            if self.y() + self.height() > area.bottom():
                self.move(self.x(), max(area.top(), area.bottom() - self.height()))

    def toggle_provider_drawer(self):
        show = self.quick_ai_container.isHidden()
        self.quick_ai_container.setVisible(show)
        self.metrics_frame.setVisible(not show and not self._minimal)   # drawer sits in its place
        self.provider_chevron.setPixmap(_glyph("close" if show else "chevron", 14, "#C9D6F2"))
        if show:
            self.refresh_provider_badge()
        self.fit_to_content()
        self.layout_changed.emit()

    def set_state(self, state):
        """Show Flexie's state in friendly words (header pill, status card, orb)."""
        key = (state or "").strip().upper()
        self._state_key = key or "IDLE"
        title, hint, ck = _STATE_TEXT.get(key, (key.title() or "Ready", "", "blue"))
        color = _PAL.get(ck, _PAL["blue"])
        self.state_title.setText(title)
        self.status_label.setText(hint)
        self.pill_text.setText(title)
        self.pill_text.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 600;")
        self.status_indicator.setStyleSheet(f"background-color: {color}; border-radius: 4px;")
        q = QColor(color)
        self.status_pill.setStyleSheet(
            f"QFrame#Pill {{ background: rgba({q.red()},{q.green()},{q.blue()},26);"
            f" border: 1px solid rgba({q.red()},{q.green()},{q.blue()},80); border-radius: 13px; }}")
        self.status_orb.set_state(color, key in _ACTIVE_STATES)

    # ------------------------------------------------------------------ answer extras
    def clear_turn(self):
        """A new command: last answer's steps, cards, undo and chips go away (history keeps them)."""
        for row in self._step_rows.values():
            row.deleteLater()
        self._step_rows.clear()
        self.steps_box.hide()
        while self._cards_layout.count():
            w = self._cards_layout.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.cards_box.hide()
        self.set_suggestions([], None)
        self.btn_undo.hide()
        self._sync_actions()
        self.set_heard("")

    def add_step(self, n: int, label: str, status: str):
        icon = {"running": "⟳", "ok": "✓", "failed": "✗"}.get(status, "•")
        color = {"running": "#8FB4FF", "ok": _PAL["green"], "failed": _PAL["bad"]}.get(status, "#C9D6F2")
        row = self._step_rows.get(n)
        if row is None:
            row = QLabel()
            self._steps_layout.addWidget(row)
            self._step_rows[n] = row
        short = label if len(label) <= 60 else label[:59] + "…"
        row.setToolTip(label)
        row.setText(f"<span style='color:{color}'>{icon}</span>&nbsp; {_html_escape(short)}")
        self.steps_box.show()

    def add_card(self, data: dict, on_action) -> QFrame:
        card = self._card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)
        head = QLabel(f"{_html_escape(data.get('icon') or '')} <b>{_html_escape(data.get('title') or '')}</b>".strip())
        head.setWordWrap(True)
        lay.addWidget(head)
        if data.get("body"):
            body = QLabel(_html_escape(data["body"]))
            body.setObjectName("Hint")
            body.setWordWrap(True)
            lay.addWidget(body)
        if data.get("code"):
            code = QLabel(_html_escape(str(data["code"])[:1500]))
            code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            code_css = ("font-family: Consolas, monospace; font-size: 11px; color: #CFE3FF; "
                        "background: rgba(0,0,0,90); border-radius: 8px; padding: 8px;")
            code.setProperty("_dark_css", code_css)
            code.setStyleSheet(_themed(code_css))
            code.setWordWrap(True)
            lay.addWidget(code)
        if data.get("image"):
            from interface.ui_extras import image_label
            pic = image_label(str(data["image"]))
            if pic is not None:
                lay.addWidget(pic)
        acts = [a for a in (data.get("actions") or []) if isinstance(a, dict) and a.get("label")]
        if acts:
            row = QHBoxLayout()
            row.setSpacing(6)
            for a in acts[:4]:
                b = QPushButton(str(a["label"])[:28])
                b.setObjectName("Chip")
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda _=False, act=a: on_action(act))
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)
        self._cards_layout.addWidget(card)
        self.cards_box.show()
        return card

    def set_suggestions(self, items: list, on_click):
        for b in self._chip_buttons:
            b.deleteLater()
        self._chip_buttons = []
        for text in (items or [])[:3]:
            b = QPushButton(str(text) if len(str(text)) <= 22 else str(text)[:21] + "…")
            b.setObjectName("Chip")
            b.setToolTip(f"Say or send: {text}")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if on_click:
                b.clicked.connect(lambda _=False, t=text: on_click(t))
            self._actions_layout.insertWidget(self._actions_layout.count() - 1, b)
            self._chip_buttons.append(b)
        self._sync_actions()

    UNDO_SECONDS = 10

    def show_undo(self, label: str):
        """Done already; the button counts down while undoing is one click (saying "undo" works later too)."""
        self._undo_label = label
        self._undo_left = self.UNDO_SECONDS
        if not hasattr(self, "_undo_timer"):
            self._undo_timer = QTimer(self)
            self._undo_timer.timeout.connect(self._undo_tick)
        self._undo_timer.start(1000)
        self.btn_undo.setToolTip(f"Undo {label}  ·  you can also say \"undo\" later")
        self.btn_undo.show()
        self._undo_tick(count=False)
        self._sync_actions()

    def _undo_tick(self, count: bool = True):
        if count:
            self._undo_left -= 1
        if self._undo_left <= 0:
            self._undo_timer.stop()
            self.btn_undo.hide()
            self._sync_actions()
            return
        self.btn_undo.setText(f"  Undo {self._undo_label}"[:28] + f"  ({self._undo_left}s)")

    def _sync_actions(self):
        self.actions_box.setVisible(bool(self._chip_buttons) or not self.btn_undo.isHidden())

    def set_heard(self, text: str):
        self.heard_label.setText(f"heard: {text}" if text else "")
        self.heard_label.setVisible(bool(text))

    def add_history(self, turn: dict, on_click):
        """One row per command: what you said, Flexie's reply (first lines), ✓/✗, time and duration."""
        row = QPushButton()
        row.setObjectName("HistoryRow")
        row.setCursor(Qt.CursorShape.PointingHandCursor)
        dark = ("QPushButton#HistoryRow { text-align: left; padding: 8px 10px; border-radius: 10px; "
                "background: rgba(17,31,57,150); border: 1px solid #1D3153; }"
                "QPushButton#HistoryRow:hover { border: 1px solid #3FA2FF; }")
        row.setProperty("_dark_css", dark)
        row.setStyleSheet(_themed(dark))
        turn["_row"] = row
        self.update_history(turn)
        row.clicked.connect(lambda _=False, t=turn: on_click(t))
        self._history_layout.insertWidget(0, row)                     # newest first
        while self._history_layout.count() > 41:                       # 40 rows + the stretch
            w = self._history_layout.takeAt(self._history_layout.count() - 2).widget()
            if w is not None:
                w.deleteLater()
        n = self._history_layout.count() - 1
        self.history_toggle.setText(f"History · {n}")
        self.history_toggle.show()
        self.history_area.setFixedHeight(min(260, 12 + 76 * n))          # grows with rows, then scrolls

    @staticmethod
    def update_history(turn: dict):
        row = turn.get("_row")
        if row is None:
            return
        mark = "…" if turn.get("ok") is None else ("✓" if turn["ok"] else "✗")
        took = f" · {turn['ms'] / 1000:.1f}s" if turn.get("ms") is not None else ""
        reply = " ".join(str(turn.get("reply") or "").split())
        reply = (reply[:110] + "…") if len(reply) > 110 else reply
        row.setText(f"{mark}  {turn.get('cmd', '')[:60]}\n     {reply or '…'}\n     {turn.get('time', '')}{took}")

    def _toggle_history(self, show: bool):
        self.history_area.setVisible(show)
        self.fit_to_content()
        self.layout_changed.emit()

    def set_note(self, text):
        """A short message under the state title (e.g. 'Clipboard is empty')."""
        self.status_label.setText(text)

    def set_metric(self, key, value):
        bar, lab = {"cpu": (self.cpu_progress, self.cpu_value),
                    "ram": (self.ram_progress, self.ram_value),
                    "batt": (self.batt_progress, self.batt_value)}[key]
        if value is None:
            lab.setText("—")
            lab.setToolTip("No battery found (desktop PC)")
            bar.setValue(0)
            return
        v = max(0.0, min(100.0, float(value)))
        lab.setText(f"{v:.0f}%" if key == "batt" else f"{v:.1f}%")
        bar.setValue(int(round(v)))
        if key == "batt":
            level = "crit" if v < 15 else "warn" if v < 30 else "ok"
        else:
            level = "crit" if v >= 90 else "warn" if v >= 75 else "ok"
        if level == "ok":
            c1, c2 = self._bar_colors[key]
        elif level == "warn":
            c1, c2 = "#FF9F2E", _PAL["orange"]
        else:
            c1, c2 = "#FF3B5C", _PAL["bad"]
        bar.set_colors(c1, c2)
        lab.setStyleSheet("" if level == "ok" else f"color: {c2};")

    def _init_provider_quick_switch(self):
        """Wire quick provider/model switch logic."""
        try:
            from utils.config import SUPPORTED_PROVIDERS as _SP
            def _on_provider_changed(text):
                pid = text.strip().lower() if text else "auto"
                combo = self.quick_model_combo
                combo.clear()
                if pid == "auto":
                    combo.addItems(["auto"])
                    combo.setCurrentText("auto")
                    combo.setEnabled(False)
                else:
                    models = _SP.get(pid, {}).get("models", [])
                    if models:
                        combo.addItems(models)
                    else:
                        combo.addItems(["tinyllama:latest","llama3:latest","mistral:latest"])
                    # Set current model
                    try:
                        from utils.config import Config as _C
                        cur = _C.get_model(pid) if pid != "ollama" else _C.OLLAMA_MODEL
                        if cur and combo.findText(cur) == -1:
                            combo.addItem(cur)
                        combo.setCurrentText(cur)
                    except Exception as _e:
                        logging.debug("[interface/ui.py:838] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    combo.setEnabled(True)
            self.quick_provider_combo.currentTextChanged.connect(_on_provider_changed)
            # Init with current active
            try:
                from utils.config import Config as _C
                active = getattr(_C, 'ACTIVE_PROVIDER', 'auto')
                idx = self.quick_provider_combo.findText(active)
                if idx >= 0:
                    self.quick_provider_combo.setCurrentIndex(idx)
                else:
                    _on_provider_changed(active)
            except Exception as _e:
                logging.debug("[interface/ui.py:848] Swallowed exception: %s: %s", type(_e).__name__, _e)
        except Exception as _e:
            logging.debug("[interface/ui.py:849] Swallowed exception: %s: %s", type(_e).__name__, _e)

    def refresh_provider_badge(self):
        """Update the provider pill and the provider chips from Config."""
        try:
            from utils.config import SUPPORTED_PROVIDERS as _SP
            from utils.config import Config as _C
            active = getattr(_C, 'ACTIVE_PROVIDER', 'auto')
            if active == "auto":
                model_disp = "Automatic fallback"
                dot_color = _PAL["cyan"]
                if not any(_C.get_api_key(pid) for pid in _SP):
                    dot_color = _PAL["bad"]
            else:
                model_disp = _C.get_model(active) if active != "ollama" else _C.OLLAMA_MODEL
                has_key = bool(_C.get_api_key(active)) if active != "ollama" else True
                dot_color = _PAL["green"] if has_key else _PAL["bad"]
            self.provider_label.setText(active.upper())
            full = model_disp or "—"
            fm = self.provider_model_label.fontMetrics()
            self.provider_model_label.setText(fm.elidedText(full, Qt.TextElideMode.ElideMiddle, 150))
            self.provider_model_label.setToolTip(full)
            self.provider_dot.setStyleSheet(f"color: {dot_color}; font-size: 14px; background: transparent; border: none;")
            for pid, lbl in self.provider_dots_widgets.items():
                has = bool(_C.get_api_key(pid)) if pid != "ollama" else True
                is_active = (active == pid) or (active == "auto" and pid == "groq")
                if is_active:
                    style = (f"color: #FFFFFF; background: rgba(37,139,255,60); border: 1px solid {_PAL['blue']};"
                             " font-weight: 700;")
                elif has:
                    style = "color: #9FF0D4; background: rgba(16,217,160,18); border: 1px solid rgba(16,217,160,60);"
                else:
                    style = "color: #6E7FA3; background: rgba(255,255,255,5); border: 1px solid #1D3153;"
                css = style + " font-size: 11px; border-radius: 9px; padding: 2px 8px;"
                lbl.setProperty("_dark_css", css)
                lbl.setStyleSheet(_themed(css))
                lbl.setToolTip("Active" if is_active else "Key saved" if has else "No key yet")
        except Exception as _e:
            logging.debug("[interface/ui.py:refresh_provider_badge] Swallowed exception: %s: %s", type(_e).__name__, _e)

    def set_minimal_mode(self, minimal=True):
        """Compact view (Ctrl+F): header, command box and answer only."""
        self._minimal = bool(minimal)
        full = not self._minimal
        for w in (self.status_card, self.metrics_frame, self.hardware_card, self.mode_container,
                  self.grid_container, self.bottom_container, self.ver_stamp, self.subtitle, self.status_pill):
            w.setVisible(full)
        if self._minimal or not self.quick_ai_container.isHidden():
            self.quick_ai_container.hide()
            self.provider_chevron.setPixmap(_glyph("chevron", 14, "#C9D6F2"))
        self.btn_min.setIcon(QIcon(_glyph("max" if self._minimal else "min", 16, "#C9D6F2")))
        self.btn_min.setToolTip("Full view" if self._minimal else "Compact view")
        self.fit_to_content()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and hasattr(self, "_drag_start"):
            self.move(event.globalPosition().toPoint() - self._drag_start)
            event.accept()

    def toggle_pin(self, pinned):
        flags = self.windowFlags()
        if pinned:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.show() # Reset flags requires re-showing

    def show_animated(self, target_pos):
        try:
            self.op_anim.finished.disconnect(self.hide)
        except Exception:
            pass
        screen = QApplication.screenAt(target_pos) or QApplication.primaryScreen()
        if screen is not None:                       # keep the whole panel on screen
            area = screen.availableGeometry()
            x = min(max(area.left(), target_pos.x()), area.right() - self.width())
            y = min(max(area.top(), target_pos.y()), area.bottom() - self.height())
            target_pos = QPoint(x, y)
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self.pos_anim.setStartValue(QPoint(target_pos.x() + 30, target_pos.y() + 16))
        self.pos_anim.setEndValue(target_pos)
        self.op_anim.setDuration(320)
        self.op_anim.setStartValue(0.0)
        self.op_anim.setEndValue(1.0)
        self.anim_group.start()

    def hide_animated(self):
        try:
            self.op_anim.finished.disconnect(self.hide)
        except Exception as _e:
            logging.debug("[interface/ui.py:hide_animated] Swallowed exception: %s: %s", type(_e).__name__, _e)
        self.anim_group.stop()
        self.op_anim.setDuration(220)
        self.op_anim.setStartValue(self.windowOpacity())
        self.op_anim.setEndValue(0.0)
        self.op_anim.finished.connect(self.hide)
        self.op_anim.start()


class Particle:
    """A single floating micro-particle with fading trail and state-reactive behavior."""
    def __init__(self, cx, cy, radius):
        self.angle    = random.uniform(0, math.pi * 2)
        self.distance = random.uniform(radius * 0.6, radius * 1.6)
        self.base_speed  = random.uniform(0.008, 0.04)
        self.speed    = self.base_speed
        self.size     = random.uniform(1.2, 3.2)
        self.life     = random.uniform(0.6, 1.0)
        self.decay    = random.uniform(0.008, 0.022)
        self.history  = []   # trail points

    def update(self, state, cx, cy):
        t = time.time()
        # State-reactive speed and orbit behaviour
        if state == "PROCESSING":
            self.speed = min(self.base_speed * 4.0, self.speed + 0.002)   # accelerate
            self.distance += math.sin(t * 3 + self.angle) * 0.4
        elif state == "SPEAKING":
            self.speed = self.base_speed * 2.0
            self.distance += math.sin(t * 12 + self.angle) * 1.5  # burst outward
        elif state == "LISTENING":
            self.speed = self.base_speed * 1.2
            self.distance = max(30, self.distance - 0.3)           # draw inward
        else:
            self.speed = self.base_speed
            self.distance += math.sin(t * 1.5 + self.angle) * 0.3

        self.distance = max(20, min(self.distance, 160))
        self.angle   += self.speed
        self.life    -= self.decay

        x = cx + math.cos(self.angle) * self.distance
        y = cy + math.sin(self.angle) * self.distance
        self.history.append(QPointF(x, y))
        if len(self.history) > 8:
            self.history.pop(0)
        return x, y


class EnhancedFlexieOrb(QWidget):
    # ── animatable properties ────────────────────────────────────────────────
    @pyqtProperty(float)
    def scale_factor(self):
        return self._scale
    @scale_factor.setter
    def scale_factor(self, v):
        self._scale = v
        self.update()

    @pyqtProperty(float)
    def view_scale(self):
        return self._view_scale
    @view_scale.setter
    def view_scale(self, v):
        self._view_scale = v
        self.update()

    @pyqtProperty(float)
    def eye_openness(self):
        return self._eye_openness
    @eye_openness.setter
    def eye_openness(self, v):
        self._eye_openness = v
        self.update()

    @pyqtProperty(float)
    def glow_intensity(self):
        return self._glow_intensity
    @glow_intensity.setter
    def glow_intensity(self, v):
        self._glow_intensity = v
        self.update()

    @pyqtProperty(float)
    def wake_burst(self):
        return self._wake_burst
    @wake_burst.setter
    def wake_burst(self, v):
        self._wake_burst = v
        self.update()

    # colour interpolation target (0-1 blend toward new state colour)
    @pyqtProperty(float)
    def color_blend(self):
        return self._color_blend
    @color_blend.setter
    def color_blend(self, v):
        self._color_blend = v
        self.update()

    # ── state colour palette ─────────────────────────────────────────────────
    STATE_COLORS = {
        "IDLE":       ("#00FF41", "#008F11"),   # Neon Green
        "SLEEP":      ("#00CC33", "#005511"),   # Dim Neon Green
        "MINIMIZED":  ("#00CC33", "#005511"),
        "WAKE":       ("#00FF41", "#00AA22"),
        "LISTENING":  ("#39FF14", "#00CC44"),   # Bright Green
        "PROCESSING": ("#FFD700", "#FF8C00"),   # Amber/Gold
        "SPEAKING":   ("#00FFFF", "#0088FF"),   # Cyan/Blue
        "SUCCESS":    ("#CC44FF", "#8800FF"),   # Purple
        "WARNING":    ("#FF8C00", "#FF4400"),   # Orange
        "ALERT":      ("#FF3B30", "#FF0000"),   # Red
        "ERROR":      ("#FF3B30", "#FF0000"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(300, 300)
        self.state = "SLEEP"
        self.mode  = "professional"

        # core animation state
        self._scale         = 1.0
        self._view_scale    = 0.40
        self._eye_openness  = 0.0
        self._glow_intensity= 0.0
        self._rot           = 0.0
        self._eye_blink     = 0.0
        self._pulse         = 0.0
        self._wake_burst    = 0.0
        self._scan_line     = 0.0
        self._color_blend   = 0.0
        self._frame_count   = 0

        # colour transition
        self._accent_from   = QColor("#00FF41")
        self._accent_to     = QColor("#00FF41")
        self._secondary_from= QColor("#008F11")
        self._secondary_to  = QColor("#008F11")

        # eye scan (PROCESSING) – automated left→right→up→down cycle
        self._scan_phase    = 0   # 0=→, 1=←, 2=↑, 3=↓
        self._scan_t        = 0.0
        self._scan_eye_dx   = 0.0
        self._scan_eye_dy   = 0.0

        # radar sweep (LISTENING)
        self._radar_angle   = 0.0

        # mouth pulse (SPEAKING)
        self._mouth_open    = 0.0

        # energy core pulse
        self._core_pulse    = 0.0

        self.setMouseTracking(True)
        self._mouse_pos = QPointF(150.0, 150.0)
        self.particles  = []

        # ── breathing animation ─────────────────────────────────────────────
        self.breath = QPropertyAnimation(self, b"scale_factor")
        self.breath.setDuration(4000)
        self.breath.setStartValue(0.97)
        self.breath.setEndValue(1.03)
        self.breath.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.breath.setLoopCount(-1)
        self.breath.start()

        # ── view / eye animations ───────────────────────────────────────────
        self.view_anim = QPropertyAnimation(self, b"view_scale")
        self.view_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.eye_anim = QPropertyAnimation(self, b"eye_openness")
        self.eye_anim.setEasingCurve(QEasingCurve.Type.OutBack)

        # ── colour transition animation ─────────────────────────────────────
        self.color_anim = QPropertyAnimation(self, b"color_blend")
        self.color_anim.setDuration(600)
        self.color_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        # ── wake burst ──────────────────────────────────────────────────────
        self.burst_anim = QPropertyAnimation(self, b"wake_burst")
        self.burst_anim.setDuration(900)
        self.burst_anim.setStartValue(1.0)
        self.burst_anim.setEndValue(0.0)
        self.burst_anim.setEasingCurve(QEasingCurve.Type.OutQuad)

        # ── wake sequence ───────────────────────────────────────────────────
        self.wake_seq = QSequentialAnimationGroup(self)
        _su = QPropertyAnimation(self, b"view_scale")
        _su.setDuration(500)
        _su.setStartValue(0.40)
        _su.setEndValue(1.0)
        _su.setEasingCurve(QEasingCurve.Type.OutBack)
        _eo = QPropertyAnimation(self, b"eye_openness")
        _eo.setDuration(600)
        _eo.setStartValue(0.0)
        _eo.setEndValue(1.0)
        _eo.setEasingCurve(QEasingCurve.Type.OutElastic)
        self.wake_seq.addAnimation(_su)
        self.wake_seq.addAnimation(_eo)

        # ── main render timer (~60 fps) ─────────────────────────────────────
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_anim)
        self.timer.start(16)

    # ── mouse events – pass through so window stays draggable ───────────────
    def mouseMoveEvent(self, event):
        self._mouse_pos = event.position()
        event.ignore()
    def mousePressEvent(self, event):
        event.ignore()
    def mouseReleaseEvent(self, event):
        event.ignore()
    def leaveEvent(self, event):
        self._mouse_pos = QPointF(150.0, 150.0)
        event.ignore()

    # ── helpers ─────────────────────────────────────────────────────────────
    def _lerp_color(self, c1, c2, t):
        t = max(0.0, min(1.0, t))
        return QColor(
            int(c1.red()   + (c2.red()   - c1.red())   * t),
            int(c1.green() + (c2.green() - c1.green()) * t),
            int(c1.blue()  + (c2.blue()  - c1.blue())  * t),
        )

    def _get_face_path(self, center, offset, w, h):
        path = QPainterPath()
        path.addEllipse(
            QRectF(center.x() + offset.x() - w/2,
                   center.y() + offset.y() - h/2, w, h))
        return path

    # ── animation update ─────────────────────────────────────────────────────
    def _update_anim(self):
        self._frame_count += 1
        cpu = psutil.cpu_percent()
        if cpu > 90 and self._frame_count % 4 != 0:
            return
        if cpu > 70 and self._frame_count % 2 != 0:
            return
        if not self.isVisible():
            return

        t = time.time()
        st = self.state

        # ring rotation speed per state
        rot_speeds = {"PROCESSING": 6.0, "LISTENING": 2.5,
                      "SPEAKING": 3.5, "SLEEP": 0.5, "MINIMIZED": 0.3}
        self._rot = (self._rot + rot_speeds.get(st, 1.2)) % 360

        # scan line (PROCESSING)
        self._scan_line = (t * 130) % 300

        # radar sweep angle (LISTENING)
        if st == "LISTENING":
            self._radar_angle = (self._radar_angle + 2.5) % 360

        # pulse & glow
        if st == "LISTENING":
            self._pulse = abs(math.sin(t * 6)) * 22
            self._glow_intensity = 0.75 + 0.25 * abs(math.sin(t * 8))
        elif st == "SPEAKING":
            self._pulse = abs(math.sin(t * 10)) * 18
            self._glow_intensity = 0.85 + 0.15 * abs(math.sin(t * 12))
            self._mouth_open = abs(math.sin(t * 9))
        elif st == "PROCESSING":
            self._pulse = abs(math.sin(t * 14)) * 30
            self._glow_intensity = 0.6 + 0.4 * abs(math.sin(t * 5))
        elif st in ("SLEEP", "MINIMIZED"):
            self._pulse = 0
            self._glow_intensity = 0.06 * abs(math.sin(t * 0.7))
        else:
            self._pulse = 0
            self._glow_intensity = 0.28 + 0.1 * math.sin(t * 1.8)

        # energy core pulse
        core_speeds = {"PROCESSING": 8.0, "SPEAKING": 11.0,
                       "LISTENING": 5.0, "SLEEP": 0.6}
        self._core_pulse = 0.4 + 0.6 * abs(math.sin(t * core_speeds.get(st, 1.5)))

        # eye scanning (PROCESSING: automated L→R→U→D cycle)
        if st == "PROCESSING":
            self._scan_t += 0.02
            cycle = self._scan_t % (math.pi * 4)
            quad  = int(cycle / math.pi) % 4
            phase = (cycle % math.pi) / math.pi   # 0→1 within each quadrant
            if quad == 0:  # left → right
                self._scan_eye_dx = math.sin(phase * math.pi) * 8
                self._scan_eye_dy = 0
            elif quad == 1:  # right → left
                self._scan_eye_dx = -math.sin(phase * math.pi) * 8
                self._scan_eye_dy = 0
            elif quad == 2:  # up → down
                self._scan_eye_dx = 0
                self._scan_eye_dy = -math.sin(phase * math.pi) * 6
            else:  # down → up
                self._scan_eye_dx = 0
                self._scan_eye_dy = math.sin(phase * math.pi) * 6
        else:
            self._scan_eye_dx = 0
            self._scan_eye_dy = 0

        # eye blink (SPEAKING)
        if st == "SPEAKING":
            self._eye_blink = abs(math.sin(t * 12)) * 8
        else:
            self._eye_blink = 0

        # spawn particles
        max_p = {"SLEEP": 10, "MINIMIZED": 6, "PROCESSING": 60,
                 "SPEAKING": 50, "LISTENING": 35}
        cap = max_p.get(st, 25)
        if random.random() < (0.15 if st in ("SLEEP","MINIMIZED") else 0.55):
            if len(self.particles) < cap:
                self.particles.append(Particle(0, 0, 80))

        # expire dead particles
        self.particles = [p for p in self.particles if p.life > 0]

        try:
            self.update()
        except Exception as _e:
            logging.debug("[interface/ui.py:1285] Swallowed exception: %s: %s", type(_e).__name__, _e)

    # ── state change ─────────────────────────────────────────────────────────
    def set_state(self, state):
        new_st = state.upper()

        # start colour transition
        acc_hex, sec_hex = self.STATE_COLORS.get(new_st, self.STATE_COLORS["IDLE"])
        self._accent_from   = self._lerp_color(self._accent_from,   self._accent_to,   self._color_blend)
        self._secondary_from= self._lerp_color(self._secondary_from,self._secondary_to,self._color_blend)
        self._accent_to     = QColor(acc_hex)
        self._secondary_to  = QColor(sec_hex)
        self.color_anim.stop()
        self._color_blend = 0.0
        self.color_anim.setStartValue(0.0)
        self.color_anim.setEndValue(1.0)
        self.color_anim.start()

        self.state = new_st
        is_active = new_st in ("WAKE","LISTENING","SPEAKING","PROCESSING")

        if new_st == "WAKE":
            self.wake_seq.stop()
            self._view_scale = 0.40
            self._eye_openness = 0.0
            self.wake_seq.start()
            self.burst_anim.stop()
            self._wake_burst = 1.0
            self.burst_anim.start()
            self.state = "LISTENING"
        elif is_active:
            self.view_anim.stop()
            self.view_anim.setDuration(400)
            self.view_anim.setEndValue(1.0)
            self.view_anim.start()
            self.eye_anim.stop()
            self.eye_anim.setDuration(350)
            self.eye_anim.setEndValue(1.0)
            self.eye_anim.start()
        else:
            dur_v = 1500 if new_st == "SLEEP" else 800
            end_v = 0.40 if new_st == "SLEEP" else 0.30
            self.view_anim.stop()
            self.view_anim.setDuration(dur_v)
            self.view_anim.setEndValue(end_v)
            self.view_anim.start()
            self.eye_anim.stop()
            self.eye_anim.setDuration(1000 if new_st == "SLEEP" else 500)
            self.eye_anim.setEndValue(0.0)
            self.eye_anim.start()

        # breath speed
        dur_b = {"LISTENING":600,"SPEAKING":800,"PROCESSING":350,
                 "SLEEP":5000,"MINIMIZED":3500}.get(self.state, 2500)
        self.breath.stop()
        self.breath.setDuration(dur_b)
        self.breath.start()

    # ── paint ────────────────────────────────────────────────────────────────
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        center  = QPointF(150.0, 150.0)
        t       = time.time()
        v       = self._view_scale
        scale   = max(0.1, self._scale * v)
        st      = self.state
        is_sleep= st in ("SLEEP","MINIMIZED")

        # ── interpolated accent colour ───────────────────────────────────────
        accent   = self._lerp_color(self._accent_from,    self._accent_to,    self._color_blend)
        secondary= self._lerp_color(self._secondary_from, self._secondary_to, self._color_blend)

        # ── PARALLAX OFFSETS (max 8px) ───────────────────────────────────────
        mx = (self._mouse_pos.x() - center.x()) / 150.0 * 8.0
        my = (self._mouse_pos.y() - center.y()) / 150.0 * 8.0

        def layer(fx, fy=None):
            """Return QPointF offset for a depth layer (0-1 factor)."""
            if fy is None:
                fy = fx
            return QPointF(center.x() + mx * fx, center.y() + my * fy)

        bg_c     = layer(0.10)   # neural background
        ring_c   = layer(0.30)   # outer rings / visualiser
        part_c   = layer(0.50)   # particles
        face_c   = layer(0.70)   # face body + core
        eye_c    = layer(1.00)   # eyes
        ar       = accent.red()
        ag = accent.green()
        ab = accent.blue()

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 0 – Neural background (clipped to face shape)
        # ═══════════════════════════════════════════════════════════════════
        if v > 0.3:
            clip = self._get_face_path(bg_c, QPointF(0,0), 96*scale, 96*scale)
            painter.setClipPath(clip)
            painter.setPen(QPen(QColor(ar, ag, ab, int(30*v)), 1))
            for i in range(10):
                nx1 = bg_c.x() + math.sin(t*0.7 + i*0.9) * 45*scale
                ny1 = bg_c.y() + math.cos(t*0.6 + i*1.1) * 45*scale
                nx2 = bg_c.x() + math.sin(t*0.9 - i*0.7) * 45*scale
                ny2 = bg_c.y() + math.cos(t*0.8 + i*0.8) * 45*scale
                painter.drawLine(QPointF(nx1, ny1), QPointF(nx2, ny2))
            painter.setClipping(False)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 0.5 – Wake burst ring
        # ═══════════════════════════════════════════════════════════════════
        if self._wake_burst > 0.01:
            br = 80 + 130 * (1.0 - self._wake_burst)
            ba = int(255 * self._wake_burst)
            bg = QRadialGradient(center, br)
            bg.setColorAt(0,   QColor(ar, ag, ab, 0))
            bg.setColorAt(0.55,QColor(ar, ag, ab, ba))
            bg.setColorAt(1,   QColor(ar, ag, ab, 0))
            painter.setBrush(bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(center, br, br)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 1 – Volumetric ambient glow
        # ═══════════════════════════════════════════════════════════════════
        if self._glow_intensity > 0.01 and v > 0.25:
            glow_r = (140 + self._pulse) * scale
            ga     = int(110 * self._glow_intensity * v)
            gg = QRadialGradient(ring_c, glow_r)
            gg.setColorAt(0,   QColor(ar, ag, ab, ga))
            gg.setColorAt(0.45,QColor(secondary.red(), secondary.green(), secondary.blue(), int(ga*0.55)))
            gg.setColorAt(1,   Qt.GlobalColor.transparent)
            painter.setBrush(gg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(ring_c, glow_r, glow_r)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 2 – Circular audio spectrum (30% parallax)
        # ═══════════════════════════════════════════════════════════════════
        if v > 0.5 and st in ("LISTENING","SPEAKING","PROCESSING"):
            num_bars = 52
            vis_r    = 105 * scale
            for i in range(num_bars):
                rad_a = math.radians((i / num_bars) * 360 + self._rot * 0.4)
                if st == "PROCESSING":
                    val = math.sin(t * 6 + i * 0.55) * 0.5 + 0.5
                elif st == "SPEAKING":
                    val = abs(math.sin(t * 8 + i * 0.3)) * random.uniform(0.5, 1.0)
                else:  # LISTENING
                    val = abs(math.sin(t * 4 + i * 0.4)) * random.uniform(0.1, 0.5)
                blen = (6 + 18 * val) * scale
                p1 = QPointF(ring_c.x() + math.cos(rad_a) * vis_r,
                             ring_c.y() + math.sin(rad_a) * vis_r)
                p2 = QPointF(ring_c.x() + math.cos(rad_a) * (vis_r + blen),
                             ring_c.y() + math.sin(rad_a) * (vis_r + blen))
                bc = QColor(ar, ag, ab, int(210 * val * v))
                painter.setPen(QPen(bc, 2.0*scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(p1, p2)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 3 – Holographic rings & HUD accents (30% parallax)
        # ═══════════════════════════════════════════════════════════════════
        if v > 0.45:
            ri = int(self._rot)

            # 0. Outermost ambient ring with 8 glowing nodes
            r_outer2 = 115 * scale
            painter.setPen(QPen(QColor(ar, ag, ab, int(25*v)), 0.7*scale, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(ring_c, r_outer2, r_outer2)
            for node_i in range(8):
                node_angle = math.radians((self._rot * 0.5 + node_i * 45) % 360)
                nx = ring_c.x() + math.cos(node_angle) * r_outer2
                ny = ring_c.y() + math.sin(node_angle) * r_outer2
                node_pulse = int(80 * v * (0.5 + 0.5 * abs(math.sin(t * 2.2 + node_i * 0.78))))
                nhalo = QRadialGradient(QPointF(nx, ny), 5 * scale)
                nhalo.setColorAt(0, QColor(ar, ag, ab, node_pulse))
                nhalo.setColorAt(1, QColor(ar, ag, ab, 0))
                painter.setBrush(nhalo)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(nx, ny), 4*scale, 4*scale)

            # 1. Inner concentric tech ring
            r_inner = 65 * scale
            painter.setPen(QPen(QColor(ar, ag, ab, int(65*v)), 1.0*scale, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(ring_c, r_inner, r_inner)

            # 6 rotating glowing orbital nodes with halos + cross-connections
            node_positions = []
            for node_i in range(6):
                node_angle = math.radians((self._rot * 1.6 + node_i * 60) % 360)
                nx = ring_c.x() + math.cos(node_angle) * r_inner
                ny = ring_c.y() + math.sin(node_angle) * r_inner
                node_positions.append(QPointF(nx, ny))
                halo_r = 5 * scale
                nhalo = QRadialGradient(QPointF(nx, ny), halo_r)
                nhalo.setColorAt(0, QColor(ar, ag, ab, int(160 * v)))
                nhalo.setColorAt(1, QColor(ar, ag, ab, 0))
                painter.setBrush(nhalo)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(nx, ny), halo_r, halo_r)
                painter.setBrush(QColor(ar, ag, ab, int(255*v)))
                painter.drawEllipse(QPointF(nx, ny), 2.2*scale, 2.2*scale)
            # Cross-connections between opposite nodes
            for ci in range(3):
                cj = ci + 3
                painter.setPen(QPen(QColor(ar, ag, ab, int(35*v)), 0.6*scale))
                painter.drawLine(node_positions[ci], node_positions[cj])

            # 2. Middle concentric orbital ring with full-circumference tick marks
            r_mid = 80 * scale
            painter.setPen(QPen(QColor(ar, ag, ab, int(45*v)), 0.9*scale, Qt.PenStyle.SolidLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(ring_c, r_mid, r_mid)
            for tick_i in range(60):
                ta = math.radians(tick_i * 6 + self._rot * 0.15)
                is_major = (tick_i % 5 == 0)
                tlen = 5.0 * scale if is_major else 2.5 * scale
                talpha = int(120 * v) if is_major else int(50 * v)
                tp1 = QPointF(ring_c.x() + math.cos(ta) * (r_mid - tlen),
                              ring_c.y() + math.sin(ta) * (r_mid - tlen))
                tp2 = QPointF(ring_c.x() + math.cos(ta) * r_mid,
                              ring_c.y() + math.sin(ta) * r_mid)
                painter.setPen(QPen(QColor(ar, ag, ab, talpha),
                                    1.0*scale if is_major else 0.6*scale))
                painter.drawLine(tp1, tp2)

            # 3. Outer dashed orbit ring with outward-facing radial ticks
            r_outer = 97 * scale
            painter.setPen(QPen(QColor(ar, ag, ab, int(55*v)), 1.0*scale, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(ring_c, r_outer, r_outer)
            for tick_i in range(60):
                ta = math.radians(tick_i * 6 - self._rot * 0.1)
                is_major = (tick_i % 10 == 0)
                tlen = 6.0 * scale if is_major else 2.5 * scale
                talpha = int(110 * v) if is_major else int(38 * v)
                tp1 = QPointF(ring_c.x() + math.cos(ta) * r_outer,
                              ring_c.y() + math.sin(ta) * r_outer)
                tp2 = QPointF(ring_c.x() + math.cos(ta) * (r_outer + tlen),
                              ring_c.y() + math.sin(ta) * (r_outer + tlen))
                painter.setPen(QPen(QColor(ar, ag, ab, talpha),
                                    1.0*scale if is_major else 0.5*scale))
                painter.drawLine(tp1, tp2)

            if st == "PROCESSING":
                # Three stacked rotating arcs at different speeds
                for idx, (span_deg, alpha, ring_r, speed_mult) in enumerate([
                        (140, 230, 97, 1.0), (90, 170, 88, -1.5), (55, 110, 78, 2.2)]):
                    rc = QPointF(ring_c.x(), ring_c.y())
                    rr = ring_r * scale
                    ar2 = QRectF(rc.x()-rr, rc.y()-rr, rr*2, rr*2)
                    start = int((ri * speed_mult * 16) % (360*16))
                    clr = QColor(ar, ag, ab, alpha)
                    pen_w = (4.0 - idx * 0.8) * scale
                    painter.setPen(QPen(clr, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawArc(ar2.toRect(), start, span_deg*16)
            else:
                # Two breathing arcs
                rr = 97 * scale
                ar2 = QRectF(ring_c.x()-rr, ring_c.y()-rr, rr*2, rr*2)
                off = int(22 * math.sin(t * 4))
                clr = QColor(ar, ag, ab, 185)
                painter.setPen(QPen(clr, 3.2*scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawArc(ar2.toRect(), (ri + off) * 16, 80*16)
                painter.drawArc(ar2.toRect(), (ri + 180 + off) * 16, 80*16)

            # LISTENING – radar sweep
            if st == "LISTENING":
                sweep_r = 108 * scale
                sweep_end = QPointF(
                    ring_c.x() + math.cos(math.radians(self._radar_angle)) * sweep_r,
                    ring_c.y() + math.sin(math.radians(self._radar_angle)) * sweep_r)
                sweep_grad = QLinearGradient(ring_c, sweep_end)
                sweep_grad.setColorAt(0, QColor(ar, ag, ab, 0))
                sweep_grad.setColorAt(1, QColor(ar, ag, ab, 160))
                painter.setPen(QPen(QBrush(sweep_grad), 2.0*scale))
                painter.drawLine(ring_c, sweep_end)
                # radar fill arc
                rfill = QRadialGradient(ring_c, sweep_r)
                rfill.setColorAt(0,   QColor(ar, ag, ab, 18))
                rfill.setColorAt(1,   QColor(ar, ag, ab, 0))
                painter.setBrush(rfill)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPie(QRectF(ring_c.x()-sweep_r, ring_c.y()-sweep_r,
                                       sweep_r*2, sweep_r*2),
                                int((self._radar_angle - 30) * 16), 30*16)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 4 – Particles with fading trails & connection lines (50% parallax)
        # ═══════════════════════════════════════════════════════════════════
        if v > 0.4:
            p_coords = []
            for p in self.particles:
                px, py = p.update(st, part_c.x(), part_c.y())
                p_coords.append((px, py, p.life))
                if len(p.history) > 1:
                    for k in range(len(p.history)-1):
                        seg_alpha = int(max(0, p.life) * 90 * (k / len(p.history)))
                        trail_c = QColor(ar, ag, ab, seg_alpha)
                        painter.setPen(QPen(trail_c, p.size * 0.5 * scale))
                        painter.drawLine(p.history[k], p.history[k+1])
                dot_c = QColor(ar, ag, ab, int(255 * max(0, p.life) * v))
                painter.setBrush(dot_c)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(px, py), p.size*scale, p.size*scale)

            # Subtle animated connection lines between nearby orbital particles
            num_pts = min(len(p_coords), 24)
            thresh_sq = (30 * scale) ** 2
            for i in range(num_pts):
                x1, y1, l1 = p_coords[i]
                for j in range(i + 1, num_pts):
                    x2, y2, l2 = p_coords[j]
                    d2 = (x1 - x2)**2 + (y1 - y2)**2
                    if d2 < thresh_sq:
                        prox = 1.0 - math.sqrt(d2) / (30 * scale)
                        line_a = int(min(l1, l2) * prox * 65 * v)
                        painter.setPen(QPen(QColor(ar, ag, ab, line_a), 0.8 * scale))
                        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 5 – Face body + spherical lighting (70% parallax)
        # ═══════════════════════════════════════════════════════════════════
        orb_size = 98 * scale
        orb_r = orb_size / 2
        QRectF(face_c.x() - orb_r, face_c.y() - orb_r, orb_size, orb_size)

        # energy core (behind face body)
        core_r = orb_size * 0.55 * self._core_pulse
        cg = QRadialGradient(face_c, core_r)
        cg.setColorAt(0, QColor(ar, ag, ab, int(80 * self._glow_intensity * self._core_pulse)))
        cg.setColorAt(0.4, QColor(ar, ag, ab, int(30 * self._core_pulse * v)))
        cg.setColorAt(1, Qt.GlobalColor.transparent)
        painter.setBrush(cg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(face_c, core_r*1.3, core_r*1.3)

        # face body gradient (deep black and dark-green spherical glass)
        bg2 = QRadialGradient(QPointF(face_c.x(), face_c.y() - orb_r * 0.25), orb_size * 1.05)
        bg2.setColorAt(0.0,  QColor(4, 20, 10, int(225 * v)))
        bg2.setColorAt(0.60, QColor(2, 10, 5, int(240 * v)))
        bg2.setColorAt(0.85, QColor(secondary.red(), secondary.green(), secondary.blue(), int(55 * v)))
        bg2.setColorAt(1.0,  QColor(0, 4, 2, int(255 * v)))
        painter.setBrush(bg2)
        border_a = int(140*v + self._pulse * 0.9)
        painter.setPen(QPen(QColor(ar, ag, ab, border_a), 2.4*scale))
        painter.drawEllipse(face_c, orb_r, orb_r)

        # Bottom rim bounce light (subtle spherical glass refraction)
        painter.setClipPath(self._get_face_path(face_c, QPointF(0,0), orb_size, orb_size))
        rim_g = QLinearGradient(QPointF(face_c.x(), face_c.y() + orb_r * 0.2),
                                QPointF(face_c.x(), face_c.y() + orb_r))
        rim_g.setColorAt(0.0, Qt.GlobalColor.transparent)
        rim_g.setColorAt(1.0, QColor(ar, ag, ab, int(65 * v)))
        painter.setBrush(rim_g)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(face_c, orb_r - 1.5, orb_r - 1.5)

        # PROCESSING – scan line inside face
        if st == "PROCESSING" and v > 0.35:
            scan_a = int(50 * v)
            scan_y = face_c.y() - orb_r + (self._scan_line % orb_size)
            painter.setPen(QPen(QColor(ar, ag, ab, scan_a), 2.5))
            painter.drawLine(QPointF(face_c.x() - orb_r, scan_y),
                             QPointF(face_c.x() + orb_r, scan_y))
            flg = QRadialGradient(QPointF(face_c.x(), scan_y), orb_size*0.75)
            flg.setColorAt(0, QColor(ar, ag, ab, int(70*v)))
            flg.setColorAt(1, Qt.GlobalColor.transparent)
            painter.setBrush(flg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(face_c.x(), scan_y), orb_size*0.5, 5)

        # ── Glass reflection (curved forehead sheen — enhanced) ─────────────
        hl_g = QLinearGradient(QPointF(face_c.x() - orb_r*0.25, face_c.y() - orb_r),
                               QPointF(face_c.x(), face_c.y() - orb_r * 0.05))
        hl_g.setColorAt(0.0, QColor(255, 255, 255, int(120*v)))
        hl_g.setColorAt(0.45, QColor(255, 255, 255, int(45*v)))
        hl_g.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(hl_g)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(face_c.x() - orb_r*0.12, face_c.y() - orb_r * 0.44),
                           orb_r * 0.72, orb_r * 0.38)
        # Small bright specular dot (top-left quadrant)
        spec_g = QRadialGradient(QPointF(face_c.x() - orb_r*0.28, face_c.y() - orb_r*0.52), orb_r*0.22)
        spec_g.setColorAt(0.0, QColor(255, 255, 255, int(180*v)))
        spec_g.setColorAt(0.5, QColor(255, 255, 255, int(55*v)))
        spec_g.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(spec_g)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(face_c.x() - orb_r*0.28, face_c.y() - orb_r*0.52),
                           orb_r*0.22, orb_r*0.14)

        # Moving holographic sheen (diagonal shimmer)
        sheen_phase = (t * 0.5) % 2.0 - 1.0
        sheen_x = face_c.x() + orb_size * (sheen_phase * 0.6)
        sheen_g = QLinearGradient(QPointF(sheen_x - 30, face_c.y() - orb_r),
                                   QPointF(sheen_x + 30, face_c.y() + orb_r))
        sheen_g.setColorAt(0, QColor(255,255,255, 0))
        sheen_g.setColorAt(0.5, QColor(255,255,255, int(30*v)))
        sheen_g.setColorAt(1, QColor(255,255,255, 0))
        painter.setBrush(sheen_g)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(face_c, orb_r, orb_r)
        painter.setClipping(False)

        # ── Subtle curved mouth (expressive AI face) ────────────────────
        if st == "SPEAKING" and v > 0.5:
            mouth_y  = face_c.y() + orb_size * 0.22
            mouth_w  = orb_size * 0.36 * (0.5 + self._mouth_open * 0.5)
            mouth_h  = max(2.5, 6 * scale * self._mouth_open)
            mc = QColor(ar, ag, ab, int(210 * self._mouth_open * v))
            painter.setBrush(mc)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(
                QRectF(face_c.x() - mouth_w/2, mouth_y - mouth_h/2, mouth_w, mouth_h),
                mouth_h/2, mouth_h/2)
        elif not is_sleep and v > 0.4:
            mouth_y  = face_c.y() + orb_size * 0.22
            mouth_w  = 18 * scale
            m_path = QPainterPath()
            m_path.moveTo(face_c.x() - mouth_w/2, mouth_y)
            m_path.quadTo(face_c.x(), mouth_y + 3.2 * scale, face_c.x() + mouth_w/2, mouth_y)
            painter.setPen(QPen(QColor(ar, ag, ab, int(130 * v)), 1.6 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(m_path)

        # ═══════════════════════════════════════════════════════════════════
        # LAYER 6 – Eyes (100% parallax)
        # ═══════════════════════════════════════════════════════════════════
        eye_gap = 25 * scale
        eye_cx_l = eye_c.x() - eye_gap
        eye_cx_r = eye_c.x() + eye_gap
        eye_cy   = eye_c.y() - 1 * scale
        eye_w    = 23 * scale

        if is_sleep or self._eye_openness < 0.05:
            # sleeping slit
            slit_h = max(1.5, 2.0 * scale)
            painter.setBrush(QColor(ar, ag, ab, int(110*v)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(eye_cx_l-eye_w/2, eye_cy-slit_h/2, eye_w, slit_h), 2, 2)
            painter.drawRoundedRect(QRectF(eye_cx_r-eye_w/2, eye_cy-slit_h/2, eye_w, slit_h), 2, 2)
        else:
            eye_h = max(3.0, (12 + self._eye_blink) * self._eye_openness) * scale

            # PROCESSING scan override; else follow mouse
            if st == "PROCESSING":
                p_dx = self._scan_eye_dx * scale
                p_dy = self._scan_eye_dy * scale
            else:
                p_dx = (self._mouse_pos.x() - center.x()) / 150.0 * (eye_w * 0.18)
                p_dy = (self._mouse_pos.y() - center.y()) / 150.0 * (eye_h * 0.18)

            # Unified soft ambient visor glow across eye region (eliminates dark center pinch)
            visor_g = QRadialGradient(QPointF(eye_c.x(), eye_cy), 44 * scale)
            visor_g.setColorAt(0.0, QColor(ar, ag, ab, int(85 * self._eye_openness * v)))
            visor_g.setColorAt(0.6, QColor(ar, ag, ab, int(30 * self._eye_openness * v)))
            visor_g.setColorAt(1.0, Qt.GlobalColor.transparent)
            painter.setBrush(visor_g)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(eye_c.x(), eye_cy), 44 * scale, 18 * scale)

            for ecx in (eye_cx_l, eye_cx_r):
                # eye glow halo (soft circular glow per eye)
                glow_r = 18 * scale
                eg = QRadialGradient(QPointF(ecx, eye_cy), glow_r)
                eg.setColorAt(0,   QColor(ar, ag, ab, int(220 * self._eye_openness * v)))
                eg.setColorAt(0.5, QColor(ar, ag, ab, int(70  * self._eye_openness * v)))
                eg.setColorAt(1,   Qt.GlobalColor.transparent)
                painter.setBrush(eg)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(ecx, eye_cy), glow_r, glow_r)

                # eye body (smooth rounded capsule)
                painter.setBrush(accent)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(
                    QRectF(ecx-eye_w/2, eye_cy-eye_h/2, eye_w, eye_h), eye_h/2, eye_h/2)

                # PROCESSING – iris spinner
                if st == "PROCESSING":
                    painter.setPen(QPen(QColor(255,255,255,160), 1.5))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    ir = eye_h * 0.38
                    painter.drawArc(
                        QRectF(ecx-ir, eye_cy-ir, ir*2, ir*2),
                        int(self._rot*16), 100*16)
                    painter.drawArc(
                        QRectF(ecx-ir, eye_cy-ir, ir*2, ir*2),
                        int(self._rot*16 + 180*16), 100*16)

                # pupil highlight (tracks mouse / scan)
                hw = eye_w * 0.22
                hh = eye_h * 0.30
                painter.setBrush(QColor(255, 255, 255, int(240 * self._eye_openness)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(
                    QPointF(ecx + eye_w*0.14 + p_dx, eye_cy - eye_h*0.14 + p_dy),
                    hw, hh)

def _close_open_marks(md: str) -> str:
    """Close a **bold**, `code` or ``` block that is still being typed, so a half-streamed reply renders cleanly."""
    if md.count("```") % 2:
        return md + "\n```"
    tail = ""
    if md.count("`") % 2:
        tail += "`"
    if md.count("**") % 2:
        tail += "**"
    return md.rstrip() + tail


class _OrbOverlay(QWidget):
    """Drawn on top of whichever orb style is active: a progress ring while a build or coding agent runs,
    a shrinking ring for a timed mute, and a small mute mark. Never takes mouse clicks."""

    RADIUS = 112

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.progress: float | None = None       # None = no task; <0 = running, unknown share; 0..1 = share done
        self.muted = False
        self.mute_until = 0.0
        self.mute_start = 0.0
        self._spin = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_progress(self, value):
        self.progress = value
        self._sync()

    def set_mute(self, muted: bool, until: float = 0.0):
        self.muted, self.mute_until = bool(muted), float(until or 0)
        self.mute_start = time.time() if muted and until else 0.0
        self._sync()

    def _sync(self):
        busy = self.progress is not None or self.muted            # repaint as the orb grows/shrinks
        if busy and not self._timer.isActive():
            self._timer.start(50)
        elif not busy:
            self._timer.stop()
        self.update()

    def _tick(self):
        self._spin = (self._spin + 6) % 360
        self.update()

    def paintEvent(self, event):
        if self.progress is None and not self.muted:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        orb = getattr(self.parent(), "orb", None)        # hug the orb at its current size (smaller when asleep)
        scale = float(getattr(orb, "_view_scale", 1.0) or 1.0) * float(getattr(orb, "_scale", 1.0) or 1.0)
        r = max(30.0, min(self.RADIUS, 96 * scale * 1.12 + 8))
        box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        if self.progress is not None:
            p.setPen(QPen(QColor(255, 255, 255, 28), 3))
            p.drawEllipse(box)
            pen = QPen(QColor(_PAL["cyan"]), 3)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            if self.progress < 0:                           # running, share unknown: a spinning arc
                p.drawArc(box, int(-self._spin * 16), 90 * 16)
            else:
                p.drawArc(box, 90 * 16, -int(360 * 16 * max(0.03, min(1.0, self.progress))))
        if self.muted:
            r2 = r + 7
            box2 = QRectF(c.x() - r2, c.y() - r2, 2 * r2, 2 * r2)
            if self.mute_until:
                left = max(0.0, self.mute_until - time.time())
                total = max(1.0, self.mute_until - (self.mute_start or time.time()))
                pen = QPen(QColor(_PAL["orange"]), 2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawArc(box2, 90 * 16, int(360 * 16 * (left / total)))
            # a small "muted" mark at the bottom of the orb
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(10, 18, 36, 220))
            mark = QPointF(c.x(), c.y() + r + 2)
            p.drawEllipse(mark, 13, 13)
            p.drawPixmap(int(mark.x() - 8), int(mark.y() - 8), _glyph("speaker_off", 16, _PAL["orange"]))


class FlexieUI(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                           Qt.WindowType.WindowStaysOnTopHint |
                           Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(10)

        self.orb = self._make_orb(os.environ.get("FLEXIE_ORB_STYLE", ""))   # classic unless the user picked a style
        self.layout.addWidget(self.orb)
        self.setFixedSize(300, 300)

        # Mail notification badge (red dot + count) overlaid on the orb
        self.mail_badge = QLabel("0", self)
        self.mail_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mail_badge.setFixedSize(26, 26)
        self.mail_badge.setStyleSheet(
            "background:#FF3B30;color:#FFFFFF;border-radius:13px;"
            "font-weight:bold;font-size:11px;border:2px solid #FFFFFF;"
        )
        self.mail_badge.hide()
        self.mail_badge.move(228, 46)
        # status rings over any orb style, the hover card, edge docking and dimming
        self.overlay = _OrbOverlay(self)
        self.overlay.setGeometry(0, 0, 300, 300)
        self.overlay.raise_()
        self._docked = ""                      # "", "left" or "right"
        self._dim = False
        self._build_phases = 0
        self._task_label = ""
        self._pending_approval_id = None

        # Poll unread mail count every 60s to keep the badge fresh
        self.mail_poll_timer = QTimer(self)
        self.mail_poll_timer.timeout.connect(lambda: self._send_udp("MAIL_COUNT"))
        self.mail_poll_timer.start(60000)
        QTimer.singleShot(8000, lambda: self._send_udp("MAIL_COUNT"))
        # Streaming replies: SAY text is revealed word by word, like it is being spoken.
        self._voice_muted = False
        self._typed = ""                 # what the answer area shows for the current reply
        self._pending = []               # words still to reveal
        self._reply_words = 0
        self._last_say = 0.0
        self._type_timer = QTimer(self)
        self._type_timer.timeout.connect(self._type_tick)
        QTimer.singleShot(2500, lambda: self._send_udp("GET_VOICE_MUTE"))
        self._turns: list[dict] = []          # today's commands and replies (popup history)
        self._muted_until = 0.0
        self._mute_clock = QTimer(self)              # live "back in 4:59" countdown on a timed mute
        self._mute_clock.timeout.connect(self._update_mute_countdown)

        self.drag_pos = QPoint()
        self._last_activity = time.time()

        self.udp_sock = QUdpSocket(self)
        # Qt UI keeps the historic port; the web bridge has its own (see utils.udp_auth).
        from utils.udp_auth import DEFAULT_UI_PORT, register_ui_port, unregister_ui_port
        if not self.udp_sock.bind(QHostAddress.SpecialAddress.LocalHost, DEFAULT_UI_PORT):
            logging.error("[ui] cannot bind UDP %s (%s) - state updates will not arrive",
                          DEFAULT_UI_PORT, self.udp_sock.errorString())
        else:
            register_ui_port(DEFAULT_UI_PORT)
            import atexit
            atexit.register(unregister_ui_port, DEFAULT_UI_PORT)
        self.udp_sock.readyRead.connect(self._process_udp)

        self.panel = ControlPopup()
        self._connect_signals()

        # Center on screen
        screen = QApplication.primaryScreen().geometry()
        self.move(screen.center() - self.rect().center())

        self.idle_timer = QTimer(self)
        self.idle_timer.timeout.connect(self._handle_idle)
        self.idle_timer.start(1000)                  # check every second so the orb shrinks soon after Flexie goes quiet

        self.stats_timer = QTimer(self)
        self.stats_timer.timeout.connect(self._update_stats)
        self.stats_timer.start(2000)

        self._setup_tray()

        # Start global hotkey listener
        self.hotkey_thread = HotkeyListener(self)
        self.hotkey_thread.hotkey_signal.connect(self._handle_hotkey)
        self.hotkey_thread.action_signal.connect(self._on_hotkey_action)
        self.hotkey_thread.start()

        self.show()

    def _handle_hotkey(self):
        """Called when Ctrl+F is pressed globally."""
        if self.panel.isVisible():
            self.panel.hide_animated()
        else:
            self.panel.set_minimal_mode(True) # MINIMAL MODE ON HOTKEY
            self.panel.result_area.hide()
            self.panel.result_area.setFixedHeight(0) # Collapse result area
            self._reflow_ui()
            self.panel.show_animated(self.pos() + QPoint(290, -100))
            self.panel.spotlight.setFocus()
        self._set_activity()

    def _connect_signals(self):
        self.panel.wake_btn.clicked.connect(self._wake)
        self.panel.btn_dash.clicked.connect(self._open_dashboard)
        self.panel.btn_mute.clicked.connect(self._toggle_mute)
        self.panel.btn_undo.clicked.connect(lambda: self._run_text("undo"))
        # light / dark popup (remembered), Esc closes, Ctrl+L jumps to the command box
        from PyQt6.QtCore import QSettings
        self._ui_settings = QSettings("Flexie", "Popup")
        self.panel.btn_theme.clicked.connect(self._toggle_popup_theme)
        if str(self._ui_settings.value("theme", "dark")) == "light":
            self.panel.set_theme(True)
            from interface import ui_extras
            ui_extras.set_light(True)
        QShortcut(QKeySequence("Esc"), self.panel, activated=self.panel.hide_animated)
        QShortcut(QKeySequence("Ctrl+L"), self.panel, activated=lambda: (self.panel.spotlight.setFocus(),
                                                                         self.panel.spotlight.selectAll()))
        self.panel.btn_mute.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.panel.btn_mute.customContextMenuRequested.connect(self._mute_menu)      # right-click: timed mute
        self.panel.btn_send.clicked.connect(self._send_spotlight)
        self.panel.layout_changed.connect(self._reflow_ui)
        self.panel.btn_snap.clicked.connect(lambda: self._send_udp("vision_capture"))
        self.panel.btn_clip.clicked.connect(self._scan_clipboard)
        self._setup_extras()
        if hasattr(self.panel, 'btn_keys'):
            self.panel.btn_keys.clicked.connect(self._open_keys_dialog)
        if hasattr(self.panel, 'btn_provider_refresh'):
            self.panel.btn_provider_refresh.clicked.connect(self._refresh_provider_badge)
        if hasattr(self.panel, 'btn_quick_apply'):
            self.panel.btn_quick_apply.clicked.connect(self._apply_quick_switch)
        self.panel.btn_min.clicked.connect(self._toggle_compact)
        self.panel.btn_pin.toggled.connect(self.panel.toggle_pin)
        self.panel.spotlight.returnPressed.connect(self._send_spotlight)
        self.panel.mode_combo.currentTextChanged.connect(self._change_mode)
        self.panel.vol_slider.valueChanged.connect(self._set_volume)
        self.panel.bri_slider.valueChanged.connect(self._set_brightness)

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(self)
        px = _flexie_icon_pixmap(32)
        if px.isNull():
            px = QPixmap(32, 32)
            px.fill(Qt.GlobalColor.transparent)
            p = QPainter(px)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            gradient = QRadialGradient(16, 16, 16)
            gradient.setColorAt(0, QColor("#00D2FF"))
            gradient.setColorAt(1, QColor("#0040FF"))
            p.setBrush(gradient)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(4, 4, 24, 24)
            p.end()
        self.tray.setIcon(QIcon(px))

        menu = QMenu()
        show_action = menu.addAction("Show Controls")
        show_action.triggered.connect(lambda: self.panel.show_animated(self.pos() + QPoint(290, -100)))
        menu.addSeparator()
        menu.addAction("Wake Flexie").triggered.connect(self._wake)
        menu.addAction("Spotlight (Alt+Space)").triggered.connect(lambda: self.spotlight_bar.open())
        menu.addAction("Snip and ask (Ctrl+Alt+S)").triggered.connect(self._start_snip)
        self._sound_action = menu.addAction("Sounds")
        self._sound_action.setCheckable(True)
        self._sound_action.setChecked(self.sounds.enabled)
        self._sound_action.toggled.connect(self._set_sounds)
        menu.addAction("Keyboard shortcuts (F1)").triggered.connect(self._show_shortcuts)
        menu.addSeparator()
        menu.addAction("Exit").triggered.connect(QApplication.quit)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _send_udp(self, msg: str) -> bool:
        """Send a command to the orchestrator on 127.0.0.1:9887.

        FAIL CLOSED: the orchestrator rejects any datagram that is not
        token-signed, so sending it anyway only makes the UI look dead. When the
        auth helper is unavailable we report the failure and send nothing.
        """
        try:
            from utils.udp_auth import pack as _udp_pack
        except Exception as e:
            logging.error("[interface/ui.py:_send_udp] UDP auth unavailable: %s: %s", type(e).__name__, e)
            self._show_link_error("AUTH UNAVAILABLE")
            return False
        try:
            self.udp_sock.writeDatagram(
                _udp_pack(msg).encode('utf-8'),
                QHostAddress.SpecialAddress.LocalHost,
                9887,
            )
            return True
        except Exception as e:
            logging.error("[interface/ui.py:_send_udp] UDP send failed: %s: %s", type(e).__name__, e)
            self._show_link_error("SEND FAILED")
            return False

    def _show_link_error(self, detail: str = ""):
        """Surface a connectivity problem on the panel instead of failing silently."""
        try:
            label = getattr(self.panel, "status_label", None)
            if label is not None:
                label.setText(f"⚠ Can't reach Flexie ({detail.lower()})" if detail else "⚠ Can't reach Flexie")
        except Exception as _e:
            logging.debug("[interface/ui.py:_show_link_error] Swallowed exception: %s: %s", type(_e).__name__, _e)


    def _wake(self):
        self._send_udp("wake up")
        self._set_activity()
        self.orb.set_state("WAKE")
        self.panel.set_state("WAKE")

    def _open_dashboard(self):
        """Open the web dashboard, auto-starting the bridge if it is not running.

        The page MUST be fetched from the bridge's own HTTP server: that is the
        only place where the per-run WebSocket auth token is injected into
        ``web_ui.html``. Opening the file (or the wrong port) yields an
        un-substituted token, so every command typed there is dropped.
        """
        bridge_path = os.path.join(os.path.dirname(__file__), "web_ui_bridge.py")
        # Keep in sync with web_ui_bridge.HTTP_PORT.
        dashboard_url = "http://localhost:8766/"

        def _http_alive() -> bool:
            try:
                import socket
                s = socket.create_connection(("127.0.0.1", 8766), timeout=0.5)
                s.close()
                return True
            except OSError:
                return False

        def _start():
            try:
                if not _http_alive():
                    env = os.environ.copy()
                    if not env.get("FLEXIE_UDP_TOKEN"):
                        # Hand the bridge the same token the orchestrator uses,
                        # otherwise it generates its own and every relayed
                        # command is rejected. See utils/udp_auth.py.
                        try:
                            from utils.udp_auth import get_token
                            env["FLEXIE_UDP_TOKEN"] = get_token()
                        except Exception as _e:
                            logging.error("[interface/ui.py:_open_dashboard] token unavailable: %s: %s",
                                          type(_e).__name__, _e)
                    global _BRIDGE_PROC
                    _BRIDGE_PROC = subprocess.Popen([sys.executable, bridge_path],
                                                    stdout=subprocess.DEVNULL,
                                                    stderr=subprocess.DEVNULL,
                                                    env=env)
                    _register_bridge_cleanup()
                    # Wait up to ~5s for the bridge HTTP server before opening.
                    for _ in range(25):
                        if _http_alive():
                            break
                        time.sleep(0.2)
                webbrowser.open(dashboard_url)
            except Exception as e:
                logging.error("[interface/ui.py:_open_dashboard] %s: %s", type(e).__name__, e)

        threading.Thread(target=_start, daemon=True).start()
        self.panel.btn_dash.setText("  OPENING…")
        QTimer.singleShot(2500, lambda: self.panel.btn_dash.setText("  DASH"))

    def _send_spotlight(self):
        txt = self.panel.spotlight.text().strip()
        if not txt:
            return
        payload = f"DEEP_SEARCH:{txt[1:].strip()}" if txt.startswith("?") else txt
        # Only clear the input when the command actually reached the wire, so a
        # connectivity failure can never silently eat what the user typed.
        if self._send_udp(payload):
            self.panel.spotlight.clear()
            self.orb.set_state("PROCESSING")
            self.panel.set_state("PROCESSING")
            self._set_activity()

    def _refresh_provider_badge(self):
        self.panel.refresh_provider_badge()
        self.panel.set_note("Provider status refreshed")
        QTimer.singleShot(1500, lambda: self.panel.set_state(self.orb.state))

    def _apply_quick_switch(self):
        prov = self.panel.quick_provider_combo.currentText().strip().lower()
        model = self.panel.quick_model_combo.currentText().strip()
        # Active provider
        if prov:
            active_val = prov if prov != "auto (fallback chain)" else "auto"
            if active_val.startswith("auto"):
                active_val = "auto"
            self._send_udp(f"SET_ACTIVE_PROVIDER:{active_val}")
        # Model for that provider
        if prov and prov != "auto" and model and model != "auto":
            self._send_udp(f"SET_MODEL:{prov}:{model}")
        self._send_udp("RELOAD_BRAIN")
        self.panel.set_note(f"Switching to {prov}" + (f" · {model}" if model and model != "auto" else ""))
        QTimer.singleShot(1200, self._refresh_provider_badge)

    def _open_keys_dialog(self):
        dlg = ApiKeysDialog(self)
        dlg.exec()
        # Refresh status after dialog closes
        self.panel.refresh_provider_badge()
        self.panel.set_note("API keys updated")

    def _set_volume(self, val):
        self._send_udp(f"SET_VOLUME:{val}")

    def _show_voice_mute(self, muted, until: float = 0.0):
        """Reflect Flexie's voice state on the MUTE button (set by the button, a voice command or the dashboard)."""
        self._voice_muted = bool(muted)
        self._muted_until = float(until or 0) if muted else 0.0
        b = self.panel.btn_mute
        b.blockSignals(True)
        b.setChecked(self._voice_muted)
        b.blockSignals(False)
        b.setText("  UNMUTE" if muted else "  MUTE")
        b.setIcon(QIcon(_glyph("speaker" if muted else "mic_off", 18, "#FFB3C1" if muted else "#C9A5FF")))
        self.panel.subtitle.setText("Voice off · replies appear here" if muted else "Your AI Automation Assistant")
        if hasattr(self, "overlay"):
            self.overlay.set_mute(self._voice_muted, self._muted_until)
            self._dim = self._voice_muted
            self._apply_opacity(peek=bool(self._docked) and not self.underMouse())
        if self._muted_until:
            self._update_mute_countdown()
            self._mute_clock.start(1000)
        else:
            self._mute_clock.stop()

    def _update_mute_countdown(self):
        left = int(self._muted_until - time.time())
        if left <= 0:
            self._mute_clock.stop()                 # the orchestrator's VOICE_MUTED:0 follows
            return
        h, rem = divmod(left, 3600)
        m, s = divmod(rem, 60)
        clock = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        self.panel.subtitle.setText(f"Voice off · back in {clock}")
        self.panel.btn_mute.setToolTip(f"Voice comes back on in {clock}. Click to unmute now.")

    def _mute_menu(self, pos):
        """Right-click MUTE: timed mutes."""
        menu = QMenu(self.panel)
        menu.setStyleSheet("QMenu { background: #0E1930; color: #EAF1FF; border: 1px solid #1D3153; padding: 4px; }"
                           "QMenu::item { padding: 6px 18px; border-radius: 6px; } QMenu::item:selected { background: #258BFF; }")
        for label, secs in (("Mute for 5 minutes", 300), ("Mute for 15 minutes", 900), ("Mute for 30 minutes", 1800),
                            ("Mute for 1 hour", 3600), ("Mute until I unmute", 0)):
            menu.addAction(label).triggered.connect(lambda _=False, s=secs: self._send_udp(f"VOICE_MUTE:1:{s}" if s else "VOICE_MUTE:1"))
        if self._voice_muted:
            menu.addSeparator()
            menu.addAction("Unmute now").triggered.connect(lambda: self._send_udp("VOICE_MUTE:0"))
        menu.exec(self.panel.btn_mute.mapToGlobal(pos))

    def _toggle_mute(self, checked):
        """MUTE turns Flexie's voice off (replies stream into this panel as text); UNMUTE turns it back on."""
        if self._send_udp(f"VOICE_MUTE:{1 if checked else 0}"):
            self._show_voice_mute(checked)                  # the orchestrator confirms with VOICE_MUTED
        else:
            self._show_voice_mute(not checked)

    # ------------------------------------------------------------------ turns: history, steps, cards, chips, undo
    def _run_text(self, text: str):
        """Send a command as if typed (suggestion chips, card buttons, undo)."""
        if self._send_udp(text):
            self.orb.set_state("PROCESSING")
            self.panel.set_state("PROCESSING")
            self._set_activity()

    # ------------------------------------------------------------------ spotlight, push-to-talk, snip, drop, toasts
    def _setup_extras(self):
        from interface import ui_extras as X
        self.sounds = X.Sounds(enabled=str(self._ui_settings.value("sounds", "1")) == "1")
        self.spotlight_bar = X.SpotlightBar(self._spotlight_items)
        self.spotlight_bar.submitted.connect(self._run_text)
        self.snipper = X.SnipOverlay()
        self.snipper.snipped.connect(self._ask_about_snip)
        self.toasts = X.ToastStack(self._card_action)
        self.ptt_watch = X.PushToTalkWatcher(self._ptt_change)
        self.panel.btn_ptt.pressed.connect(lambda: self._ptt_change(True))
        self.panel.btn_ptt.released.connect(lambda: self._ptt_change(False))
        self.panel.btn_snip.clicked.connect(self._start_snip)
        self.panel.media_cmd.connect(self._run_text)
        self.panel.forget_ctx.connect(lambda label: self._send_udp(f"CTX_FORGET:{label}"))
        QShortcut(QKeySequence("F1"), self.panel, activated=self._show_shortcuts)
        self.setAcceptDrops(True)
        self._code_offered = ""
        self._ptt_on = False
        QTimer.singleShot(3000, lambda: self._send_udp("GET_CONTEXT"))

    def _on_hotkey_action(self, name: str):
        if name == "spotlight":
            if self.spotlight_bar.isVisible():
                self.spotlight_bar.hide()
            else:
                self.spotlight_bar.open()
        elif name == "ptt":
            self.ptt_watch.pressed()
        elif name == "snip":
            self._start_snip()

    def _spotlight_items(self) -> list:
        from interface.ui_extras import COMMANDS
        recent = [t.get("cmd", "") for t in reversed(self._turns) if t.get("cmd")]
        ctx = [f"open {i['label']}" for i in getattr(self.panel.context_chips, "items", []) if i.get("kind") != "url"]
        return recent[:12] + ctx + COMMANDS

    def _ptt_change(self, on: bool):
        if on == self._ptt_on:
            return
        self._ptt_on = on
        if self._send_udp("PTT:start" if on else "PTT:stop") and on:
            self.sounds.play("listen")
            self.orb.set_state("LISTENING")
            self.panel.set_state("LISTENING")
        self.panel.btn_ptt.setIcon(QIcon(_glyph("mic", 18, "#FF5575" if on else ("#334155" if _POPUP_LIGHT else "#C9D6F2"))))
        self._set_activity()

    def _start_snip(self):
        if self.panel.isVisible():
            self.panel.hide_animated()
        self.spotlight_bar.hide()
        QTimer.singleShot(280, self.snipper.start)        # let the popup fade out of the picture

    def _ask_about_snip(self, path: str):
        from PyQt6.QtWidgets import QInputDialog
        q, ok = QInputDialog.getText(None, "Snip and ask", "What do you want to know about this part of the screen?",
                                     text="Explain this")
        if ok:
            import json as _json
            self._send_udp("SNIP_ASK:" + _json.dumps({"path": path, "question": q.strip() or "Explain this"}))
            self.orb.set_state("PROCESSING")
            self.panel.set_state("PROCESSING")

    def dragEnterEvent(self, event):  # noqa: N802 - a file dragged over the orb
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(u.isLocalFile() for u in urls):
            event.acceptProposedAction()
            self.orb.set_state("WAKE")
        else:
            event.ignore()

    def dragLeaveEvent(self, event):  # noqa: N802
        self.orb.set_state("IDLE")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):  # noqa: N802
        from core.ui_actions import actions_for
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if not paths:
            return
        event.acceptProposedAction()
        path = paths[0]
        menu = QMenu(self)
        menu.setStyleSheet("QMenu { background: #0D1A30; color: #DDE8FF; border: 1px solid #23406B; padding: 4px; }"
                           "QMenu::item { padding: 6px 18px; border-radius: 6px; } QMenu::item:selected { background: #17345E; }")
        title = menu.addAction(os.path.basename(path.rstrip("\\/"))[:40] + (f"  (+{len(paths) - 1} more: first one only)" if len(paths) > 1 else ""))
        title.setEnabled(False)
        menu.addSeparator()
        for act, label in actions_for(path):
            menu.addAction(label).triggered.connect(lambda _=False, a=act: self._file_action(path, a))
        menu.exec(self.mapToGlobal(event.position().toPoint()))
        self.orb.set_state("IDLE")

    def _file_action(self, path: str, action: str):
        import json as _json
        query = ""
        if action == "search":
            from PyQt6.QtWidgets import QInputDialog
            query, ok = QInputDialog.getText(None, "Search inside", f"What should I look for in {os.path.basename(path)}?")
            if not ok or not query.strip():
                return
        if self._send_udp("FILE_ACT:" + _json.dumps({"path": path, "action": action, "query": query.strip()})):
            self.orb.set_state("PROCESSING")
            self.panel.set_state("PROCESSING")

    def _set_sounds(self, on: bool):
        self.sounds.enabled = bool(on)
        self._ui_settings.setValue("sounds", "1" if on else "0")
        if on:
            self.sounds.play("done")

    def _show_shortcuts(self):
        from interface.ui_extras import ShortcutsSheet
        sheet = ShortcutsSheet(None)
        screen = QApplication.primaryScreen().availableGeometry()
        sheet.adjustSize()
        sheet.move(screen.center() - sheet.rect().center())
        sheet.exec()

    def _offer_code(self, reply: str):
        """Code in a finished reply: a card per block with Copy / Save / Run (Run: Python only, after a check)."""
        from interface.ui_extras import code_blocks, runnable
        if not reply or reply == self._code_offered:
            return
        self._code_offered = reply
        for lang, code in code_blocks(reply):
            acts = [{"label": "Copy", "copy": code}, {"label": "Save", "save": code, "lang": lang}]
            if runnable(lang, code):
                acts.append({"label": "Run", "run": code})
            self.panel.add_card({"title": f"Code ({lang or 'text'}, {len(code.splitlines())} lines)", "icon": "⌨",
                                 "code": code, "actions": acts}, self._card_action)
        self._reflow_ui()

    def _code_action(self, act: dict) -> bool:
        from interface import ui_extras as X
        if "copy" in act:
            QApplication.clipboard().setText(str(act["copy"]))
            self.panel.set_note("Copied to the clipboard.")
            return True
        if "save" in act:
            from PyQt6.QtWidgets import QFileDialog
            default = X.save_snippet(str(act.get("lang", "")), str(act["save"]))
            path, _ = QFileDialog.getSaveFileName(None, "Save code", default)
            if path and os.path.abspath(path) != os.path.abspath(default):
                try:
                    os.replace(default, path)
                except OSError as e:
                    self.panel.set_note(f"Couldn't save there: {e}")
                    return True
            elif not path:
                try:
                    os.remove(default)
                except OSError:
                    pass
                return True
            self.panel.set_note(f"Saved {os.path.basename(path)}.")
            return True
        if "run" in act:
            from PyQt6.QtWidgets import QMessageBox
            code = str(act["run"])
            risks = X.code_risk(code)
            text = "Run this Python code on your PC in a new window?"
            if risks:
                text += "\n\nCareful, this code " + ", ".join(risks) + "."
            preview = "\n".join(code.splitlines()[:12])
            box = QMessageBox(QMessageBox.Icon.Warning if risks else QMessageBox.Icon.Question, "Run code", text)
            box.setDetailedText(code)
            box.setInformativeText(preview[:600])
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.setDefaultButton(QMessageBox.StandardButton.No)
            if box.exec() == QMessageBox.StandardButton.Yes:
                try:
                    path = X.run_python_snippet(code)
                    self.panel.set_note(f"Running {os.path.basename(path)} in a new window.")
                except OSError as e:
                    self.panel.set_note(f"Couldn't run it: {e}")
            return True
        return False

    def _card_action(self, act: dict):
        if self._code_action(act):
            return
        if act.get("open"):
            path = str(act["open"])
            if os.path.exists(path):
                try:
                    os.startfile(path)                       # a file or folder Flexie itself just made
                except OSError as e:
                    self.panel.set_note(f"Couldn't open it: {e}")
            else:
                self.panel.set_note("That file isn't there any more.")
        elif act.get("udp"):
            self._send_udp(str(act["udp"]))
        elif act.get("cmd"):
            self._run_text(str(act["cmd"]))

    def _show_turn(self, turn: dict):
        """History row clicked: show that reply again."""
        self.panel.result_area.setMarkdown(turn.get("reply") or "_(no reply)_")
        self.panel.result_area.show()
        self._typed, self._pending = turn.get("reply") or "", []
        self._reflow_ui()

    def _on_turn_event(self, tag: str, val: str):
        import json as _json
        if tag == "PARTIAL":
            text = val.strip()
            self.panel.set_heard("" if text.lower().startswith("listening") else text.rstrip("."))
            return
        if tag == "LEVEL":
            try:
                self.panel.status_orb.set_level(float(val))
            except ValueError:
                pass
            return
        try:
            data = _json.loads(val)
        except ValueError:
            return
        if tag == "TURN" and data.get("phase") == "start":
            self.panel.clear_turn()
            turn = {"id": data.get("id"), "cmd": data.get("cmd", ""), "reply": "", "ok": None, "ms": None,
                    "time": time.strftime("%H:%M")}
            self._turns.append(turn)
            del self._turns[:-40]
            self.panel.add_history(turn, self._show_turn)
        elif tag == "TURN":
            turn = next((t for t in reversed(self._turns) if t.get("id") == data.get("id")), None)
            if turn is not None:
                turn["ok"], turn["ms"] = bool(data.get("ok")), data.get("ms")
                ControlPopup.update_history(turn)
                if not turn["ok"]:
                    self.sounds.play("error")
                elif (turn["ms"] or 0) >= 4000:
                    self.sounds.play("done")          # only long jobs chime; quick answers stay quiet
            self.panel.set_heard("")
        elif tag == "STEP":
            self.panel.add_step(int(data.get("n", 0)), data.get("label", ""), data.get("status", ""))
        elif tag == "CARD":
            self.panel.add_card(data, self._card_action)
            if not self.panel.isVisible() and data.get("kind") in ("build", "coding_agent", "reminder", "snip"):
                self.toasts.show(f"{data.get('icon') or ''} {data.get('title') or 'Flexie'}".strip(), data.get("body") or "",
                                 [a for a in (data.get("actions") or []) if isinstance(a, dict) and a.get("label")])
                self.sounds.play("note")
        elif tag == "SUGGEST":
            self.panel.set_suggestions(data.get("items") or [], self._run_text)
        elif tag == "UNDO":
            self.panel.show_undo(data.get("label", ""))
        self._reflow_ui()

    # ------------------------------------------------------------------ streaming replies
    def _show_reply(self, text: str):
        """Reveal a reply word by word. Sentences that arrive close together continue the same reply."""
        now = time.time()
        continuing = bool(self._pending) or (now - self._last_say < 3.0 and self._typed)
        if not continuing:
            self._typed, self._reply_words = "", 0
            self.panel.result_area.clear()
        elif self._typed and not self._typed.endswith(("\n", " ")):
            self._pending.append(" ")
        self._pending.extend(re.findall(r"\S+\s*|\s+", text or ""))
        self._last_say = now
        self.panel.result_area.show()
        if self._voice_muted and not self.panel.isVisible():
            # voice is off, so the answer has to be seen: open the compact panel next to the orb
            self.panel.set_minimal_mode(True)
            self.panel.show_animated(self.pos() + QPoint(290, -100))
        self.orb.set_state("SPEAKING")
        self.panel.set_state("SPEAKING")
        if not self._type_timer.isActive():
            self._type_tick()
            self._type_timer.start(self._type_interval())

    def _type_interval(self) -> int:
        """Muted: a quick reading pace. Speaking: roughly the voice's pace for the first sentences, then faster
        (only about 300 characters are spoken; the rest is text only)."""
        if self._voice_muted:
            return 70
        return 300 if self._reply_words < 45 else 45

    def _type_tick(self):
        if not self._pending:
            self._type_timer.stop()
            self.panel.result_area.setMarkdown(self._typed)
            if "```" in self._typed:
                self._offer_code(self._typed)
            self._reflow_ui()
            self._last_say = time.time()
            QTimer.singleShot(1500, lambda: None if self._pending else (self.orb.set_state("IDLE"),
                                                                        self.panel.set_state("IDLE")))
            return
        take = 1 + len(self._pending) // 80             # a very long answer catches up instead of crawling
        for _ in range(min(take, len(self._pending))):
            word = self._pending.pop(0)
            self._typed += word
            if word.strip():
                self._reply_words += 1
        area = self.panel.result_area
        area.setMarkdown(_close_open_marks(self._typed) + " ▍")
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        if self._reply_words % 6 == 0 or len(self._typed) < 40:
            self._reflow_ui()
        self._type_timer.setInterval(self._type_interval())
        self._set_activity()

    def _toggle_popup_theme(self):
        light = not globals().get("_POPUP_LIGHT", False)
        from interface import ui_extras
        ui_extras.set_light(light)                    # Spotlight, notifications and the shortcuts sheet follow
        self.panel.set_theme(light)
        self.panel.refresh_provider_badge()
        self._ui_settings.setValue("theme", "light" if light else "dark")

    def _toggle_compact(self):
        self.panel.set_minimal_mode(not self.panel._minimal)
        self._reflow_ui()

    def _set_brightness(self, val):
        self._send_udp(f"SET_BRIGHTNESS:{val}")

    def _apply_mode_visuals(self, mode):
        """Visual-only update (no UDP) — shared by local and remote mode changes."""
        mode_key = mode.lower().strip()
        self.orb.mode = mode_key
        cfg = FlexieConfig.MODES.get(mode_key, FlexieConfig.MODES["professional"])
        accent = cfg["accent"]
        secondary = cfg.get("secondary", accent)
        try:
            self.panel.apply_accent(accent, secondary)       # panel edge + Wake button follow the mode
        except Exception as _e:
            logging.debug("[interface/ui.py:apply_accent] Swallowed exception: %s: %s", type(_e).__name__, _e)
        try:
            if self.orb.state in ("IDLE","SLEEP","MINIMIZED"):
                self.orb._accent_from = self.orb._accent_to
                self.orb._secondary_from = self.orb._secondary_to
                self.orb._accent_to = QColor(accent)
                self.orb._secondary_to = QColor(secondary)
                self.orb.color_anim.stop()
                self.orb._color_blend = 0.0
                self.orb.color_anim.start()
        except Exception as _e:
            logging.debug("[interface/ui.py:1842] Swallowed exception: %s: %s", type(_e).__name__, _e)
        self.orb.set_state(self.orb.state)
        try:
            self.panel.refresh_provider_badge()
        except Exception as _e:
            logging.debug("[interface/ui.py:1845] Swallowed exception: %s: %s", type(_e).__name__, _e)

    @staticmethod
    def _make_orb(style):
        """Build the orb for a style name. Unknown names and import errors fall back to the classic orb."""
        style = (style or "").strip().lower()
        if style and style != "classic":
            try:
                if style in ("v2", "hud"):
                    from interface.orb_v2 import HudFlexieOrb
                    return HudFlexieOrb()
                from interface.orb_variants import STYLES, VariantOrb
                if style in STYLES:
                    return VariantOrb(style)
            except Exception as _e:
                logging.warning("orb style %r unavailable, using the classic orb: %s", style, _e)
        return EnhancedFlexieOrb()

    def _swap_orb(self, style):
        """Change the floating orb's style while Flexie is running (no restart)."""
        new = self._make_orb(style)
        old = self.orb
        new.mode = old.mode
        self.layout.replaceWidget(old, new)
        old.timer.stop()
        old.hide()
        old.deleteLater()
        self.orb = new
        new.show()
        self._apply_mode_visuals(new.mode)
        new._view_scale = old._view_scale
        new._eye_openness = old._eye_openness
        new.set_state(old.state)

    def _change_mode(self, mode, send_udp=True):
        self._apply_mode_visuals(mode)
        self.panel.set_note(f"{mode.strip().capitalize()} mode on")
        if send_udp:
            self._send_udp(f"mode:{mode}")

    def set_mail_badge(self, count):
        """Show/hide the red mail badge on the orb with the unread count."""
        try:
            n = int(count)
        except (ValueError, TypeError):
            n = 0
        # Hidden by default; set FLEXIE_ORB_MAIL_BADGE=1 to show the unread count on the orb.
        if n > 0 and os.environ.get("FLEXIE_ORB_MAIL_BADGE") == "1":
            self.mail_badge.setText(str(n if n < 100 else "99+"))
            self.mail_badge.show()
            self.mail_badge.raise_()
        else:
            self.mail_badge.hide()

    def _close_approval_popup(self, outcome: str = ""):
        """Close the approval card without sending anything back (voice or another screen already answered)."""
        dlg = getattr(self, "_approval_dialog", None)
        self._approval_dialog = None
        self._pending_approval_id = None
        FlexieUI._drop_approval_card(self)
        if dlg is not None:
            try:
                dlg._answered = True
                dlg.close()
                dlg.deleteLater()
            except Exception as _e:  # noqa: BLE001
                logging.debug("[ui:approval close] %s", _e)

    def _drop_approval_card(self):
        card = getattr(self, "_approval_card", None)
        self._approval_card = None
        if card is not None:
            try:
                card.deleteLater()
            except RuntimeError:
                pass

    def _show_approval_popup(self, value):
        """Non-blocking approval card. A voice 'yes' or 'cancel' closes it (APPROVAL_RESOLVED); buttons still work."""
        try:
            import json
            data = json.loads(value)
            action = data.get("action", value)
            req_id = data.get("id")
        except Exception:
            action = str(value)
            req_id = None
        self._close_approval_popup()
        self._pending_approval_id = req_id
        dlg = QDialog(None)                               # top-level: the HUD collapsing its panel never closes it
        dlg._answered = False
        dlg.setWindowTitle("Flexie needs your OK")
        dlg.setModal(False)
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dlg.setMinimumWidth(380)
        dlg.setStyleSheet(
            "QDialog { background: #12161F; border: 1px solid #2B3550; border-radius: 14px; }"
            "QLabel#Head { color: #FFB020; font-size: 12px; font-weight: 700; letter-spacing: 2px; }"
            "QLabel#Action { color: #F2F5FA; font-size: 15px; font-weight: 600; padding: 10px 12px; "
            "background: #1B2130; border-radius: 10px; }"
            "QLabel#Hint { color: #8A94AA; font-size: 11px; }"
            "QPushButton { border: none; border-radius: 10px; padding: 11px 18px; font-size: 13px; font-weight: 700; }"
            "QPushButton#Approve { background: #1FBF75; color: #06210F; }"
            "QPushButton#Approve:hover { background: #2BD98A; }"
            "QPushButton#Reject { background: #2A2F3D; color: #FF6B6B; border: 1px solid #5A2E34; }"
            "QPushButton#Reject:hover { background: #3A2428; }"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        head = QLabel("PERMISSION NEEDED")
        head.setObjectName("Head")
        act = QLabel(str(action))
        act.setObjectName("Action")
        act.setWordWrap(True)
        hint = QLabel("Say \"yes\" or \"cancel\", or tap a button.")
        hint.setObjectName("Hint")
        row = QHBoxLayout()
        row.setSpacing(10)
        reject = QPushButton("Cancel")
        reject.setObjectName("Reject")
        approve = QPushButton("Approve")
        approve.setObjectName("Approve")
        row.addWidget(reject)
        row.addWidget(approve)
        lay.addWidget(head)
        lay.addWidget(act)
        lay.addWidget(hint)
        lay.addLayout(row)

        def _answer(ok: bool):
            if dlg._answered:
                return
            dlg._answered = True
            if ok:
                self._send_udp(f"APPROVE:{req_id}" if req_id else "APPROVE")
            else:
                self._send_udp(f"REJECT:{req_id}" if req_id else "CANCEL")
            self._approval_dialog = None
            FlexieUI._drop_approval_card(self)
            dlg.close()
            dlg.deleteLater()

        approve.clicked.connect(lambda: _answer(True))
        reject.clicked.connect(lambda: _answer(False))
        # closing with the X counts as "cancel" unless something else already answered
        dlg.rejected.connect(lambda: _answer(False))
        self._approval_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        panel = getattr(self, "panel", None)
        if panel is not None:                     # the same question inside the popup, answerable there too
            try:
                if not panel.isVisible():
                    panel.set_minimal_mode(True)
                    panel.show_animated(self.pos() + QPoint(290, -100))
                self._approval_card = panel.add_card(
                    {"kind": "approval", "icon": "⚠", "title": "Flexie needs your OK", "body": str(action),
                     "actions": [{"label": "Approve", "ok": True}, {"label": "Cancel", "ok": False}]},
                    lambda act: _answer(bool(act.get("ok"))))
                self._reflow_ui()
            except Exception as _e:  # noqa: BLE001 - the dialog above still works
                logging.debug("[ui:approval card] %s", _e)

    def _process_udp(self):
        """Drain pending datagrams. Each one is verified (signed with the per-run
        token, or unsigned only when FLEXIE_ALLOW_UNSIGNED_UI=1) and handled in
        isolation: one bad datagram never aborts the batch."""
        from utils.udp_auth import decode_ui_datagram
        while self.udp_sock.hasPendingDatagrams():
            data, _, _ = self.udp_sock.readDatagram(65535)
            if not data:
                continue
            msg = decode_ui_datagram(bytes(data))
            if msg is None:
                continue  # unauthenticated / forged: ignore
            try:
                self._handle_ui_message(msg)
            except Exception as _e:
                logging.debug("[ui] bad UI datagram ignored: %s: %s", type(_e).__name__, _e)

    def _handle_ui_message(self, msg: str):
        if True:
            if ":" in msg:
                tag, val = msg.split(":", 1)
                if tag == "STATE":
                    self.orb.set_state(val)
                    self.panel.set_state(val)
                    self._dim = self._voice_muted or val.strip().upper() in ("SLEEP", "MINIMIZED")
                    self._apply_opacity(peek=bool(self._docked) and not self.underMouse())
                elif tag == "MODE":
                    try:
                        self.panel.mode_combo.blockSignals(True)
                    except Exception as _e:
                        logging.debug("[interface/ui.py:1869] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    self.panel.mode_combo.setCurrentText(val.capitalize())
                    try:
                        self.panel.mode_combo.blockSignals(False)
                    except Exception as _e:
                        logging.debug("[interface/ui.py:1872] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    try:
                        self._apply_mode_visuals(val)
                    except Exception as _e:
                        logging.debug("[interface/ui.py:1874] Swallowed exception: %s: %s", type(_e).__name__, _e)
                    self.panel.set_note(f"{val.strip().capitalize()} mode on")
                elif tag == "ORB_STYLE":
                    try:
                        self._swap_orb(val.strip())
                    except Exception as _e:
                        logging.warning("could not switch orb style: %s: %s", type(_e).__name__, _e)
                elif tag == "QUIT":
                    QApplication.quit()
                elif tag == "APPROVAL_REQUEST":
                    self._show_approval_popup(val)
                elif tag == "APPROVAL_RESOLVED":
                    self._close_approval_popup(val)
                    self.panel.set_note(f"Request {val.strip().lower() or 'answered'}")
                elif tag == "MAIL_COUNT":
                    self.set_mail_badge(val.strip())
                elif tag == "MAIL_INBOX":
                    try:
                        import ast
                        _items = ast.literal_eval(val)
                        if isinstance(_items, list):
                            self.set_mail_badge(len(_items))
                    except Exception as _e:
                        logging.debug("[ui:mail_inbox] %s", _e)
                elif tag == "SAY":
                    self._show_reply(val)              # streamed word by word (markdown kept)
                    if self._turns and self._turns[-1].get("ok") is None:
                        t = self._turns[-1]
                        t["reply"] = (t.get("reply", "") + " " + val).strip()
                        ControlPopup.update_history(t)
                    self._set_activity()
                elif tag in ("TURN", "STEP", "CARD", "SUGGEST", "UNDO", "PARTIAL", "LEVEL"):
                    self._on_turn_event(tag, val)
                elif tag in ("CONTEXT", "MEDIA"):
                    import json as _json
                    try:
                        data = _json.loads(val)
                    except ValueError:
                        data = None
                    if tag == "CONTEXT" and isinstance(data, list):
                        self.panel.context_chips.set_items(data)
                    elif tag == "MEDIA" and isinstance(data, dict):
                        self.panel.media_bar.set_media(str(data.get("title", "")), str(data.get("state", "stopped")))
                    self._reflow_ui()
                elif tag.startswith("JOB_") or tag == "CODING_AGENT":
                    self._orb_event(tag, val)
                elif tag == "VOICE_MUTED":                     # "0", "1" or "1:<epoch the voice comes back>"
                    flag, _, until = val.strip().partition(":")
                    try:
                        until_ts = float(until) if until else 0.0
                    except ValueError:
                        until_ts = 0.0
                    self._show_voice_mute(flag == "1", until_ts)

    def _reflow_ui(self):
        """Forces the glass container to recalculate its dimensions based on content."""
        if not self.panel:
            return

        # 1. Adjust the result area to its document content (adaptive width AND height)
        if self.panel.result_area.isVisible():
            doc = self.panel.result_area.document()
            # Calculate required height and ideal width
            doc.setTextWidth(550) # Max internal text width
            ideal_w = int(doc.idealWidth()) + 50
            self.panel.result_area.setMinimumWidth(min(600, max(300, ideal_w)))
            # Measure the height at the width the text will REALLY wrap at (the visible viewport, not a fixed 550):
            # at a narrower width the text needs more lines, and a height computed for 550 left only one line visible.
            real_w = self.panel.result_area.viewport().width()
            doc.setTextWidth(real_w if real_w > 100 else min(550, ideal_w))
            h = int(doc.size().height()) + 40            # + padding (15 top and bottom) + border

            self.panel.result_area.setFixedHeight(min(500, max(80, h)))
            self.panel.result_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.panel.result_area.setFixedHeight(0)

        # 2. Reflow standard widgets (the scrolling body first: it caps the height at the screen)
        self.panel.fit_to_content()
        self.panel.container.adjustSize()
        hint = self.panel.container.sizeHint()
        body_w = 0
        if hasattr(self.panel, "body"):
            cm = self.panel.container.layout().contentsMargins()
            body_w = (max(self.panel.body.sizeHint().width(), self.panel.body.minimumSizeHint().width())
                      + cm.left() + cm.right() + 16)                 # + scrollbar room

        # 3. Smooth resize the panel horizontally and vertically
        m = self.panel.main_layout.contentsMargins()
        self.panel.setFixedHeight(hint.height() + m.top() + m.bottom())
        self.panel.setFixedWidth(max(460, max(hint.width(), body_w) + m.left() + m.right()))
        if not getattr(self, "_reflow_again", False):     # the width only settles after the resize above: measure once more
            self._reflow_again = True
            QTimer.singleShot(120, lambda: (self._reflow_ui(), setattr(self, "_reflow_again", False)))

    def _update_stats(self):
        if self.panel.isVisible():
            try:
                cpu = psutil.cpu_percent()
                ram = psutil.virtual_memory().percent
                _b = psutil.sensors_battery()
                batt = _b.percent if _b else None          # desktop PCs have no battery

                self.panel.set_metric("cpu", cpu)
                self.panel.set_metric("ram", ram)
                self.panel.set_metric("batt", batt)
                # Provider badge is refreshed on show / settings change, not polled.
            except Exception as _e:
                logging.debug("[interface/ui.py:1937] Swallowed exception: %s: %s", type(_e).__name__, _e)

    def _scan_clipboard(self):
        """Action for the CLIP button."""
        clipboard = QApplication.clipboard()
        text = clipboard.text()
        if text:
            # Show in spotlight for user to see, then trigger
            self.panel.result_area.hide()
            self.panel.result_area.setFixedHeight(0)
            self._reflow_ui()
            self.panel.spotlight.setText(text)
            self._send_spotlight()
        else:
            self.panel.set_note("Clipboard is empty")

    ORB_SHRINK_AFTER = 4.0          # seconds of quiet before the orb goes back to its small size

    def _set_activity(self):
        """Something happened. Only Flexie's own states (listening / thinking / speaking) make the orb big:
        moving or hovering it with the mouse leaves it small, so it never covers the screen."""
        self._last_activity = time.time()

    def _handle_idle(self):
        if self.orb.state in ("LISTENING", "PROCESSING", "THINKING", "SPEAKING", "WAKE", "MINIMIZED"):
            return
        if time.time() - self._last_activity > self.ORB_SHRINK_AFTER:
            self.orb.set_state("MINIMIZED")          # small orb; the popup's status text is left as it is

    def mousePressEvent(self, event):
        self._set_activity()
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.pos()
        elif event.button() == Qt.MouseButton.RightButton:
            if self.panel.isVisible():
                self.panel.hide_animated()
            else:
                self.panel.set_minimal_mode(False) # FULL MODE ON ORB CLICK
                self.panel.show_animated(self.pos() + QPoint(290, -100))
                self._reflow_ui()
        event.accept()

    def mouseMoveEvent(self, event):
        self._set_activity()
        if event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_pos)
            if self.panel.isVisible():
                self.panel.move(self.pos() + QPoint(290, -100))
        event.accept()

    def enterEvent(self, event):
        if self._docked:
            self._slide_docked(out=True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._docked:
            QTimer.singleShot(700, lambda: self._slide_docked(out=False) if not self.underMouse() else None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._check_dock()
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------ orb: docking, dimming
    def _check_dock(self):
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        centre = self.x() + self.width() // 2
        if centre < area.left() + 60:
            self._docked = "left"
        elif centre > area.right() - 60:
            self._docked = "right"
        else:
            self._docked = ""
            self._apply_opacity()
            return
        self._slide_docked(out=False)

    def _slide_docked(self, out: bool):
        """Docked: the orb tucks behind the screen edge with a slice showing; hover slides it out."""
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen is None or not self._docked:
            return
        area = screen.availableGeometry()
        y = min(max(area.top(), self.y()), area.bottom() - self.height())
        if self._docked == "left":
            x = area.left() - (0 if out else 210)
        else:
            x = area.right() - self.width() + (0 if out else 210)
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(220)
        anim.setEndValue(QPoint(x, y))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._dock_anim = anim
        self._apply_opacity(peek=not out)

    def _apply_opacity(self, peek: bool = False):
        level = 1.0
        if self._dim:
            level = 0.55                            # muted or asleep: the orb fades back
        if peek:
            level = min(level, 0.8)
        self.setWindowOpacity(level)

    def _orb_event(self, tag: str, val: str):
        """Build / coding-agent progress for the ring; mute and sleep for dimming."""
        import ast
        try:
            data = ast.literal_eval(val) if val.strip().startswith("{") else {}
        except (ValueError, SyntaxError):
            data = {}
        if tag == "JOB_STARTED":
            self._build_phases = 0
            self._task_label = f"Building {data.get('title', 'a project')}"
            self.overlay.set_progress(0.03)
        elif tag == "JOB_PHASE_DONE":
            self._build_phases += 1
            self.overlay.set_progress(min(0.97, self._build_phases / 5.0))
        elif tag in ("JOB_DONE", "JOB_FAILED", "JOB_CANCELLED", "JOB_PAUSED"):
            self._task_label = ""
            self.overlay.set_progress(None)
        elif tag == "CODING_AGENT":
            if str(data.get("status")) in ("running", "starting", "needs_input"):
                self._task_label = f"{data.get('agent', 'Coding agent')}: {data.get('title') or data.get('task', '')}"[:80]
                self.overlay.set_progress(-1)
            else:
                self._task_label = ""
                self.overlay.set_progress(None)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Segoe UI", 9))
    _ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "flexie.ico")
    if os.path.isfile(_ico):
        app.setWindowIcon(QIcon(_ico))            # every Flexie window and dialog shows the logo
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Flexie.Assistant")   # own taskbar icon, not Python's
        except (AttributeError, OSError):
            pass
    ui = FlexieUI()
    sys.exit(app.exec())
