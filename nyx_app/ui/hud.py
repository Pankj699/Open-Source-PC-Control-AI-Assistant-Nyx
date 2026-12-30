"""Nyx's HUD: one panel pinned above his head.

It follows him in real time and morphs between pages:

    bubble    what he just said (click it to open the chat)
    chat      the conversation
    settings  your name, the brain (Gemini, Groq, Ollama, …) with a Test button, switches
    memory    what he has learned about you
    confirm   "allow this?" before anything risky

Only one page shows at a time. Opening one smoothly reshapes the panel
instead of spawning a new window. A lime light runs around the border
(faster while he's thinking, red when he's asking for permission).

The window itself is a fixed, mostly transparent canvas; only the panel
is painted. On Windows, clicks on the transparent part fall through to
whatever is underneath.
"""
from __future__ import annotations

import html
import math
import random
import textwrap
import threading
import time

from PySide6.QtCore import (QEasingCurve, QElapsedTimer, QEvent, QPoint, QPointF,
                            QRectF, QVariantAnimation, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QKeySequence,
                           QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGraphicsOpacityEffect,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from . import theme
from . import seasons
from .seasons import SeasonParticle, SEASON_SPEC, current_season, newly_cleared, paint_particles, paint_surface_effect, spawn_particle, step_particles
from .. import hotkeys as HK
from .. import i18n
from .showcase import ShowPage
from .welcome import WelcomePage
from .. import providers as P
from ..voice import VOICES
from .cat_rig import Spring
from .theme import DIM_HEX, FAINT_HEX, LIME_HEX, TEXT_HEX

CANVAS_W, CANVAS_H = 460, 620
GAP = 4            # between the panel's pointer and Nyx's head
POINTER = 8


# =================================================================== widgets
class IconButton(QAbstractButton):
    def __init__(self, kind: str, size: int = 30, filled: bool = False, parent=None):
        super().__init__(parent)
        self.kind, self.filled, self.active = kind, filled, False
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        # Mouse-only controls: never take focus, so Space (e.g. in the
        # Ctrl+Alt+Space voice hotkey) can never "click" a focused button.
        self.setFocusPolicy(Qt.NoFocus)
        self._t = 0.0
        self._pulse = QTimer(self, interval=30, timeout=self._step)

    def set_active(self, on: bool) -> None:
        self.active = on
        self._pulse.start() if on else self._pulse.stop()
        self.update()

    def _step(self) -> None:
        self._t += 0.03
        self.update()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        c = r.center()
        hover = self.underMouse()
        if self.filled:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.ACC_LIGHT) if hover else theme.LIME)
            p.drawEllipse(r)
            theme.icon(p, self.kind, c, r.width() * 0.42, QColor(10, 10, 11))
            return
        if self.active:
            for k in range(2):
                ph = (self._t + k * 0.5) % 1.0
                p.setPen(QPen(theme.lime(0.7 * (1 - ph)), 1.4))
                p.setBrush(Qt.NoBrush)
                rr = r.width() / 2 * (0.7 + 0.35 * ph)
                p.drawEllipse(c, rr, rr)
        if hover or self.active:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 14))
            p.drawEllipse(r.adjusted(2, 2, -2, -2))
        col = theme.LIME if (self.active or (hover and self.kind != "close")) else \
            QColor(theme.DANGER_HEX) if (hover and self.kind == "close") else QColor("#9a9da5")
        theme.icon(p, self.kind, c, r.width() * 0.46, col)


class HoverFX(QWidget):
    """A soft highlight laid over any widget: fades in on hover, flashes on
    press, fades out on leave. Mouse events pass straight through."""

    def __init__(self, target: QWidget, radius: float = 9.0, strength: float = 1.0):
        super().__init__(target)
        self.target, self.radius, self.strength = target, radius, strength
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self._hover = Spring(0.0, 260, 0.9)
        self._press = Spring(0.0, 380, 0.9)
        self._timer = QTimer(self, interval=16, timeout=self._step)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._clock = QElapsedTimer()
        target.installEventFilter(self)
        self.resize(target.size())
        self.raise_()

    def eventFilter(self, obj, e) -> bool:
        t = e.type()
        if t == QEvent.Enter and obj.isEnabled():
            self._hover.target = 1.0
            self._go()
        elif t == QEvent.Leave:
            self._hover.target = 0.0
            self._go()
        elif t == QEvent.MouseButtonPress and obj.isEnabled():
            self._press.value, self._press.target = 1.0, 0.0
            self._go()
        elif t == QEvent.Resize:
            self.resize(obj.size())
        elif t == QEvent.EnabledChange and not obj.isEnabled():
            self._hover.target = 0.0
            self._go()
        return False

    def _go(self) -> None:
        self.raise_()
        if not self._timer.isActive():
            self._clock.restart()
            self._timer.start()

    def _step(self) -> None:
        dt = min(self._clock.restart() / 1000.0, 1 / 20) or 0.016
        self._hover.step(dt)
        self._press.step(dt)
        done = all(abs(sp.value - sp.target) < 0.003 and abs(sp.vel) < 0.02
                   for sp in (self._hover, self._press))
        if done:
            self._hover.value, self._press.value = self._hover.target, self._press.target
            self._timer.stop()
        self.update()

    def paintEvent(self, _e) -> None:
        h = max(0.0, min(1.0, self._hover.value))
        k = max(0.0, min(1.0, self._press.value))
        if h < 0.01 and k < 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(186, 226, 92, int((70 * h + 90 * k) * self.strength)), 1.0))
        p.setBrush(QColor(255, 255, 255, int((10 * h + 26 * k) * self.strength)))
        p.drawRoundedRect(r, self.radius, self.radius)


def hover_fx(root: QWidget) -> None:
    """Give every button and clickable row under `root` the hover highlight."""
    for w in [root] + root.findChildren(QWidget):
        if getattr(w, "_has_fx", False) or isinstance(w, HoverFX):
            continue
        name = w.objectName()
        if isinstance(w, QPushButton) and name in ("seg", "primary", "ghost"):
            radius = 7.0 if name == "seg" else 10.0
        elif name == "brainrow":
            radius = 11.0
        else:
            continue
        w._has_fx = True
        HoverFX(w, radius, 0.8 if name == "seg" else 1.0)


class Toggle(QAbstractButton):
    """A small pill switch with a sliding knob."""

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(34, 18)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = Spring(1.0 if checked else 0.0, 300, 0.7)
        self._hov = Spring(0.0, 260, 0.9)
        self._timer = QTimer(self, interval=16, timeout=self._step)
        self.toggled.connect(lambda on: (setattr(self._pos, "target", 1.0 if on else 0.0),
                                         self._timer.start()))

    def enterEvent(self, e) -> None:
        self._hov.target = 1.0
        self._timer.start()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hov.target = 0.0
        self._timer.start()
        super().leaveEvent(e)

    def _step(self) -> None:
        self._pos.step(0.016)
        self._hov.step(0.016)
        if all(abs(sp.value - sp.target) < 0.002 and abs(sp.vel) < 0.01
               for sp in (self._pos, self._hov)):
            self._timer.stop()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        v = max(0.0, min(1.0, self._pos.value))
        track = QColor(theme.LIME)
        track.setAlphaF(0.15 + 0.85 * v)
        off = QColor("#24262c")
        col = QColor(int(off.red() + (track.red() - off.red()) * v),
                     int(off.green() + (track.green() - off.green()) * v),
                     int(off.blue() + (track.blue() - off.blue()) * v))
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(0, 0, 34, 18), 9, 9)
        hov = max(0.0, min(1.0, self._hov.value))
        if hov > 0.01:                               # hover: a soft ring around the track
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(186, 226, 92, int(110 * hov)), 1.2))
            p.drawRoundedRect(QRectF(0.6, 0.6, 32.8, 16.8), 8.4, 8.4)
            p.setPen(Qt.NoPen)
        x = 9 + 16 * self._pos.value
        p.setBrush(QColor(10, 10, 11) if v > 0.5 else QColor("#9a9da5"))
        p.drawEllipse(QPointF(x, 9), 6.2, 6.2)


class StatusOrb(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self.mode = "online"
        self._t = 0.0
        self._timer = QTimer(self, interval=33, timeout=self._step)

    def showEvent(self, e):            # only animate while it's on screen
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _step(self) -> None:
        self._t += 0.033 * (3.2 if self.mode in ("thinking", "listening") else 1.0)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPointF(8, 8)
        base = QColor("#5a5d65") if self.mode == "offline" else theme.LIME
        ph = (self._t * 0.8) % 1.0
        p.setPen(QPen(theme.with_alpha(base, 0.55 * (1 - ph)), 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, 2.5 + 5 * ph, 2.5 + 5 * ph)
        p.setPen(Qt.NoPen)
        p.setBrush(base)
        p.drawEllipse(c, 2.8, 2.8)


class Field(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("field")

    def set_focus_look(self, on: bool) -> None:
        self.setProperty("focus", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)


class FocusLineEdit(QLineEdit):
    focus_changed = Signal(bool)
    tab_pressed = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._history: list[str] = []
        self._hist_idx: int = 0
        self._draft: str = ""
        self.slash_active = False

    def event(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.KeyPress and e.key() == Qt.Key_Tab and self.slash_active:
            self.tab_pressed.emit()
            e.accept()
            return True
        return super().event(e)

    def record_history(self, text: str) -> None:
        t = text.strip()
        if t and (not self._history or self._history[-1] != t):
            self._history.append(t)
        self._hist_idx = len(self._history)
        self._draft = ""

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Up and self._history:
            if self._hist_idx == len(self._history):
                self._draft = self.text()
            if self._hist_idx > 0:
                self._hist_idx -= 1
                self.setText(self._history[self._hist_idx])
                self.setCursorPosition(len(self.text()))
            e.accept()
            return
        if e.key() == Qt.Key_Down and self._history:
            if self._hist_idx < len(self._history) - 1:
                self._hist_idx += 1
                self.setText(self._history[self._hist_idx])
                self.setCursorPosition(len(self.text()))
            elif self._hist_idx == len(self._history) - 1:
                self._hist_idx = len(self._history)
                self.setText(self._draft)
                self.setCursorPosition(len(self.text()))
            e.accept()
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        self.focus_changed.emit(True)
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.focus_changed.emit(False)
        super().focusOutEvent(e)


def _field(widget: QWidget, *extra: QWidget) -> Field:
    f = Field()
    lay = QHBoxLayout(f)
    lay.setContentsMargins(12, 2, 4, 2)
    lay.setSpacing(4)
    lay.addWidget(widget, 1)
    for w in extra:
        lay.addWidget(w)
    if isinstance(widget, FocusLineEdit):
        widget.focus_changed.connect(f.set_focus_look)
    return f


def _caption(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setFont(theme.mono(7.2, spacing=125))
    lab.setStyleSheet(f"color: {DIM_HEX};")
    return lab


def _title(text: str, color: str = LIME_HEX) -> QLabel:
    lab = QLabel(text)
    lab.setFont(theme.mono(8.5, bold=True, spacing=140))
    lab.setStyleSheet(f"color: {color};")
    return lab


# ===================================================================== pages
class BubblePage(QWidget):
    clicked = Signal()

    def __init__(self, cat_name: str):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.label = QLabel(self)
        self.label.setWordWrap(True)
        self.label.setFont(theme.sans(10))
        self.label.setStyleSheet(f"color: {TEXT_HEX};")
        self._full = ""
        self._shown = 0
        self._typer = QTimer(self, interval=16, timeout=self._type)

    def set_text(self, text: str) -> tuple[int, int]:
        """Lay out for the full text; returns the page size it needs."""
        self._shown = 0
        return self.extend(text)

    def extend(self, text: str) -> tuple[int, int]:
        """Streaming: the text grew. Keep what's already typed, type the rest."""
        self._full = text
        fm = self.label.fontMetrics()
        width = min(260, max(90, fm.horizontalAdvance(text) + 6))
        self.label.setFixedWidth(width)
        self.label.setText(text)
        self.label.adjustSize()
        h = self.label.heightForWidth(width)
        self.label.setFixedHeight(h)
        self.label.move(16, 12)
        self.label.setText(text[: self._shown])
        self._typer.start()
        return width + 32, h + 24

    def _type(self) -> None:
        step = max(1, len(self._full) // 50)
        self._shown = min(len(self._full), self._shown + step)
        self.label.setText(self._full[: self._shown])
        if self._shown >= len(self._full):
            self._typer.stop()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.clicked.emit()


class TypingDots(QWidget):
    """Three dots that bounce in turn while Nyx is thinking."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(38, 14)
        self._t = 0.0
        self._timer = QTimer(self, interval=30, timeout=self._step)

    def showEvent(self, e):
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _step(self) -> None:
        self._t += 0.03
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for i in range(3):
            ph = (self._t * 2.2 - i * 0.18) % 1.0
            up = math.sin(min(ph, 0.5) * 2 * math.pi) if ph < 0.5 else 0.0
            p.setBrush(theme.lime(0.45 + 0.55 * max(0.0, up)))
            p.drawEllipse(QPointF(7 + i * 12, 8 - 3.2 * max(0.0, up)), 3, 3)


BUBBLE_CSS = {
    "cat": ("QFrame#bubble { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #1d1e24, stop:1 #16171b);"
            " border: 1px solid rgba(255,255,255,0.06); border-top-color: rgba(255,255,255,0.1);"
            " border-radius: 15px; border-bottom-left-radius: 5px; }"
            "QLabel { background: transparent; border: none; color: %s; }"
            % TEXT_HEX),
    "you": ("QFrame#bubble { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 %s, stop:1 %s);"
            " border-radius: 15px; border-bottom-right-radius: 5px; }"
            "QLabel { background: transparent; border: none; color: #141016; }"
            % (theme.ACC_LIGHT, theme.ACC_DARK)),
}


class Message(QWidget):
    """One chat bubble. (No per-bubble opacity effect: nesting it inside the
    HUD's own fade makes Qt's painter misbehave.)"""

    def __init__(self, who: str, text: str, max_width: int, full_text: str = "", timestamp: str | None = None):
        super().__init__()
        self.who = who
        self.full = full_text or text
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.label.setTextFormat(Qt.PlainText)
        self.bubble = None
        self.time_lbl = None
        if who == "system":
            self.label.setAlignment(Qt.AlignCenter)
            self.label.setFont(theme.mono(7, spacing=115))
            self.label.setStyleSheet(f"color: {FAINT_HEX}; padding: 4px;")
            lay.addWidget(self.label, 1)
        else:
            self.bubble = QFrame()
            self.bubble.setObjectName("bubble")
            self.bubble.setStyleSheet(BUBBLE_CSS[who])
            self.bubble.setMaximumWidth(max_width)
            bl = QVBoxLayout(self.bubble)
            bl.setContentsMargins(13, 8, 12, 6)
            bl.setSpacing(2)

            self.label.setFont(theme.sans(9.8))
            inner_max = max(120, max_width - 25)
            self.label.setMaximumWidth(inner_max)
            fm = self.label.fontMetrics()           # size for the whole reply up front
            self.label.setMinimumWidth(min(inner_max, max(54, fm.horizontalAdvance(full_text or text) + 10)))
            bl.addWidget(self.label)

            ts = time.strftime("%I:%M %p").lstrip("0") if timestamp is None else str(timestamp).strip()
            self.time_lbl = QLabel(ts)
            self.time_lbl.setAlignment(Qt.AlignRight | Qt.AlignBottom)
            self.time_lbl.setFont(theme.sans(7.6))
            ts_col = "rgba(20,16,22,0.58)" if who == "you" else "rgba(255,255,255,0.42)"
            self.time_lbl.setStyleSheet(f"color: {ts_col}; background: transparent; border: none; padding-top: 1px;")
            self.time_lbl.setVisible(bool(ts))
            bl.addWidget(self.time_lbl)

            if who == "you":
                lay.addStretch(1)
            lay.addWidget(self.bubble)
            if who == "cat":
                lay.addStretch(1)
        self.set_text(text)

    def set_text(self, text: str) -> None:
        self.label.setText(text)

    def arrive(self, gap: int) -> None:
        """A new bubble eases up into place instead of popping in. (Done with
        its margin, not an opacity effect: see the note above.)"""
        self._rise = QVariantAnimation(self, startValue=float(gap + 12), endValue=float(gap),
                                       duration=190, easingCurve=QEasingCurve.OutCubic)
        self._rise.valueChanged.connect(
            lambda v: self.setContentsMargins(0, int(round(v)), 0, 0))
        self._rise.start()


class Chip(QPushButton):
    """A one-tap suggestion in the empty chat."""

    def __init__(self, label: str, prompt: str):
        super().__init__(label.replace("&", "&&"))
        self.prompt = prompt
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(theme.sans(9))
        self.setFixedHeight(28)
        self.setStyleSheet(
            "QPushButton { background: #15171c; border: 1px solid #23262d; border-radius: 13px;"
            f" color: #c9ccd3; padding: 0 13px; font-family: {theme.SANS_CSS}; font-size: 9pt; }}"
            f"QPushButton:hover {{ border-color: {_rgba(LIME_HEX, 0.55)}; color: {LIME_HEX}; }}"
            f"QPushButton:pressed {{ background: {_rgba(LIME_HEX, 0.12)}; }}")
        HoverFX(self, 13.0, 0.7)


_SLASH_ACTIONS: list[tuple[str, str, str, object]] = [
    ("/ss", "Take device screenshot & open on PC", "prompt", "Take SS from the connected device and open in PC"),
    ("/adb", "Check connected ADB devices", "prompt", "Check how many adb devices are connected"),
    ("/pair", "Pair wireless ADB device (asks IP & code)", "ask", (
        "Share the wireless ADB IP:port and 6-digit pairing code (e.g. 192.168.0.14:33985, 653620):",
        "Connect device with pairing code {answer}",
    )),
    ("/connect", "Connect wireless ADB device (asks IP:port)", "ask", (
        "Share the wireless ADB IP:port to connect (e.g. 192.168.0.14:38541):",
        "Connect ADB device at {answer}",
    )),
    ("/install", "Install build APK (asks folder or .apk path)", "ask", (
        "Which build folder or .apk path should I install on the connected device? (You can also paste or drop the .apk)",
        "Install the APK from {answer} on the connected Android device (if {answer} is a folder, find the newest .apk inside it and install it).",
    )),
    ("/uninstall", "Uninstall app from device (pick from list)", "pick_app", (
        "Select an app to uninstall (or type its name):",
        "Uninstall {answer} from the connected Android device",
    )),
    ("/launch", "Launch or relaunch app (pick from list)", "pick_app", (
        "Select an app to launch (or type its name):",
        "Launch {answer} on the connected Android device",
    )),
    ("/clear", "Clear app data & restart (pick from list)", "pick_app", (
        "Select an app to clear data & restart (or type its name):",
        "Clear app data and restart {answer} on the connected Android device",
    )),
    ("/record", "Start device screen recording", "prompt", "Start screen recording on connected device"),
    ("/stoprec", "Stop recording & pull video to PC", "prompt", "Stop recording and pull video to PC"),
    ("/tablet", "Switch PC ↔ Tablet keyboard & mouse", "action", "tablet"),
    ("/timing", "Check Superworks current timing", "prompt", "Check my current timing on Superworks"),
    ("/open", "Open folder or file (asks name/path)", "ask", (
        "Which folder name or file path should I open?",
        "Find and open {answer}",
    )),
    ("/dm", "Send Superworks DM (asks person & message)", "ask", (
        "Who on Superworks should I message, and what should I say?",
        "Send Superworks DM: {answer}",
    )),
    ("/new", "Start a fresh chat", "action", "new"),
]


class SlashPopup(QFrame):
    """Inline quick-action & recent-prompt picker triggered by typing `/`."""

    picked = Signal(str, object)   # action_kind, payload

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(
            "SlashPopup { background: #14151a; border: 1px solid #2b2e37; border-radius: 12px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(0)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setMaximumHeight(228)
        self._scroll.setStyleSheet("background: transparent;")
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        self._lay = QVBoxLayout(inner)
        self._lay.setContentsMargins(2, 2, 2, 2)
        self._lay.setSpacing(2)
        self._scroll.setWidget(inner)
        outer.addWidget(self._scroll)
        self._items: list[tuple[str, str, str, object]] = []
        self._rows: list[QPushButton] = []
        self._idx = 0
        self.hide()

    def refresh(self, raw_text: str, history: list[str]) -> None:
        if not raw_text.startswith("/"):
            self.hide()
            return
        q = raw_text[1:].strip().lower()
        candidates: list[tuple[str, str, str, str]] = []
        seen: set[str] = set()
        for h in reversed(history):
            hs = h.strip()
            if not hs or hs in seen or hs.startswith("/"):
                continue
            seen.add(hs)
            short = hs.replace("\n", " ")
            if len(short) > 42:
                short = short[:39] + "…"
            candidates.append(("↺", short, "prompt", hs))
            if len(candidates) >= 5:
                break
        candidates.extend(_SLASH_ACTIONS)

        if q:
            cmd_prefix = [
                it for it in _SLASH_ACTIONS
                if it[0].lower().startswith("/" + q)
            ]
            other = [
                it for it in candidates
                if it not in cmd_prefix
                and (q in it[0].lower() or q in it[1].lower() or q in str(it[3]).lower())
            ]
            matched = cmd_prefix + other
        if not q:
            # Show built-in ADB & quick commands first, then up to 4 recent prompts
            matched = list(_SLASH_ACTIONS) + [c for c in candidates if c[0] == "↺"][:4]
        matched = matched[:16]
        if not matched:
            self.hide()
            return

        self._items = matched
        self._idx = 0
        while self._lay.count():
            w = self._lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._rows.clear()
        for i, (tag, desc, kind, payload) in enumerate(matched):
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setFixedHeight(28)
            btn.setFont(theme.mono(8.0))
            avail_w = max(180, (self.parentWidget().width() if self.parentWidget() else 280) - 52)
            fm = btn.fontMetrics()
            prefix = f"{tag:<10} "
            rem_w = max(60, avail_w - fm.horizontalAdvance(prefix))
            short_desc = fm.elidedText(desc, Qt.ElideRight, rem_w)
            btn.setText((prefix + short_desc).replace("&", "&&"))
            btn.clicked.connect(lambda _c=False, k=kind, p=payload: self.picked.emit(k, p))
            self._lay.addWidget(btn)
            self._rows.append(btn)
        self._apply_highlight()
        h = min(214, len(matched) * 30 + 10)
        self._scroll.setFixedHeight(h - 8)
        self.setFixedHeight(h)
        self.show()
        self._scroll.verticalScrollBar().setValue(0)
        self._scroll.horizontalScrollBar().setValue(0)

    def move_selection(self, delta: int) -> None:
        if not self._rows:
            return
        self._idx = (self._idx + delta) % len(self._rows)
        self._apply_highlight()
        self._scroll.ensureWidgetVisible(self._rows[self._idx], 0, 8)
        self._scroll.horizontalScrollBar().setValue(0)

    def current_item(self) -> tuple[str, object] | None:
        if 0 <= self._idx < len(self._items):
            _tag, _desc, kind, payload = self._items[self._idx]
            return kind, payload
        return None

    def _apply_highlight(self) -> None:
        for i, btn in enumerate(self._rows):
            sel = (i == self._idx)
            bg = "rgba(255,255,255,0.10)" if sel else "transparent"
            col = LIME_HEX if sel else TEXT_HEX
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background: {bg}; color: {col}; "
                f"border: none; border-radius: 7px; padding: 5px 8px; }}"
                f"QPushButton:hover {{ background: rgba(255,255,255,0.08); }}"
            )


class ChatPage(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mic_clicked = Signal()
    history_clicked = Signal()
    clear_clicked = Signal()
    close_clicked = Signal()
    attach_clicked = Signal()
    files_pasted = Signal(list)
    submitted_files = Signal(str, list)
    tablet_clicked = Signal()
    _apps_loaded = Signal(bool, object)

    def __init__(self, cat_name: str, starters: tuple[str, list] | None = None):
        super().__init__()
        self.cat_name = cat_name
        self.busy = False
        self.bubble_w = 236
        self._typing: tuple[Message, str, int] | None = None

        self.orb = StatusOrb()
        name = QLabel(cat_name)
        name.setFont(theme.sans(10.5, bold=True))
        self.name_lbl = name
        hist = IconButton("history", 26)
        hist.setToolTip("Old chats")
        hist.clicked.connect(self.history_clicked)
        self.history_btn = hist
        new = IconButton("refresh", 26)
        new.setToolTip("New conversation")
        new.clicked.connect(self.clear_clicked)
        close = IconButton("close", 26)
        close.setToolTip("Close")
        close.clicked.connect(self.close_clicked)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.orb)
        head.addWidget(name)
        head.addStretch()
        head.addWidget(hist)
        head.addWidget(new)
        head.addWidget(close)

        # conversation: real widgets in a scroll area (no HTML re-rendering)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self.rows = QVBoxLayout(inner)
        self.rows.setContentsMargins(0, 4, 6, 4)
        self.rows.setSpacing(0)
        self.rows.addStretch(1)
        # nothing said yet: a hint and a few things to try in one tap
        self.empty = QWidget()
        self._empty_lay = QVBoxLayout(self.empty)
        self._empty_lay.setContentsMargins(0, 0, 0, 14)
        self._empty_lay.setSpacing(7)
        self.hint = QLabel()
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setFont(theme.sans(9))
        self.hint.setStyleSheet(f"color: {FAINT_HEX}; padding-bottom: 3px;")
        self._empty_lay.addWidget(self.hint)
        self.chips: list[Chip] = []
        self.set_starters(*(starters or ("Ask me anything, or try one of these",
                                         [("What can you do?", "what can you do?")])))
        self.rows.addWidget(self.empty)
        self.dots_row = QWidget()
        dl = QHBoxLayout(self.dots_row)
        dl.setContentsMargins(0, 10, 0, 0)
        dots_bubble = QFrame()
        dots_bubble.setStyleSheet("QFrame { background: #141519; border: 1px solid #1e2025;"
                                  " border-radius: 13px; border-bottom-left-radius: 5px; }")
        db = QHBoxLayout(dots_bubble)
        db.setContentsMargins(10, 7, 10, 7)
        db.addWidget(TypingDots())
        dl.addWidget(dots_bubble)
        dl.addStretch(1)
        self.dots_row.hide()
        self.rows.addWidget(self.dots_row)
        self.scroll.setWidget(inner)
        self.scroll.verticalScrollBar().rangeChanged.connect(
            lambda _lo, hi: self.scroll.verticalScrollBar().setValue(hi))

        self.input = FocusLineEdit()
        self.input.setFont(theme.sans(10))
        self.input.setPlaceholderText(f"Message {cat_name}… (type / for quick actions)")
        self.input.returnPressed.connect(self._on_return_pressed)
        self.input.textChanged.connect(self._on_input_changed)
        self.input.tab_pressed.connect(self._on_tab_pressed)
        self.mic = IconButton("mic", 30)
        self.mic.setToolTip("Talk")
        self.mic.clicked.connect(self.mic_clicked)
        self.attach = IconButton("attach", 30)
        self.attach.setToolTip("Attach files")
        self.attach.clicked.connect(self.attach_clicked)
        self.input.installEventFilter(self)
        send = IconButton("send", 30, filled=True)
        send.setToolTip("Send")
        send.clicked.connect(self._on_action_btn)
        self.send_btn = send

        # staged attachments: chips above the input; sent only with the
        # user's next message, never automatically
        self._attached: list[str] = []
        self.attach_row = QWidget()
        self.attach_lay = QHBoxLayout(self.attach_row)
        self.attach_lay.setContentsMargins(0, 0, 0, 0)
        self.attach_lay.setSpacing(6)
        self.attach_row.hide()

        self.slash_popup = SlashPopup(self)
        self.slash_popup.picked.connect(self._run_slash_item)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 14, 14)
        lay.setSpacing(8)
        lay.addLayout(head)
        lay.addWidget(self.scroll, 1)
        lay.addWidget(self.slash_popup)
        lay.addWidget(self.attach_row)
        lay.addWidget(_field(self.input, self.attach, self.mic, send))

        self._typer = QTimer(self, interval=20, timeout=self._type_step)
        self._last_who = ""
        self._pending_ask_template: str | None = None
        self._apps_loaded.connect(self._on_apps_loaded)

    def set_cat_name(self, cat_name: str) -> None:
        self.cat_name = cat_name
        self.name_lbl.setText(cat_name)
        self.input.setPlaceholderText(f"Message {cat_name}… (type / for quick actions)")

    def _on_input_changed(self, text: str) -> None:
        self.slash_popup.refresh(text, self.input._history)
        self.input.slash_active = not self.slash_popup.isHidden()

    def _on_tab_pressed(self) -> None:
        if not self.slash_popup.isHidden():
            cur = self.slash_popup.current_item()
            if cur is not None and cur[0] in ("prompt", "fill"):
                self.slash_popup.hide()
                self.input.slash_active = False
                self.input.setText(cur[1])
                self.input.setCursorPosition(len(cur[1]))

    def _on_return_pressed(self) -> None:
        if not self.slash_popup.isHidden():
            cur = self.slash_popup.current_item()
            if cur is not None:
                self._run_slash_item(*cur)
                return
        self._send()

    def _run_slash_item(self, kind: str, payload: object) -> None:
        self.slash_popup.hide()
        self.input.slash_active = False
        if kind == "action":
            self.input.clear()
            self._pending_ask_template = None
            self.input.setPlaceholderText(f"Message {self.cat_name}… (type / for quick actions)")
            if payload == "tablet":
                self.tablet_clicked.emit()
            elif payload == "new":
                self.clear_clicked.emit()
            return
        if kind == "pick_app":
            question, template = payload  # type: ignore[misc]
            self.input.clear()
            self._pending_ask_template = str(template)
            self.add("cat", str(question), animate=False)
            self.input.setPlaceholderText("Pick an app above or type name…")
            self.input.setFocus()
            def _fetch():
                from ..tab_keyboard import list_installed_packages
                ok, res = list_installed_packages()
                self._apps_loaded.emit(ok, res)
            threading.Thread(target=_fetch, daemon=True).start()
            return
        if kind == "ask":
            question, template = payload  # type: ignore[misc]
            self.input.clear()
            self._pending_ask_template = str(template)
            self.add("cat", str(question), animate=True)
            self.input.setPlaceholderText("Type your answer…")
            self.input.setFocus()
            return
        if kind == "fill":
            s = str(payload)
            self.input.setText(s)
            self.input.setCursorPosition(len(s))
            self.input.setFocus()
            return
        # kind == "prompt": fill & send
        self.input.setText(str(payload))
        self._send()

    def _on_apps_loaded(self, ok: bool, res: object) -> None:
        if not self._pending_ask_template:
            return
        if not ok or not isinstance(res, list) or not res:
            self.add("system", str(res) if res else "No apps found — type app name below.", animate=False)
            return
        box = QFrame()
        box.setStyleSheet("QFrame { background: #14151a; border: 1px solid #262932; border-radius: 12px; }")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(8, 8, 8, 8)
        bl.setSpacing(5)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setMaximumHeight(min(175, len(res) * 32 + 6))
        sc.setStyleSheet("background: transparent;")
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(4)
        for pkg in res[:40]:
            short = pkg.rsplit(".", 1)[-1]
            lbl = f"{short}  ({pkg})" if short != pkg else pkg
            btn = QPushButton(lbl)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setFont(theme.sans(8.6))
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background: #1c1e24; color: {TEXT_HEX}; "
                f"border: 1px solid #282b34; border-radius: 8px; padding: 5px 10px; }}"
                f"QPushButton:hover {{ border-color: {_rgba(LIME_HEX, 0.65)}; color: {LIME_HEX}; }}"
            )
            btn.clicked.connect(lambda _c=False, p=pkg, w=box: self._pick_app_pkg(p, w))
            il.addWidget(btn)
        sc.setWidget(inner)
        bl.addWidget(sc)
        self.rows.insertWidget(self.rows.count() - 1, box)

    def _pick_app_pkg(self, pkg: str, box: QWidget) -> None:
        box.setEnabled(False)
        box.hide()
        self.input.setText(pkg)
        self._send()

    def set_starters(self, hint: str, chips: list[tuple[str, str]]) -> None:
        """The empty chat's hint and suggestions (in the chosen language)."""
        self.hint.setText(hint)
        for c in self.chips:
            self._empty_lay.removeWidget(c)
            c.deleteLater()
        self.chips = []
        for label, prompt in chips:
            chip = Chip(label, prompt)
            chip.clicked.connect(lambda _=False, text=prompt: self._suggest(text))
            self._empty_lay.addWidget(chip, 0, Qt.AlignHCenter)
            self.chips.append(chip)

    def _suggest(self, text: str) -> None:
        if not self.busy:
            self.submitted.emit(text)

    # status lives in the orb only: calm when idle, quick while thinking
    def set_status(self, mode: str) -> None:
        self.orb.mode = mode
        self.mic.set_active(mode == "listening")

    def add(self, who: str, text: str, animate: bool = True, timestamp: str | None = None) -> None:
        self._finish_typing()
        self.empty.hide()
        msg = Message(who, "" if (who == "cat" and animate) else text, self.bubble_w, text, timestamp=timestamp)
        gap = 3 if who == self._last_who and who != "system" else 10
        msg.setContentsMargins(0, gap, 0, 0)
        self._last_who = who
        self.rows.insertWidget(self.rows.count() - 1, msg)   # above the typing dots
        if animate and self.isVisible():
            msg.arrive(gap)
        if who == "cat" and animate:
            self._typing = (msg, text, 0)
            self._typer.start()

    def stream(self, text: str) -> None:
        """A reply that's still arriving: one bubble that grows as words come in."""
        if getattr(self, "_stream_msg", None) is None:
            self._finish_typing()
            self.empty.hide()
            self.dots_row.hide()
            msg = Message("cat", text, self.bubble_w, text)
            gap = 3 if self._last_who == "cat" else 10
            msg.setContentsMargins(0, gap, 0, 0)
            self._last_who = "cat"
            self.rows.insertWidget(self.rows.count() - 1, msg)
            if self.isVisible():
                msg.arrive(gap)
            self._stream_msg = msg
        msg = self._stream_msg
        msg.full = text
        fm = msg.label.fontMetrics()
        msg.label.setMinimumWidth(min(self.bubble_w, fm.horizontalAdvance(text) + 30))
        msg.set_text(text)

    def end_stream(self, final: str) -> bool:
        """The reply is complete. False if nothing was streamed (caller adds it)."""
        msg, self._stream_msg = getattr(self, "_stream_msg", None), None
        if msg is None:
            return False
        msg.full = final
        msg.set_text(final)
        return True

    def set_bubble_width(self, w: int) -> None:
        """Chat size changed: resize the bubbles already on screen too."""
        if w == self.bubble_w:
            return
        self.bubble_w = w
        for i in range(self.rows.count()):
            m = self.rows.itemAt(i).widget()
            if isinstance(m, Message) and m.who != "system":
                inner_max = max(120, w - 25)
                if m.bubble is not None:
                    m.bubble.setMaximumWidth(w)
                m.label.setMaximumWidth(inner_max)
                fm = m.label.fontMetrics()
                m.label.setMinimumWidth(min(inner_max, max(54, fm.horizontalAdvance(m.full) + 10)))

    def _type_step(self) -> None:
        if not self._typing:
            self._typer.stop()
            return
        msg, text, n = self._typing
        n = min(len(text), n + max(1, len(text) // 60))
        msg.set_text(text[:n])
        self._typing = (msg, text, n)
        if n >= len(text):
            self._typing = None
            self._typer.stop()

    def _finish_typing(self) -> None:
        if self._typing:
            msg, text, _ = self._typing
            msg.set_text(text)
            self._typing = None
            self._typer.stop()

    def clear(self) -> None:
        self._finish_typing()
        self._stream_msg = None
        for i in reversed(range(self.rows.count())):
            w = self.rows.itemAt(i).widget()
            if isinstance(w, Message):
                self.rows.removeWidget(w)
                w.deleteLater()
        self._last_who = ""
        self.empty.show()

    def texts(self) -> list[tuple[str, str]]:
        out = []
        for i in range(self.rows.count()):
            w = self.rows.itemAt(i).widget()
            if isinstance(w, Message):
                out.append((w.who, w.label.text()))
        return out

    def _on_action_btn(self) -> None:
        if self.busy:
            self.stop_clicked.emit()
        else:
            self._send()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.input.setEnabled(not busy)
        self.dots_row.setVisible(busy)
        self.send_btn.kind = "stop" if busy else "send"
        self.send_btn.setToolTip("Stop execution" if busy else "Send")
        self.send_btn.update()
        if not busy:
            self.input.setFocus()

    # ------------------------------------------------------------ attachments
    @property
    def attachments(self) -> list[str]:
        return list(self._attached)

    def add_attachments(self, paths) -> None:
        for p in paths or []:
            p = str(p)
            if p and p not in self._attached:
                self._attached.append(p)
        self._render_attachments()

    def clear_attachments(self) -> None:
        self._attached = []
        self._render_attachments()

    def _render_attachments(self) -> None:
        while self.attach_lay.count():
            item = self.attach_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for path in self._attached:
            chip = QWidget()
            row = QHBoxLayout(chip)
            row.setContentsMargins(8, 2, 4, 2)
            row.setSpacing(4)
            label = QLabel(path.replace("\\", "/").rsplit("/", 1)[-1][:30])
            label.setStyleSheet(f"color: {TEXT_HEX}; font-size: 8.5pt;")
            remove = IconButton("close", 16)
            remove.setToolTip("Remove attachment")
            remove.clicked.connect(lambda _c=False, p=path: self._drop_attachment(p))
            row.addWidget(label)
            row.addWidget(remove)
            chip.setStyleSheet(
                "QWidget { background: #26282e; border-radius: 9px; }")
            self.attach_lay.addWidget(chip)
        self.attach_lay.addStretch(1)
        self.attach_row.setVisible(bool(self._attached))

    def _drop_attachment(self, path: str) -> None:
        if path in self._attached:
            self._attached.remove(path)
            self._render_attachments()

    def _send(self) -> None:
        if self.busy:
            return
        text = self.input.text().strip()
        attached = list(self._attached)
        if attached:
            self.input.clear()
            self.clear_attachments()
            if self._pending_ask_template:
                tpl = self._pending_ask_template
                self._pending_ask_template = None
                self.input.setPlaceholderText(f"Message {self.cat_name}… (type / for quick actions)")
                self.submitted_files.emit(tpl.format(answer=text or ", ".join(attached)), attached)
            else:
                self.submitted_files.emit(text, attached)
        elif text:
            self.input.record_history(text)
            self.input.clear()
            if self._pending_ask_template:
                tpl = self._pending_ask_template
                self._pending_ask_template = None
                self.input.setPlaceholderText(f"Message {self.cat_name}… (type / for quick actions)")
                self.submitted.emit(tpl.format(answer=text))
            else:
                self.submitted.emit(text)

    def eventFilter(self, obj, event) -> bool:
        # Ctrl+V with files copied in Explorer attaches those files, instead
        # of trying to paste their (empty) text into the box.
        from PySide6.QtCore import QEvent, Qt as _Qt

        if obj is self.input and event.type() == QEvent.KeyPress:
            if not self.slash_popup.isHidden():
                if event.key() == _Qt.Key_Up:
                    self.slash_popup.move_selection(-1)
                    return True
                if event.key() == _Qt.Key_Down:
                    self.slash_popup.move_selection(1)
                    return True
                if event.key() == _Qt.Key_Escape:
                    self.slash_popup.hide()
                    self.input.slash_active = False
                    return True
            if (event.key() == _Qt.Key_V
                    and event.modifiers() & _Qt.ControlModifier):
                mime = QGuiApplication.clipboard().mimeData()
                if mime is not None and mime.hasUrls():
                    paths = [u.toLocalFile() for u in mime.urls() if u.toLocalFile()]
                    if paths:
                        self.files_pasted.emit(paths)
                        return True
                if mime is not None and mime.hasImage():
                    import tempfile
                    import time as _t

                    img = QGuiApplication.clipboard().image()
                    if not img.isNull():
                        tmp_p = (
                            tempfile.gettempdir().replace("\\", "/")
                            + f"/nyx_clip_{int(_t.time() * 1000)}.png"
                        )
                        if img.save(tmp_p, "PNG"):
                            self.files_pasted.emit([tmp_p])
                            return True
        return super().eventFilter(obj, event)


class Segmented(QWidget):
    """A row of pill buttons, one selected (like iOS segmented control).
    The selection highlight slides from the old choice to the new one."""
    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], value: str, small: bool = False):
        super().__init__()
        self.buttons: dict[str, QPushButton] = {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        pad = "padding: 3px 8px;" if small else ""
        for key, label in options:
            b = QPushButton(label)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            # the selected look is painted by the sliding pill, not the button
            b.setStyleSheet(f"QPushButton#seg {{ {pad} background: transparent;"
                            f" border: 1px solid transparent; }}"
                            f"QPushButton#seg:checked {{ background: transparent;"
                            f" border-color: transparent; color: {LIME_HEX}; }}")
            b.clicked.connect(lambda _c=False, k=key: self.set_value(k, emit=True))
            self.buttons[key] = b
            lay.addWidget(b)
        self._x, self._w = Spring(0, 320, 0.82), Spring(0, 320, 0.82)
        self._placed = False
        self._timer = QTimer(self, interval=16, timeout=self._step)
        self._timer.setTimerType(Qt.PreciseTimer)
        self.set_value(value)

    def _target(self) -> QRectF:
        b = self.buttons[self.value]
        return QRectF(b.geometry())

    def set_value(self, key: str, emit: bool = False) -> None:
        if key not in self.buttons:
            key = next(iter(self.buttons))
        self.value = key
        for k, b in self.buttons.items():
            b.setChecked(k == key)
        r = self._target()
        self._x.target, self._w.target = r.x(), r.width()
        if self._placed and self.isVisible():
            self._timer.start()
        else:
            self._snap()
        if emit:
            self.changed.emit(key)

    def _snap(self) -> None:
        r = self._target()
        self._x.value = self._x.target = r.x()
        self._w.value = self._w.target = r.width()
        self.update()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        QTimer.singleShot(0, self._snap)
        self._placed = True

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, self._snap)
        self._placed = True

    def _step(self) -> None:
        for sp in (self._x, self._w):
            sp.step(0.016)
        if all(abs(sp.value - sp.target) < 0.6 and abs(sp.vel) < 8 for sp in (self._x, self._w)):
            self._x.value, self._w.value = self._x.target, self._w.target
            self._timer.stop()
        self.update()

    def paintEvent(self, _e) -> None:
        if not self.buttons:
            return
        r = self._target()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor("#202228"), 1.0))
        p.setBrush(QColor("#111216"))
        rad = min(10.0, track.height() / 2)
        p.drawRoundedRect(track, rad, rad)
        pill = QRectF(self._x.value + 0.5, r.y() + 0.5, max(8.0, self._w.value) - 1,
                      r.height() - 1)
        p.setPen(QPen(QColor(LIME_HEX), 1.0))
        p.setBrush(QColor(186, 226, 92, 30))
        p.drawRoundedRect(pill, rad - 2, rad - 2)


class Card(QFrame):
    """A rounded group of settings rows with thin dividers (iOS-style)."""

    def __init__(self, title: str = ""):
        super().__init__()
        self.setObjectName("card")
        self.setStyleSheet(
            "QFrame#card { background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 rgba(255,255,255,0.045), stop:1 rgba(255,255,255,0.018));"
            " border: 1px solid rgba(255,255,255,0.055); border-top-color: rgba(255,255,255,0.09);"
            " border-radius: 14px; }")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(12, 4, 12, 4)
        self._lay.setSpacing(0)
        self.title = title
        self._rows = 0

    def add(self, w: QWidget) -> QWidget:
        if self._rows:
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background: rgba(255,255,255,0.05); border: none;")
            self._lay.addWidget(line)
            w._divider = line                  # hidden together with its row
        self._lay.addWidget(w)
        self._rows += 1
        return w


def _section(title: str) -> QLabel:
    lab = QLabel(title.upper())
    f = theme.sans(7.6)
    f.setWeight(QFont.DemiBold)
    f.setLetterSpacing(QFont.PercentageSpacing, 112)
    lab.setFont(f)
    lab.setStyleSheet("color: #6c707a; padding: 10px 4px 5px 6px;")
    return lab


def _row(label: str, widget: QWidget | None = None, hint: str = "") -> QWidget:
    w = QWidget()
    w.setMinimumHeight(40)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 7, 0, 7)
    lay.setSpacing(10)
    col = QVBoxLayout()
    col.setSpacing(1)
    lab = QLabel(label)
    lab.setStyleSheet(f"color: {TEXT_HEX}; font-size: 9.5pt; background: transparent;")
    col.addWidget(lab)
    if hint:
        h = QLabel(hint)
        h.setWordWrap(True)
        h.setStyleSheet(f"color: {DIM_HEX}; font-size: 8pt; background: transparent;")
        col.addWidget(h)
    lay.addLayout(col, 1)
    if widget is not None:
        lay.addWidget(widget, 0, Qt.AlignVCenter)
    return w


class InlineEdit(FocusLineEdit):
    """A borderless right-aligned text box that lives inside a settings row."""

    def __init__(self, text: str = "", placeholder: str = "", width: int = 150,
                 secret: bool = False):
        super().__init__(text)
        self.setPlaceholderText(placeholder)
        self.setFixedWidth(width)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setStyleSheet(f"QLineEdit {{ color: {LIME_HEX}; font-size: 9.5pt; padding: 2px 0; }}"
                           f"QLineEdit:focus {{ color: {TEXT_HEX}; }}")
        if secret:
            self.setEchoMode(QLineEdit.Password)


def _rgba(hex_: str, alpha: float) -> str:
    """'#bae25c', 0.13 -> 'rgba(186, 226, 92, 0.13)'. (Qt reads 8-digit hex as
    #AARRGGBB, not the web's #RRGGBBAA, so tints are spelled out.)"""
    c = QColor(hex_)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


class BrainOption(QWidget):
    """One brain in the picker: a radio dot, its name, one quiet word about it
    (free / paid / offline) and, on the right, "backup" if it would step in.
    Nothing else. The chosen one's key lives in a single row under the list."""
    picked = Signal(str)

    def __init__(self, name: str):
        super().__init__()
        self.name = name
        self.label = P.PRESETS[name]["label"]
        self.tag = P.TAG.get(name, P.PRESETS[name].get("tag", ""))
        self.selected = False
        self.note = ""
        self._hover = 0.0
        self._sel = 0.0
        self.setFixedHeight(31)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAccessibleName(self.label)
        self._hover_anim = QVariantAnimation(self, duration=140, easingCurve=QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._set_hover)
        self._sel_anim = QVariantAnimation(self, duration=200, easingCurve=QEasingCurve.OutBack)
        self._sel_anim.valueChanged.connect(self._set_sel)

    def _set_hover(self, v) -> None:
        self._hover = float(v)
        self.update()

    def _set_sel(self, v) -> None:
        self._sel = float(v)
        self.update()

    def _run(self, anim: QVariantAnimation, start: float, end: float) -> None:
        anim.stop()
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.start()

    def set_state(self, selected: bool, note: str, animate: bool = True) -> None:
        changed = selected != self.selected
        self.selected, self.note = selected, note
        if changed and animate and self.isVisible():
            self._run(self._sel_anim, self._sel, 1.0 if selected else 0.0)
        else:
            self._sel_anim.stop()
            self._sel = 1.0 if selected else 0.0
        self.update()

    def enterEvent(self, e) -> None:
        self._run(self._hover_anim, self._hover, 1.0)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._run(self._hover_anim, self._hover, 0.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.picked.emit(self.name)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        sel = max(0.0, min(1.2, self._sel))
        if self._hover > 0.01:                       # a soft wash under the cursor
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, int(13 * self._hover)))
            p.drawRoundedRect(r.adjusted(-6, 2, 6, -2), 8, 8)
        # radio
        c = QPointF(8.5, r.center().y())
        ring = QColor("#3d4049")
        lime = QColor(LIME_HEX)
        k = min(1.0, sel)
        ring = QColor(int(ring.red() + (lime.red() - ring.red()) * k),
                      int(ring.green() + (lime.green() - ring.green()) * k),
                      int(ring.blue() + (lime.blue() - ring.blue()) * k))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ring, 1.5))
        p.drawEllipse(c, 6.2, 6.2)
        if sel > 0.02:
            p.setPen(Qt.NoPen)
            p.setBrush(lime)
            p.drawEllipse(c, 3.3 * sel, 3.3 * sel)
        # name, then its one-word tag
        f = theme.sans(9.5)
        f.setWeight(QFont.DemiBold if self.selected else QFont.Normal)
        p.setFont(f)
        p.setPen(QColor(TEXT_HEX))
        x = 25.0
        p.drawText(QRectF(x, 0, r.width() - x, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.label)
        x += p.fontMetrics().horizontalAdvance(self.label) + 8
        p.setFont(theme.sans(8))
        p.setPen(QColor(DIM_HEX))
        p.drawText(QRectF(x, 1, r.width() - x, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.tag)
        if self.note:
            p.drawText(QRectF(0, 1, r.width() - 2, r.height()), Qt.AlignVCenter | Qt.AlignRight,
                       self.note)


class HotkeyButton(QPushButton):
    """Click, press the new shortcut, done. Esc cancels."""
    captured = Signal(str)            # 'ctrl+alt+k'
    capturing = Signal(bool)          # global hotkeys pause while you choose

    def __init__(self, value: str):
        super().__init__(HK.pretty(value))
        self.setObjectName("seg")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.value, self.listening = value, False
        self.clicked.connect(self._start)

    def set_value(self, value: str) -> None:
        self.value = value
        if not self.listening:
            self.setText(HK.pretty(value))

    def _start(self) -> None:
        self.listening = True
        self.setText("Press keys…  (Esc cancels)")
        self.setChecked(True)
        self.capturing.emit(True)
        self.window().activateWindow()
        self.setFocus()

    def _stop(self) -> None:
        self.listening = False
        self.setText(HK.pretty(self.value))
        self.capturing.emit(False)

    def focusOutEvent(self, e) -> None:
        if self.listening:
            self._stop()
        super().focusOutEvent(e)

    def keyPressEvent(self, e) -> None:
        if not self.listening:
            return super().keyPressEvent(e)
        key = e.key()
        if key == Qt.Key_Escape:
            self._stop()
            return
        if key in (Qt.Key_Control, Qt.Key_Alt, Qt.Key_Shift, Qt.Key_Meta, Qt.Key_AltGr):
            return                                   # wait for the real key
        m = e.modifiers()
        mods = {name for flag, name in ((Qt.ControlModifier, "ctrl"), (Qt.AltModifier, "alt"),
                                        (Qt.ShiftModifier, "shift"), (Qt.MetaModifier, "windows"))
                if m & flag}
        name = QKeySequence(key).toString() or e.text()
        if not name:
            return
        self.listening = False
        self.capturing.emit(False)
        self.captured.emit(HK.combo(mods, name))


class SettingsPage(QWidget):
    """Clean, grouped settings. Changes save automatically."""
    saved = Signal()
    hotkey_capture = Signal(bool)
    back = Signal()
    view_clipboard = Signal()
    _tested = Signal(bool, str)

    TABS = [("general", "General"), ("ai", "AI && Voice"), ("focus", "Focus")]

    def __init__(self, settings, tester):
        super().__init__()
        self.s = settings
        self.tester = tester          # callable(key) -> model name, raises on failure
        self.toggles: dict[str, Toggle] = {}
        self._loading = False

        back = IconButton("back", 26)
        back.setToolTip("Back")
        back.clicked.connect(self.back)
        title = QLabel("Settings")
        title.setFont(theme.sans(10.5, bold=True))
        self.saved_note = QLabel("")
        self.saved_note.setStyleSheet(f"color: {DIM_HEX}; font-size: 8pt;")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(back)
        top.addWidget(title)
        top.addStretch()
        top.addWidget(self.saved_note)

        self.tabbar = Segmented(self.TABS, "general", small=True)
        self.pages = QStackedWidget()
        self.tabbar.changed.connect(self._switch_tab)
        for key, _label in self.TABS:
            content = getattr(self, f"_tab_{key}")()
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            sc.setWidget(content)
            self.pages.addWidget(sc)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 12, 14)
        lay.setSpacing(10)
        lay.addLayout(top)
        lay.addWidget(self.tabbar)
        lay.addWidget(self.pages, 1)
        self._tested.connect(self._show_result)
        self._note_timer = QTimer(self, singleShot=True, timeout=lambda: self.saved_note.setText(""))

    def _switch_tab(self, key: str) -> None:
        """New tab fades in while drifting up a few pixels into place."""
        i = [t for t, _ in self.TABS].index(key)
        if i == self.pages.currentIndex():
            return
        self.pages.setCurrentIndex(i)
        page = self.pages.widget(i)
        inner = page.widget() if isinstance(page, QScrollArea) else page
        lay = inner.layout()
        eff = QGraphicsOpacityEffect(page)
        eff.setOpacity(0.0)
        page.setGraphicsEffect(eff)
        anim = QVariantAnimation(self)
        anim.setDuration(230)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def frame(v, eff=eff, lay=lay):
            eff.setOpacity(float(v))
            if lay is not None:
                lay.setContentsMargins(0, int(round(8 * (1 - float(v)))), 6, 0)

        def done(page=page, lay=lay):
            page.setGraphicsEffect(None)          # no effect left running once settled
            if lay is not None:
                lay.setContentsMargins(0, 0, 6, 0)
        anim.valueChanged.connect(frame)
        anim.finished.connect(done)
        anim.start(QVariantAnimation.DeleteWhenStopped)

    # ------------------------------------------------------------ building blocks
    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(4)
        return w, lay

    def _toggle(self, attr: str, label: str, hint: str = "") -> QWidget:
        tg = Toggle(bool(getattr(self.s, attr)))
        tg.toggled.connect(lambda on, a=attr: self._set(a, on))
        self.toggles[attr] = tg
        return _row(label, tg, hint)

    def _edit(self, attr: str, placeholder: str, width: int = 150, secret: bool = False,
              fallback: str = "") -> InlineEdit:
        e = InlineEdit(str(getattr(self.s, attr)), placeholder, width, secret)
        e.editingFinished.connect(lambda a=attr, w=e, fb=fallback:
                                  self._set(a, w.text().strip() or fb))
        setattr(self, f"edit_{attr}", e)
        return e

    def _set(self, attr: str, value) -> None:
        if self._loading or getattr(self.s, attr) == value:
            return
        setattr(self.s, attr, value)
        if attr in ("mcp_url", "mcp_key") and getattr(self.s, "mcp_servers", None):
            key = "url" if attr == "mcp_url" else "key"   # primary edits sync profile 0
            self.s.mcp_servers[0][key] = value
        try:
            self.s.save()
        except OSError:
            return
        self.saved_note.setText("Saved ✓")
        self._note_timer.start(1400)
        if attr in ("auto_fallback", "provider"):
            self._refresh_rows()
        self.saved.emit()

    # ------------------------------------------------------------ tabs
    def _tab_general(self) -> QWidget:
        w, lay = self._page()
        you = Card()
        you.add(_row("Your name", self._edit("user_name", "your name", fallback="friend")))
        self.lang_pick = Segmented([("English", "English"), ("Filipino", "Filipino"),
                                    ("Taglish", "Taglish")], self.s.language, small=True)
        self.lang_pick.changed.connect(lambda v: self._set("language", v))
        you.add(_row("Language", self.lang_pick))

        nyx = Card()
        self.avatar_pick = Segmented(
            [("spidyy", "Spidyy"), ("nyx", "Nyx")],
            getattr(self.s, "avatar", "spidyy"),
            small=True,
        )
        self.avatar_pick.changed.connect(self._set_avatar)
        nyx.add(_row("Avatar", self.avatar_pick))
        self.scale = QSlider(Qt.Horizontal)
        self.scale.setRange(70, 150)
        self.scale.setSingleStep(5)
        self.scale.setFixedWidth(120)
        self.scale.setCursor(Qt.PointingHandCursor)
        self.scale.setValue(int(round(self.s.scale * 100)))
        self.scale.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: 4px; background: #23252b; border-radius: 2px; }}"
            f"QSlider::sub-page:horizontal {{ background: {LIME_HEX}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ background: {LIME_HEX}; width: 14px; height: 14px;"
            f" margin: -6px 0; border-radius: 7px; }}"
            f"QSlider::handle:horizontal:hover {{ background: #d4f08e; width: 16px; height: 16px;"
            f" margin: -7px 0; border-radius: 8px; }}")
        self.scale.sliderReleased.connect(lambda: self._set("scale", self.scale.value() / 100))
        self.scale.valueChanged.connect(
            lambda v: None if self.scale.isSliderDown() else self._set("scale", v / 100))
        nyx.add(_row("Size", self.scale))
        nyx.add(self._toggle("wander", "Wander around"))
        nyx.add(self._toggle("dnd_fullscreen", "Hide in fullscreen"))
        nyx.add(self._toggle("morning_briefing", "Daily briefing"))
        nyx.add(self._toggle("seasonal_effect", "Seasonal effects", "Snow, rain, petals, and leaves by month"))

        priv = Card()
        priv.add(self._toggle("learn_enabled", "Learn from chats"))
        priv.add(self._toggle("clipboard_history", "Clipboard history",
                              "Remember what you copy, on this PC only"))
        view_clip_btn = QPushButton("View clipboard history")
        view_clip_btn.clicked.connect(self.view_clipboard)
        priv.add(view_clip_btn)
        notice = Toggle(bool(self.s.aware and self.s.react_activity))
        notice.toggled.connect(self._set_notice)
        self.notice_toggle = notice
        priv.add(_row("Notice what you're doing", notice, "App names only, never contents"))

        keys = Card()
        self.hotkey_btns: dict[str, HotkeyButton] = {}
        for label, attr in (("Chat", "hotkey_chat"), ("Talk", "hotkey_voice"),
                            ("Quick actions", "hotkey_quick"), ("Tablet keys", "hotkey_tablet")):
            b = HotkeyButton(getattr(self.s, attr))
            b.captured.connect(lambda c, a=attr: self._hotkey(a, c))
            b.capturing.connect(self.hotkey_capture)
            self.hotkey_btns[attr] = b
            keys.add(_row(label, b))
        self.hotkey_note = QLabel("")
        self.hotkey_note.setWordWrap(True)
        self.hotkey_note.setVisible(False)
        keys.add(self.hotkey_note)

        tab_card = Card()
        self.tab_mode_pick = Segmented(
            [("both", "Mouse + Keys"), ("keyboard", "Keys only"), ("mouse", "Mouse only")],
            getattr(self.s, "tablet_control_mode", "both"),
            small=True,
        )
        self.tab_mode_pick.changed.connect(lambda v: self._set("tablet_control_mode", v))
        tab_card.add(_row("When switched", self.tab_mode_pick))

        self.tab_sens = QSlider(Qt.Horizontal)
        self.tab_sens.setRange(20, 200)
        self.tab_sens.setSingleStep(5)
        self.tab_sens.setFixedWidth(120)
        self.tab_sens.setCursor(Qt.PointingHandCursor)
        self.tab_sens.setValue(int(round(float(getattr(self.s, "tablet_sensitivity", 0.6)) * 100)))
        self.tab_sens.setStyleSheet(self.scale.styleSheet())
        self.tab_sens.sliderReleased.connect(lambda: self._set("tablet_sensitivity", self.tab_sens.value() / 100))
        self.tab_sens.valueChanged.connect(
            lambda v: None if self.tab_sens.isSliderDown() else self._set("tablet_sensitivity", v / 100))
        tab_card.add(_row("Mouse speed", self.tab_sens))

        for title, card in (("YOU", you), (self.s.cat_name.upper(), nyx), ("PRIVACY", priv),
                            ("SHORTCUTS", keys), ("CONNECTED TABLET", tab_card)):
            lay.addWidget(_section(title))
            lay.addWidget(card)
        lay.addStretch()
        return w

    def _set_avatar(self, v: str) -> None:
        if self._loading:
            return
        self.s.avatar = v
        self.s.cat_name = "Spidyy" if v == "spidyy" else "Nyx"
        self.saved.emit()

    def _set_profile_enabled(self, idx: int, on: bool) -> None:
        if self._loading:
            return
        profiles = self.s.mcp_profiles()
        if idx >= len(profiles):
            return
        profiles[idx]["enabled"] = bool(on)
        self.s.mcp_servers = profiles
        if idx == 0:                       # keep the legacy primary fields in sync
            self.s.mcp_url = profiles[0]["url"]
            self.s.mcp_key = profiles[0]["key"]
        try:
            self.s.save()
        except OSError:
            return
        self.saved_note.setText("Saved ✓")
        self._note_timer.start(1400)
        self.saved.emit()

    def _set_notice(self, on: bool) -> None:
        """One switch for everything that looks at what you're doing: the active
        app, his reactions (props, typing along) and habit suggestions."""
        if self._loading:
            return
        self._loading = True
        self.s.aware = self.s.react_activity = self.s.suggestions = bool(on)
        self._loading = False
        try:
            self.s.save()
        except OSError:
            return
        self.saved_note.setText("Saved ✓")
        self._note_timer.start(1400)
        self.saved.emit()

    def _tab_ai(self) -> QWidget:
        w, lay = self._page()
        # one card: the brains as a plain list, then the chosen one's key
        brain = Card()
        picker = QWidget()
        pl = QVBoxLayout(picker)
        pl.setContentsMargins(0, 4, 0, 4)
        pl.setSpacing(0)
        self.brain_rows: dict[str, BrainOption] = {}
        names = P.ORDER + (["cloud"] if getattr(self.s, "cloud_url", "") else [])
        for name in names:
            row = BrainOption(name)
            row.picked.connect(self._pick_brain)
            self.brain_rows[name] = row
            pl.addWidget(row)
        brain.add(picker)

        self.key = InlineEdit("", "paste key", 138, secret=True)
        self.key.editingFinished.connect(self._key_edited)
        self.test_btn = QPushButton("Test")
        self.test_btn.setObjectName("seg")
        self.test_btn.setCursor(Qt.PointingHandCursor)
        self.test_btn.clicked.connect(self._test)
        keyrow = QWidget()
        kr = QHBoxLayout(keyrow)
        kr.setContentsMargins(0, 0, 0, 0)
        kr.setSpacing(6)
        kr.addWidget(self.key)
        kr.addWidget(self.test_btn)
        # "Groq key  [••••••] [Test]" and, under it, where to get one
        self.key_row = QWidget()
        kv = QVBoxLayout(self.key_row)
        kv.setContentsMargins(0, 8, 0, 9)
        kv.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.key_label = QLabel("Key")
        self.key_label.setStyleSheet(f"color: {TEXT_HEX}; font-size: 9.5pt; background: transparent;")
        top.addWidget(self.key_label, 1)
        top.addWidget(keyrow, 0, Qt.AlignVCenter)
        kv.addLayout(top)
        self.result = QLabel("")
        self.result.setOpenExternalLinks(True)
        self.result.setWordWrap(True)
        kv.addWidget(self.result)
        brain.add(self.key_row)

        voice = Card()
        voice.add(self._toggle("speak_replies", "Speak replies"))
        self.voice_pick = Segmented([(k, v[0]) for k, v in VOICES.items()] + [("windows", "Windows")],
                                    self.s.voice, small=True)
        self.voice_pick.changed.connect(lambda v: self._set("voice", v))
        self.voice_row = _row("Voice", self.voice_pick)
        voice.add(self.voice_row)
        self.cute_row = self._toggle("cute_voice", "Cute voice")
        voice.add(self.cute_row)
        self.toggles["speak_replies"].toggled.connect(self._voice_rows)
        from ..character import CURRENT
        voice.add(self._toggle("wake_word", f"“Hey {self.s.cat_name}”",
                               f"Talk to {CURRENT['pronouns'][1]} hands-free"))
        voice.add(self._toggle("wake_offline", "Offline wake word (Vosk)",
                               "No audio sent to Google to check for his name; needs the "
                               "small Vosk model in %APPDATA%\\Nyx\\models\\vosk-model-small-en-us-0.15"))

        control = Card()
        control.add(self._toggle("gui_automation", "GUI control",
                                 "Find and click buttons/inputs in apps by name"))
        control.add(self._toggle("phone_tools", "Phone tools (ADB)",
                                 "Notifications, file transfer, open/type on your Android phone"))
        control.add(_row("MCP server", self._edit("mcp_url", "https://mcp.superworks.com/mcp", 210)))
        control.add(_row("MCP key", self._edit("mcp_key", "paste MCP key", 210, secret=True)))
        control.add(_row("adb.exe path", self._edit("adb_path", "auto (PATH / C:\\platform-tools)", 210)))
        # extra MCP profiles (config.json → mcp_servers); primary edits above
        # stay in sync with profile 0 in _set()
        self.profile_toggles: dict[int, Toggle] = {}
        profiles = self.s.mcp_profiles()
        shown = profiles if self.s.mcp_servers else profiles[1:]
        for idx in range(len(profiles) - len(shown), len(profiles)):
            prof = profiles[idx]
            tg = Toggle(bool(prof["enabled"]))
            tg.toggled.connect(lambda on, i=idx: self._set_profile_enabled(i, on))
            self.profile_toggles[idx] = tg
            control.add(_row(prof["name"], tg, prof["url"][:48]))
        mcp_hint = QLabel("Extra MCP servers: add {name, url, key, enabled} entries "
                          "under mcp_servers in config.json, then toggle them here. "
                          "The server/key fields above are the first profile.")
        mcp_hint.setWordWrap(True)
        mcp_hint.setStyleSheet(f"color: {DIM_HEX}; font-size: 8pt;")
        control.add(mcp_hint)

        lay.addWidget(_section("BRAIN"))
        lay.addWidget(brain)
        lay.addWidget(_section("VOICE"))
        lay.addWidget(voice)
        lay.addWidget(_section("PC CONTROL & MCP"))
        lay.addWidget(control)
        self._voice_rows(self.s.speak_replies)
        lay.addStretch()
        self._show_brain()
        return w

    def _voice_rows(self, on: bool) -> None:
        """Voice choices only matter if he speaks."""
        for row in (self.voice_row, self.cute_row):
            row.setVisible(bool(on))
            if getattr(row, "_divider", None) is not None:
                row._divider.setVisible(bool(on))

    def _hotkey(self, attr: str, value: str) -> None:
        current = {a: getattr(self.s, a) for a in self.hotkey_btns}
        why = HK.check(value, attr, current)
        btn = self.hotkey_btns[attr]
        self.hotkey_note.setVisible(True)
        if why:
            btn.set_value(getattr(self.s, attr))
            self.hotkey_note.setText(why)
            self.hotkey_note.setStyleSheet(f"color: {theme.DANGER_HEX}; font-size: 8pt;"
                                           " padding: 2px 0 8px 0;")
            return
        btn.set_value(value)
        self.hotkey_note.setText(f"Saved: {HK.pretty(value)}")
        self.hotkey_note.setStyleSheet(f"color: {LIME_HEX}; font-size: 8pt; padding: 2px 0 8px 0;")
        self._set(attr, value)

    def _brain_status(self, name: str) -> str:
        """The one thing worth saying beside a brain that isn't the chosen
        one: whether it would step in if the chosen one runs out."""
        if name != self.s.provider and name in P.backups(self.s):
            return "backup"
        return ""

    def _show_brain(self, note: str = "", animate: bool = False) -> None:
        """Reflect the chosen brain: mark its row, and point the key row at it."""
        name = self.s.provider if self.s.provider in P.PRESETS else "gemini"
        pre = P.PRESETS[name]
        for n, row in self.brain_rows.items():
            row.set_state(n == name, self._brain_status(n), animate)
        self.key.setVisible(pre["needs_key"])
        self.key_label.setText(f"{pre['label']} key" if pre["needs_key"] else "No key needed")
        self.key.setText(self.s.key_for(name))
        verb = "Get a free key" if pre["tag"] == "free" else \
            "Get Ollama" if name == "ollama" else "Get a key"
        link = (f' · <a style="color:{LIME_HEX}; text-decoration:none" '
                f'href="{pre["key_url"]}">{verb} ↗</a>') if pre["key_url"] else ""
        self.result.setText(f'{html.escape(note or pre["key_hint"])}{link}')
        self.result.setStyleSheet(f"color: {DIM_HEX}; font-size: 8pt; background: transparent;")

    def _pick_brain(self, name: str) -> None:
        if name == self.s.provider:
            self._show_brain()
            return
        self._loading = True              # one save for both changes
        self.s.model = ""
        self._loading = False
        self._set("provider", name)
        self._show_brain(animate=True)

    def _key_edited(self) -> None:
        if self._loading:
            return
        key = self.key.text().strip()
        if key == self.s.key_for():
            return
        self.s.set_key(self.s.provider, key)
        try:
            self.s.save()
        except OSError:
            return
        self.saved_note.setText("Saved ✓")
        self._note_timer.start(1400)
        self._refresh_rows()
        self.saved.emit()

    def _refresh_rows(self) -> None:
        name = self.s.provider
        for n, row in getattr(self, "brain_rows", {}).items():
            row.set_state(n == name, self._brain_status(n))

    def _tab_focus(self) -> QWidget:
        w, lay = self._page()
        card = Card()
        self.focus_len = Segmented([(str(m), f"{m}") for m in (15, 25, 45, 50)],
                                   str(self.s.focus_minutes), small=True)
        self.focus_len.changed.connect(lambda v: self._set("focus_minutes", int(v)))
        self.break_len = Segmented([(str(m), f"{m}") for m in (5, 10, 15)],
                                   str(self.s.break_minutes), small=True)
        self.break_len.changed.connect(lambda v: self._set("break_minutes", int(v)))
        card.add(_row("Focus (min)", self.focus_len))
        card.add(_row("Break (min)", self.break_len))
        card.add(self._toggle("focus_nap", "Nap on the taskbar"))
        tip = QLabel("Start it from his right-click menu, or say “focus for 50 minutes”.")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color: {DIM_HEX}; font-size: 8pt; padding: 8px 4px;")
        lay.addWidget(_section("FOCUS TIMER"))
        lay.addWidget(card)
        lay.addWidget(tip)
        lay.addStretch()
        return w

    # ------------------------------------------------------------ behaviour
    def reload(self) -> None:
        self._loading = True
        try:
            self.edit_user_name.setText(str(self.s.user_name))
            self.notice_toggle.setChecked(bool(self.s.aware and self.s.react_activity))
            self.focus_len.set_value(str(self.s.focus_minutes))
            self.break_len.set_value(str(self.s.break_minutes))
            for attr, tg in self.toggles.items():
                tg.setChecked(bool(getattr(self.s, attr)))
            for attr in ("mcp_url", "mcp_key", "adb_path"):
                edit = getattr(self, f"edit_{attr}", None)
                if edit is not None:
                    edit.setText(str(getattr(self.s, attr, "")))
            profs = self.s.mcp_profiles()
            for idx, tg in getattr(self, "profile_toggles", {}).items():
                if idx < len(profs):
                    tg.setChecked(bool(profs[idx]["enabled"]))
            self._show_brain()
            self.voice_pick.set_value(self.s.voice)
            self.lang_pick.set_value(self.s.language)
            self.scale.setValue(int(round(self.s.scale * 100)))
            for attr, b in self.hotkey_btns.items():
                b.set_value(getattr(self.s, attr))
        finally:
            self._loading = False

    def _test(self) -> None:
        name = self.s.provider
        pre = P.PRESETS[name]
        key = self.key.text().strip()
        if pre["needs_key"] and not key:
            self._show_result(False, f"Paste your {pre['label']} key first.")
            return
        self._key_edited()
        model = self.s.model.strip()
        self.test_btn.setEnabled(False)
        self.result.setText("Testing…")

        def work():
            try:
                used = self.tester(name, key, model)
                self._tested.emit(True, f"Connected ✓  ({used})")
            except Exception as e:     # show the provider's own words
                detail = getattr(e, "detail", "") or str(e)
                kind = getattr(e, "kind", "")
                hint = {"auth": f"The key was rejected. Copy it again from {pre['label']}.",
                        "connection": ("Ollama isn't running. Open the Ollama app." if
                                       name == "ollama" else
                                       f"Can't reach {pre['label']}. Check the internet."),
                        "rate": "Limit reached for now. Try again in a minute.",
                        "model_missing": f"No {pre['label']} model is available."
                        }.get(kind, "")
                self._tested.emit(False, f"{hint}\n{detail[:220]}".strip())
        threading.Thread(target=work, daemon=True).start()

    def _show_result(self, ok: bool, text: str) -> None:
        self.test_btn.setEnabled(True)
        self.result.setText(html.escape(text).replace("\n", "<br>"))
        self.result.setStyleSheet(f"color: {LIME_HEX if ok else theme.DANGER_HEX}; "
                                  f"font-size: 8pt; background: transparent;")


class StudyPage(QWidget):
    """Quiz (pick an answer, see why) or flashcards (flip, next)."""
    back = Signal()

    def __init__(self):
        super().__init__()
        self.items: list[dict] = []
        self.mode = "quiz"
        self.i = 0
        self.score = 0
        self.answered = False
        self.flipped = False

        b = IconButton("back", 26)
        b.setToolTip("Back to chat")
        b.clicked.connect(self.back)
        self.title = QLabel("Study")
        self.title.setFont(theme.sans(10.5, bold=True))
        self.count = QLabel("")
        self.count.setStyleSheet(f"color: {DIM_HEX}; font-size: 8.5pt;")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(b)
        top.addWidget(self.title)
        top.addStretch()
        top.addWidget(self.count)

        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setStyleSheet("QFrame#card { background: #141519; border: 1px solid #23252b;"
                                " border-radius: 14px; }")
        self.q = QLabel()
        self.q.setWordWrap(True)
        self.q.setFont(theme.sans(10.5, bold=True))
        self.q.setStyleSheet(f"color: {TEXT_HEX}; background: transparent; border: none;")
        self.q.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.back_text = QLabel()
        self.back_text.setWordWrap(True)
        self.back_text.setFont(theme.sans(9.8))
        self.back_text.setStyleSheet(f"color: {LIME_HEX}; background: transparent; border: none;")
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(14, 14, 14, 14)
        cl.addWidget(self.q)
        cl.addWidget(self.back_text)
        cl.addStretch()

        self.opts: list[QPushButton] = []
        self.opt_box = QVBoxLayout()
        self.opt_box.setSpacing(6)
        for k in range(4):
            o = QPushButton()
            o.setObjectName("option")
            o.setCursor(Qt.PointingHandCursor)
            o.clicked.connect(lambda _c=False, k=k: self._pick(k))
            self.opts.append(o)
            self.opt_box.addWidget(o)
        self.why = QLabel()
        self.why.setWordWrap(True)
        self.why.setStyleSheet(f"color: {DIM_HEX}; font-size: 8.8pt;")

        self.prev_btn = QPushButton("BACK")
        self.prev_btn.setObjectName("ghost")
        self.prev_btn.clicked.connect(self._prev)
        self.next_btn = QPushButton("NEXT")
        self.next_btn.setObjectName("primary")
        self.next_btn.clicked.connect(self._next)
        nav = QHBoxLayout()
        nav.addWidget(self.prev_btn)
        nav.addStretch()
        nav.addWidget(self.next_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(8)
        lay.addLayout(top)
        lay.addWidget(self.card, 1)
        lay.addLayout(self.opt_box)
        lay.addWidget(self.why)
        lay.addLayout(nav)

    def load(self, items: list[dict], mode: str, title: str) -> None:
        self.items, self.mode = items, mode
        self.title.setText(title[:32] or "Study")
        self.i, self.score = 0, 0
        self._show()

    def _show(self) -> None:
        n = len(self.items)
        done = self.i >= n
        self.answered, self.flipped = False, False
        self.why.setText("")
        self.prev_btn.setVisible(self.mode == "cards" and 0 < self.i < n)
        if done:
            self.count.setText("")
            if self.mode == "quiz":
                pct = round(100 * self.score / max(1, n))
                msg = ("Purr-fect!" if pct == 100 else "Nice work!" if pct >= 70
                       else "Good start. Try again?")
                self.q.setText(f"{self.score} / {n} correct ({pct}%)\n\n{msg}")
            else:
                self.q.setText(f"You went through all {n} cards!")
            self.back_text.setText("")
            for o in self.opts:
                o.hide()
            self.next_btn.setText("AGAIN")
            return
        self.count.setText(f"{self.i + 1} / {n}")
        it = self.items[self.i]
        if self.mode == "quiz":
            self.q.setText(it["q"])
            self.back_text.setText("")
            for k, o in enumerate(self.opts):
                o.show()
                o.setEnabled(True)
                o.setProperty("state", "")
                o.setText(f"{'ABCD'[k]}   " + textwrap.fill(it['options'][k], 46)
                          .replace("\n", "\n      "))
                o.style().unpolish(o)
                o.style().polish(o)
            self.next_btn.setText("SKIP")
        else:
            for o in self.opts:
                o.hide()
            self.q.setText(it["front"])
            self.back_text.setText("")
            self.next_btn.setText("FLIP")

    def _pick(self, k: int) -> None:
        if self.answered or self.i >= len(self.items):
            return
        it = self.items[self.i]
        self.answered = True
        if k == it["answer"]:
            self.score += 1
        for j, o in enumerate(self.opts):
            o.setEnabled(False)
            o.setProperty("state", "right" if j == it["answer"] else
                          "wrong" if j == k else "")
            o.style().unpolish(o)
            o.style().polish(o)
        self.why.setText(("✓ " if k == it["answer"] else "✗ ") + (it.get("why") or ""))
        self.next_btn.setText("NEXT")

    def _next(self) -> None:
        if self.i >= len(self.items):              # AGAIN
            self.i, self.score = 0, 0
            self._show()
            return
        if self.mode == "cards" and not self.flipped:
            self.flipped = True
            self.back_text.setText(self.items[self.i]["back"])
            self.next_btn.setText("NEXT")
            return
        self.i += 1
        self._show()

    def _prev(self) -> None:
        if self.i > 0:
            self.i -= 1
            self._show()


class ConfirmPage(QWidget):
    answered = Signal(bool)

    def __init__(self, cat_name: str):
        super().__init__()
        self.cat_name = cat_name
        self.what = QLabel()
        self.what.setStyleSheet(f"color: {DIM_HEX};")
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setFont(theme.mono(8.5))
        self.detail.setStyleSheet("background: #060607; border: 1px solid #1d1f24;"
                                  " border-radius: 10px; padding: 10px;")
        deny = QPushButton("DENY")
        allow = QPushButton("ALLOW")
        allow.setObjectName("danger")
        deny.clicked.connect(lambda: self.answered.emit(False))
        allow.clicked.connect(lambda: self.answered.emit(True))
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(deny)
        row.addWidget(allow)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(_title("ALLOW THIS?", theme.DANGER_HEX))
        lay.addWidget(self.what)
        lay.addWidget(self.detail)
        lay.addStretch()
        lay.addLayout(row)
        self.deny = deny

    def set_request(self, text: str) -> None:
        self.what.setText(f"{html.escape(self.cat_name)} wants to:")
        self.detail.setText(text)


class ClipboardPage(QWidget):
    """Recent clipboard copies (only captured when the user opts in)."""
    back = Signal()
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        back = IconButton("back", 26)
        back.setToolTip("Back to chat")
        back.clicked.connect(self.back)
        title = QLabel("Clipboard history")
        title.setFont(theme.sans(10.5, bold=True))
        top = QHBoxLayout()
        top.addWidget(back)
        top.addWidget(title)
        top.addStretch()
        lay.addLayout(top)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        lay.addLayout(self.rows)
        lay.addStretch()

    def load(self, texts: list[str]) -> None:
        while self.rows.count():
            item = self.rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        if not texts:
            hint = QLabel("Nothing captured yet. Turn on clipboard history in "
                          "Settings → General → Privacy.")
            hint.setWordWrap(True)
            hint.setStyleSheet(f"color: {DIM_HEX}; font-size: 9pt;")
            self.rows.addWidget(hint)
            return
        for text in texts:
            one_line = " ".join(text.split())[:80]
            btn = QPushButton(one_line)
            btn.setStyleSheet("text-align: left; padding: 6px 8px;")
            btn.clicked.connect(lambda _c=False, t=text: self.picked.emit(t))
            self.rows.addWidget(btn)


class DashboardPage(QWidget):
    """Superworks status at a glance (fed over MCP by the controller)."""
    back = Signal()
    refresh_requested = Signal()

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        back = IconButton("back", 26)
        back.setToolTip("Back to chat")
        back.clicked.connect(self.back)
        title = QLabel("Superworks")
        title.setFont(theme.sans(10.5, bold=True))
        refresh = IconButton("refresh", 26)
        refresh.setToolTip("Refresh")
        refresh.clicked.connect(self.refresh_requested)
        top = QHBoxLayout()
        top.addWidget(back)
        top.addWidget(title)
        top.addStretch()
        top.addWidget(refresh)
        lay.addLayout(top)
        self.body = QLabel("Loading…")
        self.body.setWordWrap(True)
        self.body.setStyleSheet(f"color: {TEXT_HEX}; font-size: 9.5pt;")
        self.body.setAlignment(Qt.AlignTop)
        lay.addWidget(self.body)
        lay.addStretch()

    def set_body(self, text: str) -> None:
        self.body.setText(text or "Nothing to show.")


# ======================================================================= hud
SIZES = {"chat": (340, 400), "settings": (390, 520), "confirm": (340, 230),
         "study": (360, 470), "welcome": (384, 500), "show": (330, 390),
         "clipboard": (340, 400), "dashboard": (340, 300)}
CHAT_SIZES = {"small": (300, 330), "medium": (340, 400), "large": (420, 540)}


class Hud(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mic_clicked = Signal()
    history_clicked = Signal()
    clear_clicked = Signal()
    settings_saved = Signal()
    confirm_answered = Signal(bool)
    dashboard_refresh = Signal()
    view_clipboard = Signal()
    attach_clicked = Signal()
    files_pasted = Signal(list)
    submitted_files = Signal(str, list)
    tablet_clicked = Signal()
    _apps_loaded = Signal(bool, object)
    dropped = Signal(list)

    def __init__(self, cat, settings, memory, tester):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(theme.CSS)
        self.setFixedSize(CANVAS_W, CANVAS_H)
        self.setAcceptDrops(True)        # files can also be dropped on the panel
        self.cat = cat
        self.s = settings
        self.page = ""                       # "" = hidden
        self.below = False
        self.busy = False

        self.bubble = BubblePage(settings.cat_name)
        self.chat = ChatPage(settings.cat_name, i18n.chat_starters(settings))
        self.settings = SettingsPage(settings, tester)
        self.confirm = ConfirmPage(settings.cat_name)
        self.study = StudyPage()
        self.show_page = ShowPage()
        self.clipboard_page = ClipboardPage()
        self.dashboard = DashboardPage()
        self.welcome = WelcomePage(settings, tester)
        self.stack = QStackedWidget(self)
        self.pages = {"bubble": self.bubble, "chat": self.chat, "settings": self.settings,
                      "confirm": self.confirm, "study": self.study, "welcome": self.welcome,
                      "show": self.show_page, "clipboard": self.clipboard_page,
                      "dashboard": self.dashboard}
        for w in self.pages.values():
            self.stack.addWidget(w)
        self.fade = QGraphicsOpacityEffect(self.stack)
        self.fade.setOpacity(0.0)
        self.stack.setGraphicsEffect(self.fade)
        self._hud_season = current_season()
        self._hud_season_check_in = 60.0
        self._hud_season_alpha = 0.0
        self._hud_season_cover = 0.0
        self._hud_season_brush: list[list[float]] = []
        self._hud_season_particles: list[SeasonParticle] = []
        self._hud_swiped: list[SeasonParticle] = []
        self._hud_season_spawn = 0.0
        self._hud_cursor_pos: QPointF | None = None

        # wiring
        self.bubble.clicked.connect(lambda: self.open("chat"))
        self.chat.submitted.connect(self.submitted)
        self.chat.stop_clicked.connect(self.stop_clicked)
        self.chat.mic_clicked.connect(self.mic_clicked)
        self.chat.attach_clicked.connect(self.attach_clicked)
        self.chat.files_pasted.connect(self.files_pasted)
        self.chat.submitted_files.connect(self.submitted_files)
        self.chat.history_clicked.connect(self.history_clicked)
        self.chat.clear_clicked.connect(self.clear_clicked)
        self.chat.close_clicked.connect(self.close_panel)
        self.settings.back.connect(lambda: self.open("chat"))
        self.settings.saved.connect(self._saved)
        self.hotkey_capture = self.settings.hotkey_capture
        for page in (self.settings, self.welcome, self.chat, self.study, self.confirm,
                     self.show_page, self.clipboard_page, self.dashboard):
            hover_fx(page)                  # soft hover / press feedback everywhere
        self.study.back.connect(lambda: self.open("chat"))
        self.show_page.back.connect(lambda: self.open("chat"))
        self.clipboard_page.back.connect(lambda: self.open("chat"))
        self.clipboard_page.picked.connect(
            lambda t: (QGuiApplication.clipboard().setText(t), self.close_panel()))
        self.dashboard.back.connect(lambda: self.open("chat"))
        self.dashboard.refresh_requested.connect(self.dashboard_refresh)
        self.settings.view_clipboard.connect(self.view_clipboard)
        self.confirm.answered.connect(self._answer)
        self.welcome.finished.connect(self.close_panel)
        self.welcome.other_brains.connect(self._other_brains)
        self.welcome.try_prompt.connect(self._try_prompt)
        self.welcome.height_wanted.connect(
            lambda hh: self.page == "welcome" and self._show("welcome", (WelcomePage.WIDTH, hh)))

        # animation state
        self.w = Spring(40, 240, 0.72)
        self.h = Spring(16, 240, 0.72)
        self.alpha = Spring(0, 160, 1.0)
        self.content = Spring(0, 200, 1.0)
        self.target = (40, 16)
        self._prev_page = ""
        self._bubble_timer = QTimer(self, singleShot=True, timeout=self._bubble_done)
        self._clock = QElapsedTimer()
        self._clock.start()
        self._look = None                         # what was last painted (see _tick)
        self._t = 0.0
        self._frame = QTimer(self, interval=16, timeout=self._tick)
        self._frame.setTimerType(Qt.PreciseTimer)

    # ------------------------------------------------------------ public api
    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        if paths:
            self.dropped.emit(paths)
            e.acceptProposedAction()

    def is_open(self) -> bool:
        return self.page in ("chat", "settings", "confirm", "study", "welcome", "show",
                             "clipboard", "dashboard")

    def say(self, text: str, seconds: float | None = None) -> None:
        """Show a line above Nyx. If a panel is open, it goes in the chat."""
        if self.is_open():
            return
        w, h = self.bubble.set_text(text)
        self._show("bubble", (w, h))
        if seconds is None:
            seconds = min(max(3.5, len(text) / 14), 20.0)
        self._bubble_timer.start(int(seconds * 1000))

    def stream_bubble(self, text: str) -> None:
        """A streaming reply above his head: the bubble grows instead of
        restarting, and stays up until a few seconds after the last word."""
        if self.is_open():
            return
        if self.page != "bubble":
            self.say(text)
            return
        w, h = self.bubble.extend(text)
        self._show("bubble", (w, h))
        self._bubble_timer.start(int(min(max(3.5, len(text) / 14), 20.0) * 1000))

    def open(self, page: str) -> None:
        if page == "settings":
            self.settings.reload()
        self._bubble_timer.stop()
        if page == "chat":
            size = CHAT_SIZES.get(self.s.chat_size, CHAT_SIZES["medium"])
            self.chat.set_bubble_width(int(size[0] * 0.72))
        elif page == "welcome":
            size = (WelcomePage.WIDTH, self.welcome.wanted_height(self.welcome.steps.currentIndex()))
        else:
            size = SIZES[page]
        self._show(page, size)
        self.activateWindow()
        self.raise_()
        if page == "chat":
            self.chat.input.setFocus()

    def toggle_chat(self) -> None:
        if self.page == "chat":
            self.close_panel()
        else:
            self.open("chat")

    def close_panel(self) -> None:
        if self.page == "confirm":
            return                            # must be answered
        self._show("", (40, 16))

    def ask(self, text: str) -> None:
        self.confirm.set_request(text)
        self._prev_page = self.page if self.page not in ("", "bubble", "confirm") else ""
        self.open("confirm")
        self.confirm.deny.setFocus()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.chat.set_busy(busy)
        self.chat.set_status("thinking" if busy else "online")

    # ------------------------------------------------------------ internals
    def _show(self, page: str, size: tuple[int, int]) -> None:
        if page != self.page:
            self.content.value = 0.0          # fade the new page in once shaped
        self.page = page
        self.target = size
        self.w.target, self.h.target = size
        self.alpha.target = 1.0 if page else 0.0
        if page:
            self.stack.setCurrentWidget(self.pages[page])
            self.stack.setFixedSize(*size)
            self.setAttribute(Qt.WA_ShowWithoutActivating, page == "bubble")
            if not self.isVisible():
                self.w.value, self.h.value = 40, 16
                self.follow()
                self.show()
        self._frame.start()
        self._clock.restart()

    def _bubble_done(self) -> None:
        if self.page == "bubble":
            self._show("", (40, 16))

    def _try_prompt(self, text: str) -> None:
        """A "try saying" chip on the welcome's finish: open chat and send it."""
        self.open("chat")
        self.chat.input.setText(text)
        self.chat._send()

    def _other_brains(self) -> None:
        self.open("settings")
        self.settings.tabbar.set_value("ai", emit=True)

    def _saved(self) -> None:
        self.settings_saved.emit()        # auto-save: stay on the settings page

    def _answer(self, allowed: bool) -> None:
        self.confirm_answered.emit(allowed)
        back = self._prev_page
        if back:
            self.open(back)
        else:
            self._show("", (40, 16))

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            if self.page == "confirm":
                self.confirm.answered.emit(False)
            else:
                self.close_panel()
        else:
            super().keyPressEvent(e)

    def panel_rect(self) -> QRectF:
        w, h = max(20.0, self.w.value), max(10.0, self.h.value)
        anchor = self.mapFromGlobal(self.cat.head_anchor())
        scr = (QGuiApplication.screenAt(self.cat.head_anchor())
               or QGuiApplication.primaryScreen()).availableGeometry()
        lo = max(2.0, scr.left() - self.x() + 6.0)            # keep the whole panel on screen
        hi = min(CANVAS_W - w - 2.0, scr.right() - self.x() - w - 6.0)
        x = min(max(anchor.x() - w / 2, lo), max(lo, hi))
        if self.below:
            y = POINTER + 2
        else:
            y = CANVAS_H - h - POINTER - 2
        return QRectF(x, y, w, h)

    def follow(self) -> None:
        """Pin the canvas so the panel sits just above (or below) Nyx's head."""
        a = self.cat.head_anchor()
        scr = (QGuiApplication.screenAt(a) or QGuiApplication.primaryScreen()).availableGeometry()
        need = self.target[1] + POINTER + GAP + 6
        self.below = a.y() - need < scr.top()
        x = min(max(a.x() - CANVAS_W // 2, scr.left() - 40), scr.right() - CANVAS_W + 40)
        if self.below:
            y = self.cat.frameGeometry().bottom() - 4
        else:
            y = a.y() - CANVAS_H - GAP
        self.move(int(x), int(y))

    def _tick(self) -> None:
        dt = min(self._clock.restart() / 1000.0, 1 / 20)
        self._t += dt
        for s in (self.w, self.h, self.alpha):
            s.step(dt)
        settled = abs(self.w.value - self.target[0]) < 18 and abs(self.h.value - self.target[1]) < 18
        self.content.target = 1.0 if (self.page and settled) else 0.0
        self.content.step(dt)
        self.fade.setOpacity(max(0.0, min(1.0, self.content.value)) * max(0.0, min(1.0, self.alpha.value)))
        r = self.panel_rect()
        self.stack.move(int(r.x()), int(r.y()))
        self.follow()
        if not self.page and self.alpha.value < 0.02:
            self._hud_season_alpha = 0.0
            self._hud_season_cover = 0.0
            self._hud_season_brush.clear()
            self._hud_season_particles.clear()
            self._hud_swiped.clear()
            self._frame.stop()
            self.hide()
            return
        self._step_hud_season(dt, r, settled)
        # 60 fps while morphing, 30 once settled; and nothing is repainted
        # unless the panel actually looks different from the last frame
        moving = abs(self.w.vel) + abs(self.h.vel) > 4 or abs(self.alpha.vel) > 0.05
        season_anim = (
            self._hud_season_alpha > 0.01
            or self._hud_season_cover > 0.01
            or bool(self._hud_season_particles)
            or bool(self._hud_swiped)
            or bool(self._hud_season_brush)
        )
        want = 16 if (moving or bool(self._hud_season_brush) or bool(self._hud_swiped)) else 33
        if self._frame.interval() != want:
            self._frame.setInterval(want)
        season_look = (
            (
                self._hud_season,
                round(self._hud_season_alpha, 2),
                round(self._hud_season_cover, 2),
                round(self._t, 1) if season_anim else 0.0,
                len(self._hud_season_particles),
                len(self._hud_swiped),
                len(self._hud_season_brush),
            )
            if season_anim
            else None
        )
        look = (round(self.w.value, 1), round(self.h.value, 1), round(self.alpha.value, 3),
                self.mapFromGlobal(self.cat.head_anchor()).x(), self.below, self.page, season_look)
        if look != self._look:
            self._look = look
            self.update()

    def _hud_top_segment(self, r: QRectF) -> list[tuple[float, float]]:
        if r.width() <= 60:
            return []
        x0 = r.left() + 18.0
        x1 = r.right() - 18.0
        y_base = r.top() + 0.5
        steps = 32
        return [(x0 + (x1 - x0) * (i / steps), y_base) for i in range(steps + 1)]

    def _step_hud_season(self, dt: float, r: QRectF, settled: bool) -> None:
        self._hud_season_check_in -= dt
        if self._hud_season_check_in <= 0.0:
            self._hud_season_check_in = 60.0
            new_season = current_season()
            if new_season != self._hud_season:
                self._hud_season = new_season
                self._hud_season_cover = 0.0
                self._hud_season_particles.clear()

        wanted = bool(getattr(self.s, "seasonal_effect", True)) and self.is_open() and settled
        if wanted:
            self._hud_season_alpha = min(1.0, self._hud_season_alpha + dt * 1.4)
            self._hud_season_cover = min(1.0, self._hud_season_cover + dt * 0.42)
        else:
            self._hud_season_alpha = max(0.0, self._hud_season_alpha - dt * 2.2)
            self._hud_season_cover = max(0.0, self._hud_season_cover - dt * 1.8)

        kept_brush: list[list[float]] = []
        for pt in self._hud_season_brush:
            pt[2] = max(0.0, pt[2] - dt * 0.55)
            if pt[2] > 0.03:
                kept_brush.append(pt)
        self._hud_season_brush = kept_brush

        self._hud_cursor_pos = None
        if (self._hud_season_alpha > 0.01 or self._hud_season_cover > 0.01) and r.width() > 30:
            local = self.mapFromGlobal(QCursor.pos())
            if (r.left() - 28 <= local.x() <= r.right() + 28
                    and r.top() - 32 <= local.y() <= r.top() + 34):
                lx, ly = float(local.x()), float(local.y())
                self._hud_cursor_pos = QPointF(lx, ly)
                prev_stamps = list(self._hud_season_brush)
                new_stamp = [lx, ly, 1.0]
                if self._hud_season in ("autumn", "spring") and self._hud_season_cover > 0.12:
                    pts = self._hud_top_segment(r)
                    for cx, cy in newly_cleared(pts, prev_stamps, new_stamp, rad=26.0)[:4]:
                        self._hud_swiped.append(
                            spawn_particle(self._hud_season, cx - 2.0, cx + 2.0, cy, min(r.bottom(), r.top() + 85.0), k=1.0, burst=True)
                        )
                merged = False
                for pt in self._hud_season_brush:
                    if (pt[0] - lx) ** 2 + (pt[1] - ly) ** 2 < 225.0:
                        pt[0], pt[1], pt[2] = lx, ly, 1.0
                        merged = True
                        break
                if not merged:
                    self._hud_season_brush.append(new_stamp)
                    if len(self._hud_season_brush) > 20:
                        self._hud_season_brush.pop(0)

        spec = SEASON_SPEC[self._hud_season]
        if wanted and r.width() > 40:
            self._hud_season_spawn -= dt
            if self._hud_season_spawn <= 0.0 and len(self._hud_season_particles) < spec["max_hud"]:
                lo, hi = spec["spawn_hud"]
                self._hud_season_spawn = random.uniform(lo, hi)
                self._hud_season_particles.append(
                    spawn_particle(
                        self._hud_season,
                        r.left() + 12.0,
                        r.right() - 12.0,
                        r.top() - random.uniform(22.0, 42.0),
                        r.top() + 2.0,
                        k=1.0,
                    )
                )
        else:
            self._hud_season_spawn = 0.0

        self._hud_season_particles = step_particles(
            self._hud_season_particles,
            self._hud_season,
            dt,
            self._t,
            floor_y=r.top() + 2.0,
            top_y=r.top() - 44.0,
            cursor_pos=self._hud_cursor_pos,
            k=1.0,
            wanted=wanted,
            alpha=self._hud_season_alpha,
            brush_pts=self._hud_season_brush,
        )
        if self._hud_swiped:
            swipe_floor = min(r.bottom(), r.top() + 85.0)
            self._hud_swiped = step_particles(
                self._hud_swiped,
                self._hud_season,
                dt,
                self._t,
                floor_y=swipe_floor,
                top_y=r.top() - 10.0,
                cursor_pos=self._hud_cursor_pos,
                k=1.0,
                wanted=wanted,
                alpha=self._hud_season_alpha,
            )

    def _paint_hud_season(self, p: QPainter, r: QRectF) -> None:
        if self._hud_season_alpha <= 0.01 and not self._hud_season_particles and not self._hud_swiped:
            return
        alpha = max(0.0, min(1.0, self._hud_season_alpha * max(0.0, min(1.0, self.alpha.value))))
        segs = [self._hud_top_segment(r)]
        if segs[0] and self._hud_season_cover > 0.01 and alpha > 0.01:
            paint_surface_effect(
                p,
                segs,
                self._hud_season,
                self._hud_season_cover,
                alpha,
                self._t,
                brush_pts=self._hud_season_brush,
                cursor_pos=self._hud_cursor_pos,
                k=1.0,
                is_hud=True,
            )
        paint_particles(p, self._hud_season_particles, self._hud_season, alpha=alpha, floor_y=r.top() + 2.0, k=1.0)
        if self._hud_swiped:
            swipe_floor = min(r.bottom(), r.top() + 85.0)
            paint_particles(p, self._hud_swiped, self._hud_season, alpha=alpha, floor_y=swipe_floor, k=1.0)

    def paintEvent(self, _e) -> None:
        a = max(0.0, min(1.0, self.alpha.value))
        if a <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(a)
        r = self.panel_rect()
        path = QPainterPath()
        radius = min(16.0, r.height() / 2)
        path.addRoundedRect(r, radius, radius)
        # pointer toward Nyx's head
        anchor = self.mapFromGlobal(self.cat.head_anchor())
        px = min(max(anchor.x(), r.left() + 18), r.right() - 18)
        tri = QPainterPath()
        if self.below:
            tri.moveTo(px - POINTER, r.top() + 1)
            tri.lineTo(px, r.top() - POINTER)
            tri.lineTo(px + POINTER, r.top() + 1)
        else:
            tri.moveTo(px - POINTER, r.bottom() - 1)
            tri.lineTo(px, r.bottom() + POINTER)
            tri.lineTo(px + POINTER, r.bottom() - 1)
        tri.closeSubpath()
        shape = path.united(tri)
        theme.paint_matte(p, shape)
        self._paint_hud_season(p, r)

        if self.page == "confirm":               # asking before something risky: a still red edge
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(theme.with_alpha(theme.RED, 0.55), 1.2))
            p.drawPath(shape)


# ================================================================ radial menu
class RadialMenu(QWidget):
    """Icons that fan out in an arc above Nyx's head."""

    def __init__(self, items: list[tuple[str, str, object]]):
        super().__init__(None, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.items = items
        self.setFixedSize(260, 170)
        self.centre = QPointF(130, 150)
        self.radius = 92
        self.springs = [Spring(0, 260, 0.6) for _ in items]
        self.lift = [Spring(0, 380, 0.55) for _ in items]     # each icon swells under the cursor
        self.tip = Spring(0, 300, 1.0)                        # the label fades in / out
        self._tip_text = ""
        self._t = 0.0
        self.hover = -1
        self._picked = None                                   # chosen: fold away, then run it
        self._timer = QTimer(self, interval=16, timeout=self._step)

    def popup(self, head: QPoint) -> None:
        self._t, self.hover, self._picked = 0.0, -1, None
        for sp in (*self.springs, *self.lift, self.tip):
            sp.value = sp.vel = sp.target = 0.0
        self.follow(head)
        self.show()
        self._timer.start()

    def follow(self, head: QPoint) -> None:
        """Stay fanned out above his head wherever he is."""
        if self.isVisible() or not self._timer.isActive():
            self.move(int(head.x() - self.centre.x()), int(head.y() - self.centre.y() + 30))

    def hideEvent(self, e) -> None:
        self._timer.stop()                   # no animating a closed menu
        super().hideEvent(e)

    def _pos(self, i: int) -> QPointF:
        n = len(self.items)
        a = math.radians(-168 + 156 * (i / max(1, n - 1)))
        k = max(0.0, self.springs[i].value)
        return QPointF(self.centre.x() + math.cos(a) * self.radius * k,
                       self.centre.y() + math.sin(a) * self.radius * k)

    def _step(self) -> None:
        self._t += 0.016
        closing = self._picked is not None
        for i, s in enumerate(self.springs):
            if closing:
                s.target = 0.0
            elif self._t > i * 0.035:
                s.target = 1.0
            s.step(0.016 * (1.8 if closing else 1.0))
            self.lift[i].target = 1.0 if (i == self.hover and not closing) else 0.0
            self.lift[i].step(0.016)
        self.tip.target = 1.0 if (self.hover >= 0 and not closing) else 0.0
        self.tip.step(0.016)
        if closing and all(s.value < 0.06 for s in self.springs):
            run, self._picked = self._picked, None
            self.close()
            QTimer.singleShot(0, run)
            return
        moving = (any(abs(s.value - s.target) > 0.002 or abs(s.vel) > 0.01
                      for s in (*self.springs, *self.lift, self.tip)))
        if self._t > 1.0 and not moving:
            return                               # settled: no need to repaint 60x a second
        self.update()

    def _hit(self, pos: QPointF) -> int:
        for i in range(len(self.items)):
            c = self._pos(i)
            if (c.x() - pos.x()) ** 2 + (c.y() - pos.y()) ** 2 < 22 ** 2:
                return i
        return -1

    def mouseMoveEvent(self, e) -> None:
        hover = self._hit(e.position())
        if hover != self.hover:
            self.hover = hover
            if hover >= 0:
                self._tip_text = self.items[hover][1]
            self.update()
        self.setCursor(Qt.PointingHandCursor if self.hover >= 0 else Qt.ArrowCursor)

    def leaveEvent(self, e) -> None:
        self.hover = -1
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if self._picked is not None:
            return
        i = self._hit(e.position())
        if i < 0:
            self.close()
            return
        self._picked = self.items[i][2]          # the icons fold back in, then it runs
        self.lift[i].kick(-6)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i, (kind, label, _cb) in enumerate(self.items):
            k = max(0.0, min(1.0, self.springs[i].value))
            if k < 0.02:
                continue
            c = self._pos(i)
            hov = i == self.hover
            up = max(-0.3, min(1.3, self.lift[i].value))
            # under the cursor an icon swells and slides out a touch
            out = QPointF(c.x() - self.centre.x(), c.y() - self.centre.y())
            dist = math.hypot(out.x(), out.y()) or 1.0
            c = QPointF(c.x() + out.x() / dist * 3.5 * up, c.y() + out.y() / dist * 3.5 * up)
            r = 19 * (0.6 + 0.4 * k) * (1 + 0.14 * up)
            p.setOpacity(k)
            if up > 0.03:                            # soft lime halo
                g = QRadialGradient(c, r * 1.7)
                g.setColorAt(0.55, theme.lime(0.16 * min(1.0, up)))
                g.setColorAt(1.0, theme.lime(0.0))
                p.setPen(Qt.NoPen)
                p.setBrush(g)
                p.drawEllipse(c, r * 1.7, r * 1.7)
            path = QPainterPath()
            path.addEllipse(c, r, r)
            theme.paint_matte(p, path)
            a = max(0.0, min(1.0, up))
            p.setPen(QPen(theme.lime(0.25 + 0.65 * a), 1.0 + 0.3 * a))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, r, r)
            col = QColor(theme.DANGER_HEX) if (hov and kind == "power") else \
                theme.LIME if hov else QColor("#c9ccd3")
            theme.icon(p, kind, c, r * 0.95, col)
        tip = max(0.0, min(1.0, self.tip.value))
        if tip > 0.02 and self._tip_text:
            p.setOpacity(tip)
            label = self._tip_text
            p.setFont(theme.mono(7.5, bold=True, spacing=135))
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(label) + 18
            box = QRectF(self.centre.x() - w / 2, self.centre.y() - 34 + 4 * (1 - tip), w, 20)
            path = QPainterPath()
            path.addRoundedRect(box, 10, 10)
            theme.paint_matte(p, path)
            p.setPen(theme.LIME)
            p.drawText(box, Qt.AlignCenter, label)


class TabletModePill(QWidget):
    """Floating always-on-top indicator when PC keyboard is routed to the connected tablet."""

    switch_to_pc = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 10, 8)
        lay.setSpacing(10)
        self._label = QLabel("⌨ Tablet Keyboard ON")
        self._label.setStyleSheet(f"color: {LIME_HEX}; font-weight: 600; font-size: 12px; background: transparent;")
        self._btn = QPushButton("Switch to PC")
        self._btn.setCursor(Qt.PointingHandCursor)
        self._btn.setFocusPolicy(Qt.NoFocus)
        self._btn.setStyleSheet(
            f"QPushButton {{ background: rgba(255,255,255,0.10); color: {TEXT_HEX}; border: 1px solid rgba(255,255,255,0.16); "
            f"border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: rgba(255,255,255,0.18); }}"
        )
        self._btn.clicked.connect(self.switch_to_pc)
        lay.addWidget(self._label)
        lay.addWidget(self._btn)

    def show_for(self, device: str, hotkey: str, mode: str = "both") -> None:
        hk_disp = (hotkey or "ctrl+alt+t").upper().replace("+", " + ")
        tag = {"both": "⌨🖱 Tablet Control ON", "keyboard": "⌨ Tablet Keys ON", "mouse": "🖱 Tablet Mouse ON"}.get(mode, "⌨🖱 Tablet Control ON")
        self._label.setText(f"{tag}  •  {hk_disp}")
        self.adjustSize()
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.move(scr.center().x() - self.width() // 2, scr.top() + 14)
        self.show()
        self.raise_()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 16, 16)
        theme.paint_matte(p, path)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(theme.lime(0.65), 1.3))
        p.drawPath(path)


class TabletTouchOverlay(QWidget):
    """Translucent fullscreen capture surface forwarding relative HID mouse to Android tablet."""

    mouse_uhid_requested = Signal(int, int, int, int)  # dx, dy, buttons, wheel
    mouse_scroll_requested = Signal(float)
    keyevent_requested = Signal(int)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setCursor(Qt.BlankCursor)
        self._tab_w = 1920
        self._tab_h = 1200
        self._sensitivity = 0.6
        self._buttons = 0
        self._last_pos: QPoint | None = None
        self._ignoring_warp = False
        self._acc_dx = 0.0
        self._acc_dy = 0.0
        self._rem_x = 0.0
        self._rem_y = 0.0
        self._last_send_t = 0.0
        self._ripple_pos: QPoint | None = None
        self._ripple_alpha = 0.0
        self._ripple_timer = QTimer(self, interval=30, timeout=self._step_ripple)

    def show_for(self, tab_w: int, tab_h: int, sensitivity: float = 0.6) -> None:
        self._tab_w = max(320, int(tab_w))
        self._tab_h = max(320, int(tab_h))
        self._sensitivity = max(0.2, min(2.0, float(sensitivity)))
        self._buttons = 0
        self._acc_dx = self._acc_dy = 0.0
        self._rem_x = self._rem_y = 0.0
        self._last_send_t = 0.0
        scr = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(scr)
        self.show()
        center = self.rect().center()
        self._last_pos = center
        self._ignoring_warp = True
        QCursor.setPos(self.mapToGlobal(center))

    def _to_tablet(self, pos: QPoint) -> tuple[int, int]:
        w = max(1, self.width())
        h = max(1, self.height())
        tx = int(max(0, min(self._tab_w - 1, round((pos.x() / w) * self._tab_w))))
        ty = int(max(0, min(self._tab_h - 1, round((pos.y() / h) * self._tab_h))))
        return tx, ty

    def _trigger_ripple(self, pos: QPoint) -> None:
        self._ripple_pos = QPoint(pos)
        self._ripple_alpha = 1.0
        if not self._ripple_timer.isActive():
            self._ripple_timer.start()
        self.update()

    def _step_ripple(self) -> None:
        self._ripple_alpha = max(0.0, self._ripple_alpha - 0.12)
        if self._ripple_alpha <= 0.01:
            self._ripple_timer.stop()
            self._ripple_pos = None
        self.update()

    def mouseMoveEvent(self, e) -> None:
        pos = e.position().toPoint()
        if self._ignoring_warp:
            self._ignoring_warp = False
            self._last_pos = pos
            return
        if self._last_pos is None:
            self._last_pos = pos
            return
        dx = pos.x() - self._last_pos.x()
        dy = pos.y() - self._last_pos.y()
        self._last_pos = pos
        self._acc_dx += dx * self._sensitivity
        self._acc_dy += dy * self._sensitivity
        now = time.monotonic()
        if now - self._last_send_t >= 0.016:
            self._last_send_t = now
            tx = int(self._acc_dx + self._rem_x)
            ty = int(self._acc_dy + self._rem_y)
            self._rem_x = (self._acc_dx + self._rem_x) - tx
            self._rem_y = (self._acc_dy + self._rem_y) - ty
            self._acc_dx = 0.0
            self._acc_dy = 0.0
            if tx != 0 or ty != 0:
                self.mouse_uhid_requested.emit(tx, ty, self._buttons, 0)
        # Re-center if near screen edges (except top-center Switch to PC pill area)
        in_top_pill = (abs(pos.x() - self.width() // 2) < 220 and pos.y() < 75)
        if not in_top_pill and (pos.x() < 60 or pos.x() > self.width() - 60 or pos.y() < 60 or pos.y() > self.height() - 60):
            center = self.rect().center()
            self._ignoring_warp = True
            self._last_pos = center
            QCursor.setPos(self.mapToGlobal(center))

    def mousePressEvent(self, e) -> None:
        pos = e.position().toPoint()
        self._trigger_ripple(pos)
        if e.button() == Qt.LeftButton:
            self._buttons |= 1
            self.mouse_uhid_requested.emit(0, 0, self._buttons, 0)
        elif e.button() == Qt.RightButton:
            self._buttons |= 2
            self.mouse_uhid_requested.emit(0, 0, self._buttons, 0)
        elif e.button() == Qt.MiddleButton:
            self._buttons |= 4
            self.mouse_uhid_requested.emit(0, 0, self._buttons, 0)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._buttons &= ~1
        elif e.button() == Qt.RightButton:
            self._buttons &= ~2
        elif e.button() == Qt.MiddleButton:
            self._buttons &= ~4
        self.mouse_uhid_requested.emit(0, 0, self._buttons, 0)

    def wheelEvent(self, e) -> None:
        dy = e.angleDelta().y()
        if dy == 0:
            return
        self.mouse_scroll_requested.emit(dy / 120.0)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # Alpha-2 wash captures mouse events across the entire screen
        p.fillRect(self.rect(), QColor(0, 0, 0, 2))
        # Subtle lime border to indicate Tablet Control Mode is active
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(theme.lime(0.55), 2.0))
        p.drawRect(QRectF(1, 1, self.width() - 2, self.height() - 2))
        if self._ripple_pos is not None and self._ripple_alpha > 0.01:
            r = 8.0 + (1.0 - self._ripple_alpha) * 18.0
            p.setPen(QPen(theme.lime(self._ripple_alpha * 0.85), 2.0))
            p.drawEllipse(QPointF(self._ripple_pos), r, r)
