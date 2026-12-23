import io
import json
import math
import random
import re
import sys
import threading
import time
import wave
import winsound
from pathlib import Path

import sounddevice as sd
import win32com.client
import win32con
import win32gui
from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from nyx_agent import (
    PROVIDERS,
    NyxAgent,
    CONFIG_PATH,
    get_provider_key,
    load_config,
    test_provider_connection,
)
from wake_listener import WakeWordListener

APP_DIR = Path(__file__).resolve().parent
ASSET_CAT = APP_DIR / "assets" / "nyx.png"
ASSET_BODY = APP_DIR / "assets" / "nyx_body.png"
ASSET_TAIL = APP_DIR / "assets" / "nyx_tail.png"


class AgentWorker(QThread):
    """Runs a NyxAgent turn in a background thread with UI confirmation support."""

    finished_signal = pyqtSignal(bool, str)
    confirm_requested = pyqtSignal(str, str)
    status_changed = pyqtSignal(str)

    def __init__(self, agent: NyxAgent, prompt: str = "", audio_bytes: bytes | None = None):
        super().__init__()
        self.agent = agent
        self.prompt = prompt
        self.audio_bytes = audio_bytes
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self.cancel_event = threading.Event()

    def request_cancel(self):
        self.cancel_event.set()
        self.resolve_confirm(False)

    def request_confirm(self, title: str, details: str) -> bool:
        if self.cancel_event.is_set():
            return False
        self._confirm_event.clear()
        self.confirm_requested.emit(title, details)
        self._confirm_event.wait()
        return self._confirm_result and not self.cancel_event.is_set()

    def resolve_confirm(self, approved: bool):
        self._confirm_result = approved
        self._confirm_event.set()

    def run(self):
        try:
            self.agent.confirm_fn = self.request_confirm
            self.agent.status_fn = self.status_changed.emit
            reply = self.agent.chat(
                self.prompt,
                cancel_check=self.cancel_event.is_set,
                audio_bytes=self.audio_bytes,
            )
            self.finished_signal.emit(True, reply)
        except Exception as exc:
            self.finished_signal.emit(False, f"Error: {exc}")


class MessageBubble(QWidget):
    """Left/right aligned chat bubble matching the sleek Kuro aesthetic."""

    def __init__(self, text: str, is_user: bool):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        bubble = QFrame()
        b_layout = QVBoxLayout(bubble)
        b_layout.setContentsMargins(13, 9, 13, 9)
        b_layout.setSpacing(0)

        if is_user:
            bubble.setStyleSheet(
                """
                QFrame {
                    background-color: #a3e635;
                    border: none;
                    border-top-left-radius: 15px;
                    border-top-right-radius: 15px;
                    border-bottom-left-radius: 15px;
                    border-bottom-right-radius: 4px;
                }
                """
            )
            txt_color = "#111315"
            row.addStretch()
            row.addWidget(bubble)
        else:
            bubble.setStyleSheet(
                """
                QFrame {
                    background-color: #1e2024;
                    border: 1px solid #2a2d33;
                    border-top-left-radius: 15px;
                    border-top-right-radius: 15px;
                    border-bottom-right-radius: 15px;
                    border-bottom-left-radius: 4px;
                }
                """
            )
            txt_color = "#f3f4f6"
            row.addWidget(bubble)
            row.addStretch()

        bubble.setMaximumWidth(272)
        msg_lbl = QLabel(text)
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        msg_lbl.setStyleSheet(
            f"color: {txt_color}; font-size: 12.5px; border: none; background: transparent;"
        )
        b_layout.addWidget(msg_lbl)


class TypingBubble(QWidget):
    """Animated 3-dot lime-green typing indicator pill."""

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)

        pill = QFrame()
        pill.setStyleSheet(
            """
            QFrame {
                background-color: #1e2024;
                border: 1px solid #2a2d33;
                border-radius: 14px;
            }
            """
        )
        p_layout = QHBoxLayout(pill)
        p_layout.setContentsMargins(14, 10, 14, 10)
        p_layout.setSpacing(6)

        self.dots: list[QLabel] = []
        for _ in range(3):
            d = QLabel("●")
            d.setStyleSheet(
                "color: #a3e635; font-size: 9px; border: none; background: transparent;"
            )
            p_layout.addWidget(d)
            self.dots.append(d)

        row.addWidget(pill)
        row.addStretch()

        self._step = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event):
        self._timer.start(260)
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self):
        colors = ["#a3e635", "#65a30d", "#3f6212"]
        for idx, d in enumerate(self.dots):
            c = colors[(idx - self._step) % 3]
            d.setStyleSheet(
                f"color: {c}; font-size: 9px; border: none; background: transparent;"
            )
        self._step = (self._step + 1) % 3


class HistoryLineEdit(QLineEdit):
    """QLineEdit supporting Up/Down arrow history navigation like a terminal."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._history: list[str] = []
        self._hist_idx: int = 0
        self._draft: str = ""

    def record(self, text: str):
        if text and (not self._history or self._history[-1] != text):
            self._history.append(text)
        self._hist_idx = len(self._history)
        self._draft = ""

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Up and self._history:
            if self._hist_idx == len(self._history):
                self._draft = self.text()
            if self._hist_idx > 0:
                self._hist_idx -= 1
                self.setText(self._history[self._hist_idx])
                self.setCursorPosition(len(self.text()))
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down and self._history:
            if self._hist_idx < len(self._history) - 1:
                self._hist_idx += 1
                self.setText(self._history[self._hist_idx])
                self.setCursorPosition(len(self.text()))
            elif self._hist_idx == len(self._history) - 1:
                self._hist_idx = len(self._history)
                self.setText(self._draft)
                self.setCursorPosition(len(self.text()))
            event.accept()
            return
        super().keyPressEvent(event)


class RadialButton(QPushButton):
    """Circular dark glass button in the radial arc menu."""

    hovered_changed = pyqtSignal(str, bool)

    def __init__(self, icon_text: str, label: str, danger: bool = False):
        super().__init__(icon_text)
        self.label_text = label
        self.danger = danger
        self.setFixedSize(42, 42)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_style(False)

    def _apply_style(self, hovered: bool):
        if hovered:
            icon_color = "#f87171" if self.danger else "#a3e635"
            border_color = "#a3e635"
            bg = "#20242a"
        else:
            icon_color = "#d1d5db"
            border_color = "#3b4232"
            bg = "#17191d"
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {bg};
                color: {icon_color};
                border: 1.5px solid {border_color};
                border-radius: 21px;
                font-size: 16px;
            }}
            """
        )

    def enterEvent(self, event):
        self._apply_style(True)
        self.hovered_changed.emit(self.label_text, True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._apply_style(False)
        self.hovered_changed.emit(self.label_text, False)
        super().leaveEvent(event)


class RadialMenuOverlay(QWidget):
    """5-button radial arc menu floating around Nyx (CHAT, TALK, FOCUS, SETTINGS, QUIT)."""

    action_triggered = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(260, 150)

        self.pill = QLabel("", self)
        self.pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pill.setStyleSheet(
            """
            QLabel {
                background-color: #17191d;
                color: #a3e635;
                border: 1px solid #353b30;
                border-radius: 11px;
                padding: 3px 11px;
                font-size: 10px;
                font-weight: 800;
                letter-spacing: 2px;
            }
            """
        )
        self.pill.hide()

        items = [
            ("💬", "CHAT", False, (10, 86)),
            ("🎤", "TALK", False, (46, 36)),
            ("⏱", "FOCUS", False, (109, 12)),
            ("⚙", "SETTINGS", False, (172, 36)),
            ("✕", "QUIT", True, (208, 86)),
        ]
        for icon_txt, label, danger, (bx, by) in items:
            btn = RadialButton(icon_txt, label, danger=danger)
            btn.setParent(self)
            btn.move(bx, by)
            btn.hovered_changed.connect(self._on_btn_hover)
            btn.clicked.connect(lambda _=False, act=label: self._emit_action(act))

    def _on_btn_hover(self, label: str, inside: bool):
        if inside:
            self.pill.setText(label)
            self.pill.adjustSize()
            self.pill.move((self.width() - self.pill.width()) // 2, 106)
            self.pill.show()
            self.pill.raise_()
        else:
            self.pill.hide()

    def _emit_action(self, action: str):
        self.hide()
        self.action_triggered.emit(action)


def speak_text_async(text: str, cute: bool = True):
    """Speak a reply aloud using Windows built-in SAPI5 TTS in a daemon thread."""
    clean = re.sub(r"[`*_#>\[\]]+", "", text).strip()
    if not clean:
        return
    clean = clean[:400]

    def _run():
        try:
            import pythoncom

            pythoncom.CoInitialize()
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            speaker.Rate = 2 if cute else 0
            speaker.Speak(clean)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


class FocusTimerPopup(QWidget):
    """Pomodoro / Focus Timer with 15m/25m/50m/Break presets and session counter."""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(260, 175)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #141517; border: 1px solid #2b2e34; border-radius: 16px; }"
        )
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(14, 10, 14, 12)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        title = QLabel("⏱ Focus Timer")
        title.setStyleSheet("color: #a3e635; font-size: 12px; font-weight: 700; border: none;")
        self.count_lbl = QLabel("0 done")
        self.count_lbl.setStyleSheet("color: #9ca3af; font-size: 10.5px; border: none;")
        close_btn = QPushButton("×")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #9ca3af; border: none; font-size: 15px; } QPushButton:hover { color: #fff; }"
        )
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(self.count_lbl)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        presets = QHBoxLayout()
        presets.setSpacing(5)
        for label, mins in [("15m", 15), ("25m", 25), ("50m", 50), ("Break 5m", 5)]:
            pb = QPushButton(label)
            pb.setCursor(Qt.CursorShape.PointingHandCursor)
            pb.setStyleSheet(
                "QPushButton { background: #1e2024; color: #d1d5db; border: 1px solid #2d3138; border-radius: 7px; padding: 3px 6px; font-size: 10.5px; } QPushButton:hover { border-color: #a3e635; color: #a3e635; }"
            )
            pb.clicked.connect(lambda _=False, m=mins: self.set_minutes(m))
            presets.addWidget(pb)
        root.addLayout(presets)

        self.time_lbl = QLabel("25:00")
        self.time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_lbl.setStyleSheet("color: #f8fafc; font-size: 28px; font-weight: 700; border: none;")
        root.addWidget(self.time_lbl)

        btns = QHBoxLayout()
        self.start_btn = QPushButton("Start")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.setStyleSheet(
            "background-color: #a3e635; color: #111315; border: none; border-radius: 8px; padding: 6px 14px; font-size: 11px; font-weight: 700;"
        )
        self.start_btn.clicked.connect(self.toggle)

        reset_btn = QPushButton("Reset")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setStyleSheet(
            "background-color: #24272c; color: #e5e7eb; border: none; border-radius: 8px; padding: 6px 12px; font-size: 11px;"
        )
        reset_btn.clicked.connect(self.reset)
        btns.addWidget(self.start_btn)
        btns.addWidget(reset_btn)
        root.addLayout(btns)

        self._base_minutes = 25
        self._seconds = 25 * 60
        self._completed = 0
        self._running = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_minutes(self, mins: int):
        self._base_minutes = mins
        self.reset()

    def toggle(self):
        if self._running:
            self._running = False
            self._timer.stop()
            self.start_btn.setText("Resume")
        else:
            self._running = True
            self._timer.start(1000)
            self.start_btn.setText("Pause")

    def reset(self):
        self._running = False
        self._timer.stop()
        self._seconds = self._base_minutes * 60
        self.time_lbl.setText(f"{self._base_minutes:02d}:00")
        self.start_btn.setText("Start")

    def _tick(self):
        if self._seconds > 0:
            self._seconds -= 1
            m, s = divmod(self._seconds, 60)
            self.time_lbl.setText(f"{m:02d}:{s:02d}")
        else:
            self._running = False
            self._timer.stop()
            self._completed += 1
            self.count_lbl.setText(f"{self._completed} done")
            self.start_btn.setText("Start")
            threading.Thread(target=lambda: winsound.Beep(1046, 250), daemon=True).start()


class ToggleSwitch(QPushButton):
    """Kuro-style pill toggle switch."""

    def __init__(self, checked: bool = False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor("#a3e635") if self.isChecked() else QColor("#2f333a")
        p.setBrush(bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(0, 0, self.width(), self.height(), 11, 11)
        knob_x = self.width() - 19 if self.isChecked() else 3
        p.setBrush(QColor("#111315") if self.isChecked() else QColor("#d1d5db"))
        p.drawEllipse(knob_x, 3, 16, 16)


class TestKeyWorker(QThread):
    """Background worker to test an AI provider API key without freezing UI."""

    done = pyqtSignal(bool, str)

    def __init__(self, provider: str, key: str, model: str):
        super().__init__()
        self.provider = provider
        self.key = key
        self.model = model

    def run(self):
        ok, msg = test_provider_connection(self.provider, self.key, self.model)
        self.done.emit(ok, msg)


class SettingsPopup(QWidget):
    """3-tab Kuro-style Settings panel (General, AI & Voice, Focus)."""

    settings_applied = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(360, 470)

        self._cfg: dict = {}
        self._test_worker: TestKeyWorker | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("SettingsCard")
        card.setStyleSheet(
            "QFrame#SettingsCard { background-color: #141517; border: 1px solid #2b2e34; border-radius: 18px; }"
        )
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(14, 12, 14, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        back_btn = QPushButton("<")
        back_btn.setFixedSize(24, 24)
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #9ca3af; border: none; font-size: 15px; font-weight: 700; } QPushButton:hover { color: #fff; }"
        )
        back_btn.clicked.connect(self.hide)
        title = QLabel("Settings")
        title.setStyleSheet("color: #f8fafc; font-size: 14px; font-weight: 700; border: none;")
        hdr.addWidget(back_btn)
        hdr.addWidget(title)
        hdr.addStretch()
        root.addLayout(hdr)

        # Tab bar
        tab_bar = QFrame()
        tab_bar.setStyleSheet(
            "QFrame { background: #191b1f; border: 1px solid #26292f; border-radius: 14px; }"
        )
        tb_lay = QHBoxLayout(tab_bar)
        tb_lay.setContentsMargins(3, 3, 3, 3)
        tb_lay.setSpacing(4)
        self.tab_btns: list[QPushButton] = []
        for idx, tname in enumerate(["General", "AI & Voice", "Focus"]):
            b = QPushButton(tname)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=idx: self._switch_tab(i))
            tb_lay.addWidget(b)
            self.tab_btns.append(b)
        root.addWidget(tab_bar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack)

        self._build_general_tab()
        self._build_ai_tab()
        self._build_focus_tab()
        self._switch_tab(0)

        save_btn = QPushButton("Save & Apply")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(
            "background-color: #a3e635; color: #111315; border: none; border-radius: 10px; padding: 8px; font-size: 12px; font-weight: 700;"
        )
        save_btn.clicked.connect(self._on_save)
        root.addWidget(save_btn)

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            "color: #6b7280; font-size: 10px; font-weight: 700; letter-spacing: 1.5px; border: none; padding-top: 2px;"
        )
        return lbl

    def _group_box(self) -> tuple[QFrame, QVBoxLayout]:
        box = QFrame()
        box.setStyleSheet(
            "QFrame { background: #191b1f; border: 1px solid #26292f; border-radius: 12px; }"
        )
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(8)
        return box, lay

    def _pill_group_style(self, active: bool) -> str:
        if active:
            return "background: #232a1c; color: #a3e635; border: 1px solid #a3e635; border-radius: 10px; padding: 3px 9px; font-size: 11px; font-weight: 600;"
        return "background: transparent; color: #9ca3af; border: 1px solid transparent; border-radius: 10px; padding: 3px 9px; font-size: 11px;"

    def _switch_tab(self, idx: int):
        self.stack.setCurrentIndex(idx)
        for i, b in enumerate(self.tab_btns):
            if i == idx:
                b.setStyleSheet(
                    "background: #20241b; color: #a3e635; border: 1px solid #a3e635; border-radius: 11px; padding: 5px 8px; font-size: 11.5px; font-weight: 600;"
                )
            else:
                b.setStyleSheet(
                    "background: transparent; color: #9ca3af; border: none; border-radius: 11px; padding: 5px 8px; font-size: 11.5px;"
                )

    def _build_general_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(7)

        lay.addWidget(self._section_label("YOU"))
        you_box, you_lay = self._group_box()
        r1 = QHBoxLayout()
        l1 = QLabel("Your name")
        l1.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        self.name_edit = QLineEdit()
        self.name_edit.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.name_edit.setPlaceholderText("Your name")
        self.name_edit.setStyleSheet(
            "background: transparent; color: #a3e635; border: none; font-size: 12px; font-weight: 600;"
        )
        r1.addWidget(l1)
        r1.addWidget(self.name_edit)
        you_lay.addLayout(r1)

        r2 = QHBoxLayout()
        l2 = QLabel("Language")
        l2.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        r2.addWidget(l2)
        r2.addStretch()
        self._lang = "English"
        self.lang_btns: dict[str, QPushButton] = {}
        for lang in ["English", "Hindi", "Hinglish"]:
            lb = QPushButton(lang)
            lb.setCursor(Qt.CursorShape.PointingHandCursor)
            lb.clicked.connect(lambda _=False, lg=lang: self._set_lang(lg))
            r2.addWidget(lb)
            self.lang_btns[lang] = lb
        you_lay.addLayout(r2)
        lay.addWidget(you_box)

        lay.addWidget(self._section_label("BILLA"))
        b_box, b_lay = self._group_box()

        sr = QHBoxLayout()
        sl = QLabel("Size")
        sl.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(90, 180)
        self.size_slider.setValue(130)
        self.size_slider.setFixedWidth(135)
        self.size_slider.setStyleSheet(
            "QSlider::groove:horizontal { background: #2f333a; height: 4px; border-radius: 2px; } QSlider::sub-page:horizontal { background: #a3e635; height: 4px; border-radius: 2px; } QSlider::handle:horizontal { background: #a3e635; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }"
        )
        sr.addWidget(sl)
        sr.addStretch()
        sr.addWidget(self.size_slider)
        b_lay.addLayout(sr)

        self.wander_sw = self._add_toggle_row(b_lay, "Wander around")
        self.fullscreen_sw = self._add_toggle_row(b_lay, "Hide in fullscreen")
        self.briefing_sw = self._add_toggle_row(b_lay, "Daily briefing")
        lay.addWidget(b_box)

        lay.addWidget(self._section_label("PRIVACY"))
        p_box, p_lay = self._group_box()
        self.learn_sw = self._add_toggle_row(p_lay, "Learn from chats")
        lay.addWidget(p_box)
        lay.addStretch()

        self.stack.addWidget(page)

    def _add_toggle_row(self, parent_lay: QVBoxLayout, text: str) -> ToggleSwitch:
        row = QHBoxLayout()
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        sw = ToggleSwitch(True)
        row.addWidget(lbl)
        row.addStretch()
        row.addWidget(sw)
        parent_lay.addLayout(row)
        return sw

    def _set_lang(self, lang: str):
        self._lang = lang
        for k, b in self.lang_btns.items():
            b.setStyleSheet(self._pill_group_style(k == lang))

    def _build_ai_tab(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; } QScrollBar:vertical { width: 4px; background: transparent; } QScrollBar::handle:vertical { background: #2f333a; border-radius: 2px; }"
        )
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 4, 2)
        lay.setSpacing(7)

        lay.addWidget(self._section_label("BRAIN"))
        brain_box, brain_lay = self._group_box()
        self.prov_group = QButtonGroup(self)
        self.prov_radios: dict[str, QRadioButton] = {}
        for pid, info in PROVIDERS.items():
            rb = QRadioButton(f"{info['label']}   ({info['tier']})")
            rb.setCursor(Qt.CursorShape.PointingHandCursor)
            rb.setStyleSheet(
                "QRadioButton { color: #e5e7eb; font-size: 12px; spacing: 8px; border: none; } QRadioButton::indicator { width: 14px; height: 14px; border-radius: 7px; border: 1.5px solid #4b5563; background: transparent; } QRadioButton::indicator:checked { border: 2px solid #a3e635; background: #a3e635; }"
            )
            rb.toggled.connect(lambda checked, p=pid: checked and self._on_provider_selected(p))
            self.prov_group.addButton(rb)
            brain_lay.addWidget(rb)
            self.prov_radios[pid] = rb

        key_row = QHBoxLayout()
        self.key_lbl = QLabel("API key")
        self.key_lbl.setStyleSheet("color: #9ca3af; font-size: 11px; border: none;")
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Paste key (blank for Ollama)")
        self.key_edit.setStyleSheet(
            "background: #141517; color: #a3e635; border: 1px solid #2c3037; border-radius: 8px; padding: 4px 8px; font-size: 11px;"
        )
        self.test_btn = QPushButton("Test")
        self.test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_btn.setStyleSheet(
            "background: #23262c; color: #e5e7eb; border: 1px solid #343840; border-radius: 8px; padding: 4px 10px; font-size: 11px;"
        )
        self.test_btn.clicked.connect(self._on_test_key)
        key_row.addWidget(self.key_lbl)
        key_row.addWidget(self.key_edit)
        key_row.addWidget(self.test_btn)
        brain_lay.addLayout(key_row)

        mod_row = QHBoxLayout()
        ml = QLabel("Model")
        ml.setStyleSheet("color: #9ca3af; font-size: 11px; border: none;")
        self.model_edit = QLineEdit()
        self.model_edit.setStyleSheet(
            "background: #141517; color: #f8fafc; border: 1px solid #2c3037; border-radius: 8px; padding: 4px 8px; font-size: 11px;"
        )
        mod_row.addWidget(ml)
        mod_row.addWidget(self.model_edit)
        brain_lay.addLayout(mod_row)

        self.test_status_lbl = QLabel("")
        self.test_status_lbl.setWordWrap(True)
        self.test_status_lbl.setStyleSheet("color: #9ca3af; font-size: 10.5px; border: none;")
        brain_lay.addWidget(self.test_status_lbl)
        lay.addWidget(brain_box)

        lay.addWidget(self._section_label("VOICE"))
        v_box, v_lay = self._group_box()
        self.tts_sw = self._add_toggle_row(v_lay, "Speak replies")
        self.cute_sw = self._add_toggle_row(v_lay, "Cute voice")
        self.wake_sw = self._add_toggle_row(v_lay, '"Hi Nyx" hands-free')
        self.wake_edit = QLineEdit()
        self.wake_edit.setPlaceholderText("hi nyx, hello nyx, hey nyx")
        self.wake_edit.setStyleSheet(
            "background: #141517; color: #e5e7eb; border: 1px solid #2c3037; border-radius: 8px; padding: 4px 8px; font-size: 11px;"
        )
        v_lay.addWidget(self.wake_edit)
        lay.addWidget(v_box)
        lay.addStretch()

        scroll.setWidget(page)
        self.stack.addWidget(scroll)

    def _on_provider_selected(self, pid: str):
        # Save staged edits for previous provider before switching
        prev = getattr(self, "_active_prov", None)
        if prev and prev != pid:
            self._staged_keys[prev] = self.key_edit.text().strip()
            self._staged_models[prev] = self.model_edit.text().strip()
        self._active_prov = pid
        info = PROVIDERS[pid]
        self.key_lbl.setText(f"{info['label']} key")
        self.key_edit.setEnabled(pid != "ollama")
        self.key_edit.setText(self._staged_keys.get(pid, ""))
        self.model_edit.setText(self._staged_models.get(pid, info["default_model"]))
        self.test_status_lbl.setText("")

    def _on_test_key(self):
        pid = self._active_prov
        key = self.key_edit.text().strip()
        model = self.model_edit.text().strip()
        self.test_btn.setEnabled(False)
        self.test_status_lbl.setText("Testing connection...")
        self.test_status_lbl.setStyleSheet("color: #facc15; font-size: 10.5px; border: none;")
        self._test_worker = TestKeyWorker(pid, key, model)
        self._test_worker.done.connect(self._on_test_done)
        self._test_worker.start()

    def _on_test_done(self, ok: bool, msg: str):
        self.test_btn.setEnabled(True)
        color = "#4ade80" if ok else "#f87171"
        self.test_status_lbl.setStyleSheet(f"color: {color}; font-size: 10.5px; border: none;")
        self.test_status_lbl.setText(msg)

    def _build_focus_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(8)

        lay.addWidget(self._section_label("FOCUS TIMER"))
        f_box, f_lay = self._group_box()

        r1 = QHBoxLayout()
        l1 = QLabel("Focus (min)")
        l1.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        r1.addWidget(l1)
        r1.addStretch()
        self._focus_min = 25
        self.focus_btns: dict[int, QPushButton] = {}
        for m in [15, 25, 45, 50]:
            b = QPushButton(str(m))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, val=m: self._set_focus_min(val))
            r1.addWidget(b)
            self.focus_btns[m] = b
        f_lay.addLayout(r1)

        r2 = QHBoxLayout()
        l2 = QLabel("Break (min)")
        l2.setStyleSheet("color: #e5e7eb; font-size: 12px; border: none;")
        r2.addWidget(l2)
        r2.addStretch()
        self._break_min = 5
        self.break_btns: dict[int, QPushButton] = {}
        for m in [5, 10, 15]:
            b = QPushButton(str(m))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, val=m: self._set_break_min(val))
            r2.addWidget(b)
            self.break_btns[m] = b
        f_lay.addLayout(r2)

        self.nap_sw = self._add_toggle_row(f_lay, "Nap on the taskbar")
        lay.addWidget(f_box)

        hint = QLabel('Start it from his right-click menu, or say "focus for 25 minutes".')
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6b7280; font-size: 11px; border: none; padding: 4px;")
        lay.addWidget(hint)
        lay.addStretch()
        self.stack.addWidget(page)

    def _set_focus_min(self, m: int):
        self._focus_min = m
        for k, b in self.focus_btns.items():
            b.setStyleSheet(self._pill_group_style(k == m))

    def _set_break_min(self, m: int):
        self._break_min = m
        for k, b in self.break_btns.items():
            b.setStyleSheet(self._pill_group_style(k == m))

    def load_from_config(self, cfg: dict, wake_on: bool):
        self._cfg = dict(cfg)
        self.name_edit.setText(cfg.get("user_name", ""))
        self._set_lang(cfg.get("language", "English"))
        self.size_slider.setValue(int(cfg.get("pet_size", 130)))
        self.wander_sw.setChecked(bool(cfg.get("wander_around", False)))
        self.fullscreen_sw.setChecked(bool(cfg.get("hide_in_fullscreen", True)))
        self.briefing_sw.setChecked(bool(cfg.get("daily_briefing", False)))
        self.learn_sw.setChecked(bool(cfg.get("learn_from_chats", True)))

        self._staged_keys = dict(cfg.get("api_keys", {}))
        for pid in PROVIDERS:
            if not self._staged_keys.get(pid):
                self._staged_keys[pid] = get_provider_key(pid, cfg)
        self._staged_models = dict(cfg.get("models", {}))
        if cfg.get("gemini_model") and "gemini" not in self._staged_models:
            self._staged_models["gemini"] = cfg["gemini_model"]
        for pid, info in PROVIDERS.items():
            self._staged_models.setdefault(pid, info["default_model"])

        prov = cfg.get("provider", "gemini")
        if prov not in PROVIDERS:
            prov = "gemini"
        self._active_prov = prov
        self.prov_radios[prov].setChecked(True)
        self._on_provider_selected(prov)

        self.tts_sw.setChecked(bool(cfg.get("tts_enabled", True)))
        self.cute_sw.setChecked(bool(cfg.get("cute_voice", True)))
        self.wake_sw.setChecked(wake_on)
        wake_words = cfg.get("wake_words") or ["hi nyx", "hello nyx", "hey nyx"]
        self.wake_edit.setText(", ".join(wake_words))

        self._set_focus_min(int(cfg.get("focus_minutes", 25)))
        self._set_break_min(int(cfg.get("break_minutes", 5)))
        self.nap_sw.setChecked(bool(cfg.get("nap_on_taskbar", False)))

    def _on_save(self):
        prov = self._active_prov
        self._staged_keys[prov] = self.key_edit.text().strip()
        self._staged_models[prov] = self.model_edit.text().strip() or PROVIDERS[prov]["default_model"]

        cfg = load_config()
        cfg["user_name"] = self.name_edit.text().strip()
        cfg["language"] = self._lang
        cfg["pet_size"] = int(self.size_slider.value())
        cfg["wander_around"] = self.wander_sw.isChecked()
        cfg["hide_in_fullscreen"] = self.fullscreen_sw.isChecked()
        cfg["daily_briefing"] = self.briefing_sw.isChecked()
        cfg["learn_from_chats"] = self.learn_sw.isChecked()

        cfg["provider"] = prov
        cfg["api_keys"] = self._staged_keys
        cfg["models"] = self._staged_models
        cfg["gemini_model"] = self._staged_models.get("gemini", "gemini-2.5-flash")

        cfg["tts_enabled"] = self.tts_sw.isChecked()
        cfg["cute_voice"] = self.cute_sw.isChecked()
        cfg["wake_enabled"] = self.wake_sw.isChecked()
        words = [w.strip().lower() for w in self.wake_edit.text().split(",") if w.strip()]
        if words:
            cfg["wake_words"] = words

        cfg["focus_minutes"] = self._focus_min
        cfg["break_minutes"] = self._break_min
        cfg["nap_on_taskbar"] = self.nap_sw.isChecked()

        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        self.settings_applied.emit()
        self.hide()


class BubbleCard(QFrame):
    """Dark rounded chat card with a subtle bottom speech-bubble pointer."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(1, 1, -1, -10)
        path = QPainterPath()
        path.addRoundedRect(
            float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 18.0, 18.0
        )

        # Bottom-right pointer triangle above Nyx
        tip_x = rect.right() - 56
        base_y = rect.bottom()
        tri = QPainterPath()
        tri.moveTo(tip_x - 8, base_y - 1)
        tri.lineTo(tip_x, base_y + 9)
        tri.lineTo(tip_x + 8, base_y - 1)
        tri.closeSubpath()
        path = path.united(tri)

        painter.setBrush(QColor("#141517"))
        painter.setPen(QPen(QColor("#27292e"), 1.2))
        painter.drawPath(path)


class ChatPopup(QWidget):
    """Floating Kuro-style dark chat window anchored above Nyx."""

    new_chat_requested = pyqtSignal()
    close_requested = pyqtSignal()
    send_requested = pyqtSignal(str)
    voice_requested = pyqtSignal(bytes)
    stop_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(360, 460)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        card = BubbleCard()
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(14, 12, 14, 20)
        root.setSpacing(10)

        # Header: glowing dot + Nyx + subtle status + refresh/close icons
        header = QHBoxLayout()
        header.setSpacing(8)

        self.dot_lbl = QLabel("◉")
        self.dot_lbl.setStyleSheet("color: #a3e635; font-size: 13px;")

        title = QLabel("Nyx")
        title.setStyleSheet("color: #f8fafc; font-size: 13.5px; font-weight: 700;")

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #9ca3af; font-size: 11px;")

        new_btn = QPushButton("↻")
        new_btn.setToolTip("New Chat")
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setFixedSize(26, 26)
        new_btn.setStyleSheet(
            """
            QPushButton {
                background: transparent; color: #9ca3af;
                border: none; border-radius: 13px; font-size: 15px; font-weight: 600;
            }
            QPushButton:hover { background-color: #23262b; color: #ffffff; }
            """
        )
        new_btn.clicked.connect(self.new_chat_requested.emit)

        close_btn = QPushButton("×")
        close_btn.setToolTip("Hide Chat")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setFixedSize(26, 26)
        close_btn.setStyleSheet(
            """
            QPushButton {
                background: transparent; color: #9ca3af;
                border: none; border-radius: 13px; font-size: 16px; font-weight: 600;
            }
            QPushButton:hover { background-color: #23262b; color: #ffffff; }
            """
        )
        close_btn.clicked.connect(self.close_requested.emit)

        header.addWidget(self.dot_lbl)
        header.addWidget(title)
        header.addWidget(self.status_lbl)
        header.addStretch()
        header.addWidget(new_btn)
        header.addWidget(close_btn)
        root.addLayout(header)

        # Scrollable messages
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            """
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                background: transparent; width: 4px; margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: #2f333a; border-radius: 2px; min-height: 20px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            """
        )
        self.msg_container = QWidget()
        self.msg_container.setStyleSheet("background: transparent;")
        self.msg_layout = QVBoxLayout(self.msg_container)
        self.msg_layout.setContentsMargins(2, 2, 4, 2)
        self.msg_layout.setSpacing(10)
        self.msg_layout.addStretch()

        self.typing_bubble = TypingBubble()
        self.typing_bubble.hide()
        self.msg_layout.addWidget(self.typing_bubble)

        self.scroll.setWidget(self.msg_container)
        root.addWidget(self.scroll)

        # Inline confirmation bar (hidden until needed)
        self.confirm_frame = QFrame()
        self.confirm_frame.setStyleSheet(
            """
            QFrame {
                background-color: #1c1f24;
                border: 1px solid #a3e635;
                border-radius: 12px;
            }
            """
        )
        cf_layout = QVBoxLayout(self.confirm_frame)
        cf_layout.setContentsMargins(10, 8, 10, 8)
        cf_layout.setSpacing(6)
        self.confirm_lbl = QLabel("")
        self.confirm_lbl.setWordWrap(True)
        self.confirm_lbl.setStyleSheet(
            "color: #f3f4f6; font-size: 11px; border: none; background: transparent;"
        )
        cf_btns = QHBoxLayout()
        self.approve_btn = QPushButton("Confirm")
        self.approve_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.approve_btn.setStyleSheet(
            "background-color: #a3e635; color: #111315; border: none; border-radius: 8px; padding: 5px 12px; font-size: 11px; font-weight: 700;"
        )
        self.deny_btn = QPushButton("Cancel")
        self.deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deny_btn.setStyleSheet(
            "background-color: #2b2e34; color: #f3f4f6; border: none; border-radius: 8px; padding: 5px 12px; font-size: 11px; font-weight: 600;"
        )
        cf_btns.addStretch()
        cf_btns.addWidget(self.deny_btn)
        cf_btns.addWidget(self.approve_btn)
        cf_layout.addWidget(self.confirm_lbl)
        cf_layout.addLayout(cf_btns)
        self.confirm_frame.hide()
        root.addWidget(self.confirm_frame)

        # Bottom pill input bar
        pill = QFrame()
        pill.setStyleSheet(
            """
            QFrame {
                background-color: #1b1d21;
                border: 1px solid #2b2e34;
                border-radius: 21px;
            }
            """
        )
        input_row = QHBoxLayout(pill)
        input_row.setContentsMargins(14, 4, 5, 4)
        input_row.setSpacing(6)

        self.input_box = HistoryLineEdit()
        self.input_box.setPlaceholderText("Message Nyx...")
        self.input_box.setStyleSheet(
            """
            QLineEdit {
                background: transparent; color: #f8fafc;
                border: none; font-size: 12.5px; padding: 4px 0px;
            }
            """
        )
        self.input_box.returnPressed.connect(self._on_send)

        self._is_busy = False
        self._is_recording = False
        self._audio_chunks: list[bytes] = []
        self._audio_stream = None

        self.mic_btn = QPushButton("🎤")
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setFixedSize(30, 30)
        self._apply_mic_btn_style(recording=False)
        self.mic_btn.clicked.connect(self._on_mic_clicked)

        self.send_btn = QPushButton("↑")
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setFixedSize(32, 32)
        self._apply_action_btn_style(busy=False)
        self.send_btn.clicked.connect(self._on_action_clicked)

        input_row.addWidget(self.input_box)
        input_row.addWidget(self.mic_btn)
        input_row.addWidget(self.send_btn)
        root.addWidget(pill)

        self.add_message(
            "Meow! Ask me to open a folder or URL, check ADB devices, or message/clock in on Superworks.",
            is_user=False,
        )

    def _apply_mic_btn_style(self, recording: bool):
        if recording:
            self.mic_btn.setText("⏹")
            self.mic_btn.setToolTip("Stop recording & send voice")
            self.mic_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: #ef4444; color: #ffffff;
                    border: none; border-radius: 15px; font-size: 12px;
                }
                """
            )
        else:
            self.mic_btn.setText("🎤")
            self.mic_btn.setToolTip("Voice instruction")
            self.mic_btn.setStyleSheet(
                """
                QPushButton {
                    background: transparent; color: #9ca3af;
                    border: none; border-radius: 15px; font-size: 14px;
                }
                QPushButton:hover { background-color: #262930; color: #a3e635; }
                QPushButton:disabled { color: #4b5563; }
                """
            )

    def _on_mic_clicked(self):
        if self._is_busy:
            return
        if not self._is_recording:
            try:
                sd.query_devices(kind="input")
                self._audio_chunks = []

                def _cb(indata, frames, time_info, status):
                    self._audio_chunks.append(bytes(indata))

                self._audio_stream = sd.RawInputStream(
                    samplerate=16000, channels=1, dtype="int16", callback=_cb
                )
                self._audio_stream.start()
                self._is_recording = True
                self._apply_mic_btn_style(recording=True)
                self.dot_lbl.setStyleSheet("color: #ef4444; font-size: 13px;")
                self.status_lbl.setText("Listening...")
            except Exception:
                self.add_message(
                    "No microphone detected on this PC. Please connect a mic or headset to use voice input.",
                    is_user=False,
                )
        else:
            self._is_recording = False
            self._apply_mic_btn_style(recording=False)
            self.dot_lbl.setStyleSheet("color: #a3e635; font-size: 13px;")
            self.status_lbl.setText("")
            try:
                if self._audio_stream is not None:
                    self._audio_stream.stop()
                    self._audio_stream.close()
                    self._audio_stream = None
            except Exception:
                pass
            raw = b"".join(self._audio_chunks)
            self._audio_chunks = []
            if len(raw) < 3200:
                return
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(raw)
            self.voice_requested.emit(buf.getvalue())

    def _apply_action_btn_style(self, busy: bool):
        if busy:
            self.send_btn.setText("■")
            self.send_btn.setToolTip("Stop")
            self.send_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: #ef4444; color: #ffffff;
                    border: none; border-radius: 16px;
                    font-size: 12px; font-weight: 700;
                }
                QPushButton:hover { background-color: #dc2626; }
                """
            )
        else:
            self.send_btn.setText("↑")
            self.send_btn.setToolTip("Send")
            self.send_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: #a3e635; color: #111315;
                    border: none; border-radius: 16px;
                    font-size: 15px; font-weight: 700;
                }
                QPushButton:hover { background-color: #bef264; }
                """
            )

    def _on_action_clicked(self):
        if self._is_busy:
            self.stop_requested.emit()
        else:
            self._on_send()

    def _on_send(self):
        text = self.input_box.text().strip()
        if not text:
            return
        self.input_box.record(text)
        self.input_box.clear()
        self.send_requested.emit(text)

    def add_message(self, text: str, is_user: bool):
        bubble = MessageBubble(text, is_user)
        # Insert before trailing stretch and typing_bubble
        idx = max(0, self.msg_layout.count() - 2)
        self.msg_layout.insertWidget(idx, bubble)
        QApplication.processEvents()
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def clear_messages(self):
        while self.msg_layout.count() > 2:
            item = self.msg_layout.takeAt(0)
            w = item.widget()
            if w and w is not self.typing_bubble:
                w.deleteLater()
        self.add_message("Started a fresh chat session. What would you like to do?", is_user=False)

    def set_busy(self, busy: bool):
        self._is_busy = busy
        self.input_box.setEnabled(not busy)
        self.mic_btn.setEnabled(not busy)
        self.send_btn.setEnabled(True)
        self._apply_action_btn_style(busy)
        if busy:
            self.typing_bubble.show()
            self.dot_lbl.setStyleSheet("color: #facc15; font-size: 13px;")
            self.status_lbl.setText("Thinking...")
            QApplication.processEvents()
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        else:
            self.typing_bubble.hide()
            self.dot_lbl.setStyleSheet("color: #a3e635; font-size: 13px;")
            self.status_lbl.setText("")
            self.input_box.setFocus()


class NyxMascot(QWidget):
    """Transparent always-on-top floating animated black cat mascot."""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to chat with Nyx • Drag to move • Right-click for menu")

        self._raw_pix = QPixmap(str(ASSET_BODY if ASSET_BODY.exists() else ASSET_CAT))
        self._raw_tail_pix = QPixmap(str(ASSET_TAIL)) if ASSET_TAIL.exists() else QPixmap()
        self._scaled_pix = QPixmap()
        self._scaled_tail_pix = QPixmap()

        self._base_y = 16
        self._cat_y = float(self._base_y)
        self._phase = 0.0
        self._tilt = 0.0
        self._hovered = False
        self._busy = False
        self._bounce_ticks = 0
        self._sparks: list[list[float]] = []  # [x, y, vx, vy, life, max_life, size]
        self._look_x = 0.0
        self._look_y = 0.0
        self._blink_amt = 0.0
        self._blink_dir = 0
        self._next_blink_at = time.time() + random.uniform(2.0, 4.5)
        self._dizzy_amt = 0.0
        self._tail_angle = 0.0
        self._tail_vel = 0.0
        self._vx = 0.0
        self._vy = 0.0
        self._last_drag_pt: QPoint | None = None
        self._last_drag_ts = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_animation)
        self._anim_timer.start(16)  # ~60 FPS smooth physics & glow

        self.chat = ChatPopup()
        self.chat.send_requested.connect(self.handle_send)
        self.chat.voice_requested.connect(self.handle_voice)
        self.chat.stop_requested.connect(self.handle_stop)
        self.chat.new_chat_requested.connect(self.reset_session)
        self.chat.close_requested.connect(self.chat.hide)

        self.radial = RadialMenuOverlay()
        self.radial.action_triggered.connect(self._on_radial_action)

        self.focus_popup = FocusTimerPopup()
        self.settings_popup = SettingsPopup()
        self.settings_popup.settings_applied.connect(self._on_settings_applied)

        self.agent = NyxAgent()
        self.worker: AgentWorker | None = None
        self._drag_pos: QPoint | None = None
        self._moved = False

        cfg = self.agent.cfg
        self._wake_enabled = bool(cfg.get("wake_enabled", True))
        self._tts_enabled = bool(cfg.get("tts_enabled", True))
        self._cute_voice = bool(cfg.get("cute_voice", True))
        self._wander_enabled = bool(cfg.get("wander_around", False))
        self._hide_fullscreen = bool(cfg.get("hide_in_fullscreen", True))
        self._wander_dir = -1
        self._last_was_voice = False

        self.wake_listener = WakeWordListener(cfg.get("wake_words"))
        self.wake_listener.woke_up.connect(self._on_wake_triggered)
        self.wake_listener.command_recorded.connect(self._on_wake_command)
        self.wake_listener.start()
        if not self._wake_enabled:
            self.wake_listener.set_paused(True)

        self._apply_pet_size(int(cfg.get("pet_size", 130)))
        self.focus_popup.set_minutes(int(cfg.get("focus_minutes", 25)))

        self._bg_timer = QTimer(self)
        self._bg_timer.timeout.connect(self._tick_background)
        self._bg_timer.start(1500)

        screen = QApplication.primaryScreen().availableGeometry()
        x = screen.right() - self.width() - 24
        y = screen.bottom() - self.height() - (2 if cfg.get("nap_on_taskbar") else 16)
        self.move(x, y)

    def _apply_pet_size(self, size_px: int):
        if not self._raw_pix.isNull():
            target_sz = QSize(size_px, int(size_px * 1.12))
            self._scaled_pix = self._raw_pix.scaled(
                target_sz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            if not self._raw_tail_pix.isNull():
                self._scaled_tail_pix = self._raw_tail_pix.scaled(
                    self._scaled_pix.size(),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self.setFixedSize(self._scaled_pix.width() + 28, self._scaled_pix.height() + 34)
        else:
            self.setFixedSize(110, 88)
        self.update()

    def _spawn_sparks(self, count: int = 6):
        cx = self.width() / 2.0
        cy = self.height() * 0.45
        for _ in range(count):
            ang = random.uniform(0, math.tau)
            spd = random.uniform(0.8, 2.2)
            life = random.uniform(0.45, 0.9)
            self._sparks.append(
                [
                    cx + random.uniform(-18, 18),
                    cy + random.uniform(-18, 18),
                    math.cos(ang) * spd,
                    math.sin(ang) * spd - 0.8,
                    life,
                    life,
                    random.uniform(2.0, 4.2),
                ]
            )

    def _tick_background(self):
        if self._hide_fullscreen:
            try:
                fg = win32gui.GetForegroundWindow()
                if fg and fg != int(self.winId()):
                    cls = win32gui.GetClassName(fg)
                    if cls not in ("Progman", "WorkerW", "Shell_TrayWnd"):
                        l, t, r, b = win32gui.GetWindowRect(fg)
                        scr = QApplication.primaryScreen().geometry()
                        # Only hide for true fullscreen covering the taskbar (0,0 -> full screen)
                        is_fs = (
                            l == scr.left()
                            and t == scr.top()
                            and r >= scr.right()
                            and b >= scr.bottom()
                        )
                        if is_fs and self.isVisible():
                            self.hide()
                        elif not is_fs and not self.isVisible():
                            self.show()
            except Exception:
                pass
        if (
            self._wander_enabled
            and self.isVisible()
            and not self._busy
            and not self.chat.isVisible()
            and not self.radial.isVisible()
            and self._drag_pos is None
        ):
            scr = QApplication.primaryScreen().availableGeometry()
            nx = self.x() + self._wander_dir * 4
            if nx <= scr.left() + 20:
                self._wander_dir = 1
                nx = scr.left() + 20
            elif nx >= scr.right() - self.width() - 20:
                self._wander_dir = -1
                nx = scr.right() - self.width() - 20
            self.move(nx, self.y())

    def _tick_animation(self):
        # Throw momentum physics
        if self._drag_pos is None and (abs(self._vx) > 0.3 or abs(self._vy) > 0.3):
            scr = QApplication.primaryScreen().availableGeometry()
            nx = max(scr.left() + 4, min(self.x() + int(self._vx), scr.right() - self.width() - 4))
            ny = max(scr.top() + 4, min(self.y() + int(self._vy), scr.bottom() - self.height() - 2))
            self.move(nx, ny)
            self._vx *= 0.88
            self._vy *= 0.88
            if self.chat.isVisible():
                self._position_chat()
            if self.radial.isVisible():
                self._position_radial()

        speed = 0.11 if self._busy else 0.045
        amp = 6.5 if self._busy else 4.2
        self._phase += speed
        bob = math.sin(self._phase) * amp
        hover_lift = -5.0 if self._hovered else 0.0
        bounce = 0.0
        if self._bounce_ticks > 0:
            bounce = -abs(math.sin(self._bounce_ticks * 0.25)) * 10.0
            self._bounce_ticks -= 1

        self._cat_y = self._base_y + bob + hover_lift + bounce
        target_tilt = math.sin(self._phase * 0.7) * (3.2 if self._busy else 1.4)
        drag_speed = math.hypot(self._vx, self._vy)
        if self._drag_pos is not None or drag_speed > 0.5:
            target_tilt = max(-18.0, min(18.0, self._vx * 0.85))
        self._tilt += (target_tilt - self._tilt) * 0.22

        # Dizzy meter builds when shaken/dragged fast and decays smoothly
        if self._drag_pos is not None and drag_speed > 9.0:
            self._dizzy_amt = min(1.0, self._dizzy_amt + 0.14)
            if random.random() < 0.35:
                self._spawn_sparks(1)
        else:
            self._dizzy_amt = max(0.0, self._dizzy_amt - 0.025)

        # Tail spring physics (idle swish + lag/whip on fast drag)
        idle_swish = math.sin(self._phase * 1.1) * (16.0 if self._busy else 9.0)
        tail_target = idle_swish - max(-38.0, min(38.0, self._vx * 2.2))
        self._tail_vel += (tail_target - self._tail_angle) * 0.18
        self._tail_vel *= 0.76
        self._tail_angle += self._tail_vel

        if self._busy and random.random() < 0.18:
            self._spawn_sparks(1)

        # Mouse-tracking eye gaze (snappy smooth follow like Kuro)
        cur = QCursor.pos()
        head_gx = self.x() + self.width() * 0.42
        head_gy = self.y() + self._cat_y + (self._scaled_pix.height() * 0.28 if not self._scaled_pix.isNull() else 40)
        dx = cur.x() - head_gx
        dy = cur.y() - head_gy
        dist = math.hypot(dx, dy)
        if self._busy:
            tx = math.sin(self._phase * 1.4) * 0.85
            ty = math.cos(self._phase * 0.9) * 0.35
        elif dist > 12:
            scale_d = min(1.0, dist / 240.0)
            tx = (dx / dist) * scale_d
            ty = (dy / dist) * scale_d
        else:
            tx = ty = 0.0
        self._look_x += (tx - self._look_x) * 0.28
        self._look_y += (ty - self._look_y) * 0.28

        # Natural blinking
        now = time.time()
        if self._blink_dir == 0 and now >= self._next_blink_at:
            self._blink_dir = 1
        elif self._blink_dir == 1:
            self._blink_amt = min(1.0, self._blink_amt + 0.22)
            if self._blink_amt >= 1.0:
                self._blink_dir = -1
        elif self._blink_dir == -1:
            self._blink_amt = max(0.0, self._blink_amt - 0.18)
            if self._blink_amt <= 0.0:
                self._blink_dir = 0
                self._next_blink_at = now + random.uniform(2.2, 5.2)

        alive = []
        for sp in self._sparks:
            sp[0] += sp[2]
            sp[1] += sp[3]
            sp[4] -= 0.016
            if sp[4] > 0:
                alive.append(sp)
        self._sparks = alive
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = self.width(), self.height()
        # Soft lime-green radial ground aura beneath Nyx
        aura_alpha = 115 if self._busy else (95 if self._hovered else 62)
        aura_r = w * 0.42
        aura_cy = h - 14.0
        grad = QRadialGradient(QPointF(w / 2.0, aura_cy), aura_r)
        grad.setColorAt(0.0, QColor(163, 230, 53, aura_alpha))
        grad.setColorAt(0.6, QColor(163, 230, 53, int(aura_alpha * 0.35)))
        grad.setColorAt(1.0, QColor(163, 230, 53, 0))
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.save()
        p.translate(w / 2.0, aura_cy)
        p.scale(1.0, 0.32)
        p.drawEllipse(QPointF(0, 0), aura_r, aura_r)
        p.restore()

        # Draw cat sprite with smooth tilt & float
        if not self._scaled_pix.isNull():
            pw, ph = self._scaled_pix.width(), self._scaled_pix.height()
            cx = w / 2.0
            cy = self._cat_y + ph / 2.0
            p.save()
            p.translate(cx, cy)
            p.rotate(self._tilt)

            # Animate the original 3D tail around its hip pivot behind the body
            if not self._scaled_tail_pix.isNull():
                piv_x = -pw / 2 + pw * (105.0 / 134.0)
                piv_y = -ph / 2 + ph * (212.0 / 240.0)
                p.save()
                p.translate(piv_x, piv_y)
                p.rotate(self._tail_angle * 0.55)
                p.translate(-piv_x, -piv_y)
                p.drawPixmap(int(-pw / 2), int(-ph / 2), self._scaled_tail_pix)
                p.restore()

            p.drawPixmap(int(-pw / 2), int(-ph / 2), self._scaled_pix)

            # Live cursor-tracking pupils, dizzy fast-drag eyes & blinking
            eye_centers = [
                (-pw / 2 + pw * 0.2164, -ph / 2 + ph * 0.2762),
                (-pw / 2 + pw * 0.5965, -ph / 2 + ph * 0.2777),
            ]
            iris_r = max(5.0, pw * 0.082)
            pupil_r = iris_r * (0.64 if self._hovered else 0.56)
            shift_x = self._look_x * (iris_r * 0.42)
            shift_y = self._look_y * (iris_r * 0.34)

            for idx, (ex, ey) in enumerate(eye_centers):
                if self._dizzy_amt > 0.35:
                    # Cute dizzy/squinting '> <' eyes when shaken fast
                    p.setBrush(QColor(18, 20, 24, 235))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QPointF(ex, ey), iris_r * 1.05, iris_r * 0.95)
                    p.setPen(QPen(QColor(163, 230, 53, 245), max(2.0, iris_r * 0.24), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    s = iris_r * 0.52
                    if idx == 0:
                        p.drawLine(QPointF(ex - s, ey - s * 0.7), QPointF(ex + s * 0.6, ey))
                        p.drawLine(QPointF(ex + s * 0.6, ey), QPointF(ex - s, ey + s * 0.7))
                    else:
                        p.drawLine(QPointF(ex + s, ey - s * 0.7), QPointF(ex - s * 0.6, ey))
                        p.drawLine(QPointF(ex - s * 0.6, ey), QPointF(ex + s, ey + s * 0.7))
                    continue

                # Subtle glowing iris highlight
                iris_col = QColor(163, 230, 53, 85 if self._busy else 45)
                p.setBrush(iris_col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(ex, ey), iris_r * 0.92, iris_r * 0.88)

                # Moving dark pupil (or spinning spiral offset when slightly dizzy)
                px = ex + shift_x
                py = ey + shift_y
                p.setBrush(QColor(10, 12, 14, 235))
                p.drawEllipse(QPointF(px, py), pupil_r, pupil_r * 1.06)

                # Crisp white catchlight
                p.setBrush(QColor(255, 255, 255, 235))
                p.drawEllipse(
                    QPointF(px - pupil_r * 0.34, py - pupil_r * 0.36),
                    max(1.4, pupil_r * 0.28),
                    max(1.4, pupil_r * 0.28),
                )

                # Blinking upper eyelid
                if self._blink_amt > 0.02:
                    lid_h = iris_r * 2.15 * self._blink_amt
                    p.setBrush(QColor(24, 26, 31, 245))
                    p.drawRoundedRect(
                        QRectF(
                            ex - iris_r * 1.15,
                            ey - iris_r * 1.05,
                            iris_r * 2.3,
                            lid_h,
                        ),
                        iris_r * 0.6,
                        iris_r * 0.6,
                    )

            p.restore()

        # Draw glowing sparkle particles
        for sx, sy, _vx, _vy, life, max_life, size in self._sparks:
            alpha = int(220 * (life / max_life))
            p.setBrush(QColor(190, 242, 100, alpha))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(sx, sy), size, size)

    def enterEvent(self, event):
        self._hovered = True
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        super().leaveEvent(event)

    def _position_chat(self):
        screen = QApplication.primaryScreen().availableGeometry()
        cx = self.x() + self.width() - self.chat.width()
        cy = self.y() - self.chat.height() - 2
        cx = max(screen.left() + 8, min(cx, screen.right() - self.chat.width() - 8))
        if cy < screen.top() + 8:
            cy = self.y() + self.height() + 4
        self.chat.move(cx, cy)

    def toggle_chat(self):
        if self.chat.isVisible():
            self.chat.hide()
        else:
            self._position_chat()
            self.chat.show()
            self.chat.raise_()
            self.chat.activateWindow()
            self.chat.input_box.setFocus()

    def reset_session(self):
        if self.worker and self.worker.isRunning():
            return
        self.agent.reset()
        self.chat.clear_messages()

    def handle_send(self, prompt: str):
        if self.worker and self.worker.isRunning():
            return
        self._busy = True
        self._last_was_voice = False
        self._bounce_ticks = 12
        self.chat.add_message(prompt, is_user=True)
        self.chat.set_busy(True)

        self.worker = AgentWorker(self.agent, prompt)
        self.worker.status_changed.connect(self._on_status_changed)
        self.worker.confirm_requested.connect(self._on_confirm_requested)
        self.worker.finished_signal.connect(self._on_reply)
        self.worker.start()

    def handle_voice(self, wav_bytes: bytes):
        if self.worker and self.worker.isRunning():
            return
        self._busy = True
        self._last_was_voice = True
        self._bounce_ticks = 12
        self.chat.add_message("🎤 Voice instruction", is_user=True)
        self.chat.set_busy(True)

        self.worker = AgentWorker(self.agent, "", audio_bytes=wav_bytes)
        self.worker.status_changed.connect(self._on_status_changed)
        self.worker.confirm_requested.connect(self._on_confirm_requested)
        self.worker.finished_signal.connect(self._on_reply)
        self.worker.start()

    def handle_stop(self):
        if self.worker and self.worker.isRunning():
            self.chat.status_lbl.setText("Stopping...")
            self.chat.confirm_frame.hide()
            self.worker.request_cancel()

    def _on_status_changed(self, text: str):
        self.chat.status_lbl.setText(text[:28])

    def _on_confirm_requested(self, title: str, details: str):
        self.chat.status_lbl.setText("Confirm action")
        self.chat.confirm_lbl.setText(f"{title}\n{details}")
        self.chat.confirm_frame.show()
        self.chat.show()
        self.chat.raise_()

        def _finish(approved: bool):
            self.chat.confirm_frame.hide()
            self.chat.approve_btn.clicked.disconnect()
            self.chat.deny_btn.clicked.disconnect()
            self.chat.status_lbl.setText("Thinking...")
            if self.worker:
                self.worker.resolve_confirm(approved)

        self.chat.approve_btn.clicked.connect(lambda: _finish(True))
        self.chat.deny_btn.clicked.connect(lambda: _finish(False))

    def _on_wake_triggered(self):
        if self.worker and self.worker.isRunning():
            return
        self._bounce_ticks = 12
        if not self.chat.isVisible():
            self._position_chat()
            self.chat.show()
        self.chat.raise_()
        self.chat.activateWindow()
        self.chat.dot_lbl.setStyleSheet("color: #ef4444; font-size: 13px;")
        self.chat.status_lbl.setText("Listening...")
        threading.Thread(target=lambda: winsound.Beep(880, 90), daemon=True).start()

    def _on_wake_command(self, wav_bytes: bytes):
        self.wake_listener.set_paused(True)
        self.handle_voice(wav_bytes)

    def toggle_wake(self):
        self._wake_enabled = not self._wake_enabled
        self.wake_listener.set_paused(not self._wake_enabled)

    def _on_reply(self, ok: bool, text: str):
        self._busy = False
        self._bounce_ticks = 10
        self.chat.confirm_frame.hide()
        self.chat.set_busy(False)
        if self._wake_enabled:
            self.wake_listener.set_paused(False)
        self.chat.add_message(text, is_user=False)
        if self._tts_enabled and self._last_was_voice:
            speak_text_async(text, cute=self._cute_voice)

    def _show_radial(self):
        if self.radial.isVisible():
            self.radial.hide()
            return
        self._position_radial()
        self.radial.show()
        self.radial.raise_()

    def _position_radial(self):
        screen = QApplication.primaryScreen().availableGeometry()
        rx = self.x() + (self.width() - self.radial.width()) // 2
        ry = self.y() - 42
        rx = max(screen.left() + 6, min(rx, screen.right() - self.radial.width() - 6))
        ry = max(screen.top() + 6, ry)
        self.radial.move(rx, ry)

    def _on_radial_action(self, action: str):
        if action == "CHAT":
            self.toggle_chat()
        elif action == "TALK":
            if not self.chat.isVisible():
                self._position_chat()
                self.chat.show()
            self.chat.raise_()
            self.chat._on_mic_clicked()
        elif action == "FOCUS":
            screen = QApplication.primaryScreen().availableGeometry()
            fx = max(screen.left() + 8, min(self.x() + self.width() - self.focus_popup.width(), screen.right() - self.focus_popup.width() - 8))
            fy = max(screen.top() + 8, self.y() - self.focus_popup.height() - 10)
            self.focus_popup.move(fx, fy)
            self.focus_popup.show()
            self.focus_popup.raise_()
        elif action == "SETTINGS":
            self.settings_popup.load_from_config(self.agent.cfg, self._wake_enabled)
            screen = QApplication.primaryScreen().availableGeometry()
            sx = max(screen.left() + 8, min(self.x() + self.width() - self.settings_popup.width(), screen.right() - self.settings_popup.width() - 8))
            sy = max(screen.top() + 8, self.y() - self.settings_popup.height() - 10)
            self.settings_popup.move(sx, sy)
            self.settings_popup.show()
            self.settings_popup.raise_()
        elif action == "QUIT":
            self._quit_app()

    def _on_settings_applied(self):
        self.agent.reload_config()
        cfg = self.agent.cfg
        self._tts_enabled = bool(cfg.get("tts_enabled", True))
        self._cute_voice = bool(cfg.get("cute_voice", True))
        self._wake_enabled = bool(cfg.get("wake_enabled", True))
        self._wander_enabled = bool(cfg.get("wander_around", False))
        self._hide_fullscreen = bool(cfg.get("hide_in_fullscreen", True))
        if cfg.get("wake_words"):
            self.wake_listener.wake_words = cfg["wake_words"]
        self.wake_listener.set_paused(not self._wake_enabled)
        self._apply_pet_size(int(cfg.get("pet_size", 130)))
        self.focus_popup.set_minutes(int(cfg.get("focus_minutes", 25)))
        if cfg.get("nap_on_taskbar"):
            scr = QApplication.primaryScreen().availableGeometry()
            self.move(self.x(), scr.bottom() - self.height() - 2)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            self._drag_pos = gpos - self.frameGeometry().topLeft()
            self._last_drag_pt = gpos
            self._last_drag_ts = time.time()
            self._vx = 0.0
            self._vy = 0.0
            self._moved = False
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_radial()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            now = time.time()
            dt = max(0.008, now - self._last_drag_ts)
            if self._last_drag_pt is not None:
                dx = gpos.x() - self._last_drag_pt.x()
                dy = gpos.y() - self._last_drag_pt.y()
                self._vx = max(-22.0, min(22.0, (dx / dt) * 0.016))
                self._vy = max(-22.0, min(22.0, (dy / dt) * 0.016))
            self._last_drag_pt = gpos
            self._last_drag_ts = now
            self._moved = True
            self.move(gpos - self._drag_pos)
            if self.chat.isVisible():
                self._position_chat()
            if self.radial.isVisible():
                self._position_radial()
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._moved:
                self._vx = 0.0
                self._vy = 0.0
                self._bounce_ticks = 18
                self._spawn_sparks(7)
                self.radial.hide()
                self.toggle_chat()
            self._drag_pos = None
            event.accept()

    def _show_menu(self, pos: QPoint):
        menu = QMenu(self)
        toggle_act = QAction("Hide Chat" if self.chat.isVisible() else "Open Chat", self)
        toggle_act.triggered.connect(self.toggle_chat)
        menu.addAction(toggle_act)

        new_act = QAction("New Chat Session", self)
        new_act.triggered.connect(self.reset_session)
        menu.addAction(new_act)

        wake_label = f'Wake Word ("Hi Nyx"): {"On" if self._wake_enabled else "Off"}'
        wake_act = QAction(wake_label, self)
        wake_act.triggered.connect(self.toggle_wake)
        menu.addAction(wake_act)

        menu.addSeparator()
        quit_act = QAction("Quit Nyx", self)
        quit_act.triggered.connect(self._quit_app)
        menu.addAction(quit_act)

        menu.exec(pos)

    def _quit_app(self):
        self.wake_listener.stop()
        self.wake_listener.wait(1000)
        QApplication.quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Segoe UI", 10))
    if ASSET_CAT.exists():
        app.setWindowIcon(QIcon(str(ASSET_CAT)))

    nyx = NyxMascot()
    nyx.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
