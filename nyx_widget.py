import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import wave
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(str(Path(__file__).resolve().parent / "nyx_crash.log"), "a", encoding="utf-8")
try:
    import faulthandler
    faulthandler.enable(file=sys.stderr, all_threads=True)
except Exception:
    pass

import sounddevice as sd
import keyboard
from PySide6.QtCore import QObject, QPoint, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu

IS_WIN = sys.platform == "win32"
if IS_WIN:
    import winsound
    import win32com.client
else:
    winsound = None
    win32com = None

from nyx_app.config import Settings
from nyx_app.tab_keyboard import TabletKeyboardBridge, get_tablet_screen_size
from nyx_app.ui import fonts
from nyx_app.ui.cat import CatWidget
from nyx_app.ui.hud import Hud, RadialMenu, TabletModePill, TabletTouchOverlay
from nyx_agent import (
    PROVIDERS,
    CONFIG_PATH,
    NyxAgent,
    get_gemini_api_key,
    load_config,
    test_provider_connection,
)
from wake_listener import WakeWordListener

APP_DIR = Path(__file__).resolve().parent
ASSET_ICO = APP_DIR / "assets" / "nyx.ico"


def _play_chime(freq: int = 880, ms: int = 120):
    if IS_WIN and winsound is not None:
        threading.Thread(target=lambda: winsound.Beep(freq, ms), daemon=True).start()
    else:
        QApplication.beep()


def speak_text_async(text: str, cute: bool = True):
    """Speak a reply aloud using Windows SAPI5 or Linux spd-say/espeak."""
    clean = re.sub(r"[`*_#>\[\]]+", "", text).strip()
    if not clean:
        return
    clean = clean[:400]

    def _run():
        try:
            if IS_WIN and win32com is not None:
                import pythoncom

                pythoncom.CoInitialize()
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                speaker.Rate = 2 if cute else 0
                speaker.Speak(clean)
            else:
                tts = shutil.which("spd-say") or shutil.which("espeak-ng") or shutil.which("espeak")
                if tts:
                    subprocess.run([tts, clean], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


class MemoryShim:
    """Minimal memory interface expected by Nyx's Hud & SettingsPage."""

    def __init__(self, settings: Settings):
        self._s = settings

    def count(self) -> int:
        return 0

    def facts(self) -> list[str]:
        return []

    def clear(self) -> None:
        pass


class AgentWorker(QThread):
    """Runs a NyxAgent turn in a background thread with Hud confirmation support."""

    finished_signal = Signal(bool, str)
    confirm_requested = Signal(str)
    status_changed = Signal(str)

    def __init__(
        self,
        agent: NyxAgent,
        prompt: str = "",
        audio_bytes: bytes | None = None,
        file_paths: list[str] | None = None,
    ):
        super().__init__()
        self.agent = agent
        self.prompt = prompt
        self.audio_bytes = audio_bytes
        self.file_paths = file_paths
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
        self.confirm_requested.emit(f"{title}\n{details}")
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
                file_paths=self.file_paths,
            )
            self.finished_signal.emit(True, reply)
        except Exception as exc:
            self.finished_signal.emit(False, f"Error: {exc}")


def sync_nyx_to_app_settings(cfg: dict) -> Settings:
    """Populate Nyx's Settings object from nyx_config.json."""
    s = Settings()
    avatar = (cfg.get("avatar") or "spidyy").lower()
    s.avatar = "spidyy" if avatar == "spidyy" else "nyx"
    s.cat_name = cfg.get("cat_name") or ("Spidyy" if s.avatar == "spidyy" else "Nyx")
    s.user_name = cfg.get("user_name", "")
    s.language = cfg.get("language", "English")
    s.scale = max(0.7, min(1.5, float(cfg.get("pet_size", 130)) / 130.0))
    s.wander = bool(cfg.get("wander_around", False))
    s.dnd_fullscreen = bool(cfg.get("hide_in_fullscreen", True))
    s.seasonal_effect = bool(cfg.get("seasonal_effect", cfg.get("winter_effect", True)))
    s.morning_briefing = bool(cfg.get("daily_briefing", False))
    s.learn_enabled = bool(cfg.get("learn_from_chats", True))

    prov = cfg.get("provider", "gemini")
    s.provider = prov if prov in PROVIDERS else "gemini"
    models = dict(cfg.get("models", {}))
    if cfg.get("gemini_model") and "gemini" not in models:
        models["gemini"] = cfg["gemini_model"]
    s.model = models.get(s.provider) or PROVIDERS[s.provider]["default_model"]

    keys = dict(cfg.get("api_keys", {}))
    if not keys.get("gemini"):
        gk = get_gemini_api_key(cfg)
        if gk:
            keys["gemini"] = gk
    s.keys = keys

    s.speak = bool(cfg.get("tts_enabled", True))
    s.cute_voice = bool(cfg.get("cute_voice", True))
    s.wake_word = bool(cfg.get("wake_enabled", True))
    s.focus_minutes = int(cfg.get("focus_minutes", 25))
    s.break_minutes = int(cfg.get("break_minutes", 5))
    s.focus_nap = bool(cfg.get("nap_on_taskbar", False))
    if cfg.get("hotkey_chat"):
        s.hotkey_chat = cfg["hotkey_chat"]
    if cfg.get("hotkey_voice"):
        s.hotkey_voice = cfg["hotkey_voice"]
    if cfg.get("hotkey_quick"):
        s.hotkey_quick = cfg["hotkey_quick"]
    if cfg.get("hotkey_tablet"):
        s.hotkey_tablet = cfg["hotkey_tablet"]
    if cfg.get("tablet_control_mode") in ("both", "keyboard", "mouse"):
        s.tablet_control_mode = cfg["tablet_control_mode"]
    if cfg.get("tablet_sensitivity") is not None:
        s.tablet_sensitivity = max(0.2, min(2.0, float(cfg["tablet_sensitivity"])))
    s.mcp_url = cfg.get("superworks_mcp_url", "")
    s.mcp_key = cfg.get("superworks_api_key", "")
    s.onboarded = True
    return s


def sync_app_settings_to_nyx(s: Settings) -> None:
    """Persist Nyx's Settings changes back into nyx_config.json."""
    cfg = load_config()
    cfg["avatar"] = getattr(s, "avatar", "spidyy")
    cfg["cat_name"] = s.cat_name
    cfg["user_name"] = s.user_name
    cfg["language"] = s.language
    cfg["pet_size"] = int(round(s.scale * 130))
    cfg["wander_around"] = bool(s.wander)
    cfg["hide_in_fullscreen"] = bool(s.dnd_fullscreen)
    cfg["seasonal_effect"] = bool(s.seasonal_effect)
    cfg["daily_briefing"] = bool(s.morning_briefing)
    cfg["learn_from_chats"] = bool(s.learn_enabled)

    cfg["provider"] = s.provider
    models = dict(cfg.get("models", {}))
    if s.model:
        models[s.provider] = s.model
    cfg["models"] = models
    if s.provider == "gemini" and s.model:
        cfg["gemini_model"] = s.model
    cfg["api_keys"] = dict(s.keys)

    cfg["tts_enabled"] = bool(s.speak)
    cfg["cute_voice"] = bool(s.cute_voice)
    cfg["wake_enabled"] = bool(s.wake_word)
    cfg["focus_minutes"] = int(s.focus_minutes)
    cfg["break_minutes"] = int(s.break_minutes)
    cfg["nap_on_taskbar"] = bool(s.focus_nap)
    cfg["hotkey_chat"] = s.hotkey_chat
    cfg["hotkey_voice"] = s.hotkey_voice
    cfg["hotkey_quick"] = s.hotkey_quick
    cfg["hotkey_tablet"] = s.hotkey_tablet
    cfg["tablet_control_mode"] = getattr(s, "tablet_control_mode", "both")
    cfg["tablet_sensitivity"] = float(getattr(s, "tablet_sensitivity", 0.6))
    if s.mcp_url:
        cfg["superworks_mcp_url"] = s.mcp_url
    if s.mcp_key:
        cfg["superworks_api_key"] = s.mcp_key

    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


class NyxController(QObject):
    """Wires Nyx's CatWidget, Hud, and RadialMenu to NyxAgent + WakeWordListener."""

    _hotkey_fired = Signal(str)

    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.agent = NyxAgent()
        self.settings = sync_nyx_to_app_settings(self.agent.cfg)
        self._active_avatar = getattr(self.settings, "avatar", "spidyy")
        self.memory = MemoryShim(self.settings)

        self.cat = CatWidget(self.settings.scale, can_wander=lambda: bool(self.settings.wander))
        self.cat.set_avatar(getattr(self.settings, "avatar", "spidyy"))
        self.cat.set_seasonal_enabled(bool(self.settings.seasonal_effect))
        self.hud = Hud(self.cat, self.settings, self.memory, self._test_provider)
        self.cat.set_hud_open(self.hud.is_open())
        self._menu: RadialMenu | None = None
        self.tab_kb = TabletKeyboardBridge()
        self.tab_overlay = TabletTouchOverlay()
        self.tab_overlay.mouse_uhid_requested.connect(self.tab_kb.send_mouse_uhid)
        self.tab_overlay.mouse_scroll_requested.connect(self.tab_kb.send_mouse_scroll)
        self.tab_overlay.keyevent_requested.connect(self.tab_kb.send_keyevent)
        self.tab_pill = TabletModePill()
        self.tab_pill.switch_to_pc.connect(self.toggle_tablet_keyboard)

        self.worker: AgentWorker | None = None
        self._retired_workers: list[AgentWorker] = []
        self._last_was_voice = False
        self._is_recording = False
        self._audio_chunks: list[bytes] = []
        self._audio_stream = None

        # Wire Nyx Hud signals -> NyxAgent
        self.hud.submitted.connect(self.handle_send)
        self.hud.submitted_files.connect(self.handle_send_files)
        self.hud.attach_clicked.connect(self.handle_attach)
        self.hud.files_pasted.connect(self.handle_files_added)
        self.hud.dropped.connect(self.handle_files_added)
        self.hud.stop_clicked.connect(self.handle_stop)
        self.hud.mic_clicked.connect(self.toggle_talk)
        self.hud.history_clicked.connect(self.show_history_menu)
        self.hud.clear_clicked.connect(self.reset_session)
        self.hud.chat.tablet_clicked.connect(self.toggle_tablet_keyboard)
        self.hud.settings_saved.connect(self._on_settings_saved)
        self.hud.confirm_answered.connect(self._on_confirm_answered)
        self.hud.settings.hotkey_capture.connect(self._on_hotkey_capture)
        self._hotkey_fired.connect(self._on_hotkey_action)
        self._registered_hotkeys: list = []
        self._register_hotkeys()

        # Wire CatWidget interactions
        self.cat.clicked.connect(self.toggle_chat)
        self.cat.menu_requested.connect(self.show_radial_menu)

        # Focus timer state
        self._focus_secs = 0
        self._focus_timer = QTimer(self)
        self._focus_timer.timeout.connect(self._tick_focus)

        # Auto-nap after 60s of inactivity + sync snow suppression with HUD visibility
        self._nap_timer = QTimer(self)
        self._nap_timer.setSingleShot(True)
        self._nap_timer.timeout.connect(self._go_to_nap)
        self._snow_sync_timer = QTimer(self)
        self._snow_sync_timer.timeout.connect(self._sync_snow_state)
        self._snow_sync_timer.start(200)
        self._touch_activity()

        # Offline Vosk wake-word listener
        self.wake_listener = WakeWordListener(self.agent.cfg.get("wake_words"))
        self.wake_listener.woke_up.connect(self._on_wake_triggered)
        self.wake_listener.command_recorded.connect(self._on_wake_command)
        self.wake_listener.start()
        if not self.settings.wake_word:
            self.wake_listener.set_paused(True)

        # Position cat in bottom-right corner
        scr = QApplication.primaryScreen().availableGeometry()
        self.cat.move(scr.right() - self.cat.width() - 20, scr.bottom() - self.cat.height() + 4)
        self.cat.show()

        saved = self.agent.get_saved_turns()
        if saved:
            for item in saved:
                who = "you" if item.get("role") == "user" else "cat"
                txt = item.get("text", "")
                self.hud.chat.add(who, txt, animate=False, timestamp=item.get("ts", ""))
                if who == "you" and txt and not txt.startswith("🎤"):
                    self.hud.chat.input.record_history(txt)
        else:
            self.hud.chat.add(
                "cat",
                "Hey! Ask me to open a folder or URL, check ADB devices, or message/clock in on Superworks.",
                animate=False,
            )
            self.hud.chat.set_starters(
                "Try asking:",
                [
                    ("ADB devices", "Check how many adb devices are connected"),
                    ("Superworks timing", "Check my current timing on Superworks"),
                    ("Open folder", "Open Flyer QA Agents folder"),
                ],
            )

    def _test_provider(self, provider: str, key: str, model: str = "") -> str:
        ok, msg = test_provider_connection(provider, key, model)
        if not ok:
            raise RuntimeError(msg)
        return msg

    def _sync_snow_state(self):
        busy = bool(self.worker and self.worker.isRunning())
        self.cat.set_hud_open(bool(self.hud.is_open() or busy or self._is_recording))

    def _touch_activity(self):
        if getattr(self.cat, "state", "idle") == "sleeping":
            self.cat.set_state("idle")
        self._nap_timer.start(60_000)

    def _go_to_nap(self):
        if (
            (self.worker and self.worker.isRunning())
            or self._is_recording
            or self.hud.is_open()
        ):
            self._nap_timer.start(30_000)
            return
        self.cat.set_state("sleeping")

    def toggle_chat(self):
        self._touch_activity()
        if self._menu is not None and self._menu.isVisible():
            self._menu.close()
        self.hud.toggle_chat()
        if self.hud.is_open():
            self._focus_chat_input()

    def _focus_chat_input(self):
        if IS_WIN:
            try:
                import windows_gui_mcp as gui

                gui._force_focus_hwnd(int(self.hud.winId()))
            except Exception:
                pass
        self.hud.raise_()
        self.hud.activateWindow()
        QTimer.singleShot(40, self.hud.chat.input.setFocus)

    def show_radial_menu(self, head):
        self._touch_activity()
        self.hud.close_panel()
        items = [
            ("chat", "CHAT", self.toggle_chat),
            ("mic", "TALK", self.toggle_talk),
            ("tablet", "TAB KEYS", self.toggle_tablet_keyboard),
            ("timer", "FOCUS", self.toggle_focus),
            ("gear", "SETTINGS", lambda: self.hud.open("settings")),
            ("power", "QUIT", self.quit_app),
        ]
        menu = RadialMenu(items)
        if self._menu is not None:
            self._menu.close()
        self._menu = menu
        self.cat.moved.connect(lambda: menu.follow(self.cat.head_anchor()))
        menu.popup(head)

    def toggle_tablet_keyboard(self):
        self.set_tablet_keyboard(not self.tab_kb.active)

    def set_tablet_keyboard(self, enabled: bool):
        self._touch_activity()
        if enabled:
            if self.tab_kb.active:
                return
            self.hud.close_panel()
            mode = getattr(self.settings, "tablet_control_mode", "both")
            if mode not in ("both", "keyboard", "mouse"):
                mode = "both"
            cap_kb = mode in ("both", "keyboard")
            cap_mouse = mode in ("both", "mouse")
            if cap_kb:
                self._clear_hotkeys()
            hk = getattr(self.settings, "hotkey_tablet", "ctrl+alt+t") or "ctrl+alt+t"
            adb_path = getattr(self.settings, "adb_path", "")
            ok, info = self.tab_kb.start(
                hk,
                on_toggle_requested=lambda: self._hotkey_fired.emit("tablet"),
                adb_path=adb_path,
                capture_keyboard=cap_kb,
                capture_mouse=cap_mouse,
            )
            if not ok:
                self._register_hotkeys()
                self.hud.say(info, seconds=4.0)
                return
            if cap_mouse:
                tab_w, tab_h = get_tablet_screen_size(adb_path)
                sens = float(getattr(self.settings, "tablet_sensitivity", 0.6))
                self.tab_overlay.show_for(tab_w, tab_h, sensitivity=sens)
            self.tab_pill.show_for(info, hk, mode=mode)
            _play_chime(988, 100)
            hk_disp = hk.upper().replace("+", " + ")
            what = {"both": "Keyboard & mouse", "keyboard": "Keyboard", "mouse": "Mouse"}.get(mode, "Keyboard & mouse")
            self.hud.say(f"{what} connected to tablet ({info}). Press {hk_disp} to switch back to PC.", seconds=4.0)
        else:
            if not self.tab_kb.active:
                self.tab_overlay.hide()
                self.tab_pill.hide()
                return
            self.tab_kb.stop()
            self.tab_overlay.hide()
            self.tab_pill.hide()
            self._register_hotkeys()
            _play_chime(660, 90)
            self.hud.say("Keyboard & mouse switched back to PC.", seconds=2.5)

    def toggle_focus(self):
        if self._focus_timer.isActive():
            self._focus_timer.stop()
            self.cat.set_state("idle")
            self.hud.say("Focus timer paused.", seconds=3.0)
        else:
            mins = int(self.settings.focus_minutes or 25)
            self._focus_secs = mins * 60
            self._focus_timer.start(1000)
            self.cat.set_state("sleeping" if self.settings.focus_nap else "idle")
            self.hud.say(f"Focus started: {mins} minutes. You got this!", seconds=3.5)

    def _tick_focus(self):
        if self._focus_secs > 0:
            self._focus_secs -= 1
        else:
            self._focus_timer.stop()
            self.cat.set_state("idle")
            _play_chime(1046, 250)
            self.hud.say("Focus session complete! Time for a break.", seconds=6.0)

    def _render_turns(self, turns: list[dict[str, str]]):
        self.hud.chat.clear()
        self.hud.chat.input._history.clear()
        self.hud.chat.input._hist_idx = 0
        if turns:
            for item in turns:
                who = "you" if item.get("role") == "user" else "cat"
                txt = item.get("text", "")
                self.hud.chat.add(who, txt, animate=False, timestamp=item.get("ts", ""))
                if who == "you" and txt and not txt.startswith("🎤"):
                    self.hud.chat.input.record_history(txt)
        else:
            self.hud.chat.add(
                "cat",
                "Started a fresh chat! Ask me to open a folder/URL, check ADB, or use Superworks.",
                animate=False,
            )

    def show_history_menu(self):
        if self.worker and self.worker.isRunning():
            return
        sessions = self.agent.list_sessions()
        menu = QMenu(self.hud)
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #16181d; color: #e9e9ec;
                border: 1px solid #2b2e35; border-radius: 10px; padding: 6px;
            }
            QMenu::item { padding: 6px 14px; border-radius: 6px; }
            QMenu::item:selected { background-color: #252830; color: #ffffff; }
            """
        )
        new_act = QAction("＋  New Chat", menu)
        new_act.triggered.connect(self.reset_session)
        menu.addAction(new_act)
        if sessions:
            menu.addSeparator()
        for s in sessions[:12]:
            prefix = "● " if s["active"] else "   "
            label = f"{prefix}{s['title']} ({s['count']})"
            act = QAction(label, menu)
            act.triggered.connect(lambda _=False, sid=s["id"]: self._switch_to_session(sid))
            menu.addAction(act)

        btn = self.hud.chat.history_btn
        pos = btn.mapToGlobal(QPoint(0, btn.height() + 4))
        menu.exec(pos)

    def _switch_to_session(self, session_id: str):
        turns = self.agent.switch_session(session_id)
        self._render_turns(turns)
        self._focus_chat_input()

    def reset_session(self):
        if self.worker and self.worker.isRunning():
            return
        self.agent.reset()
        self._render_turns([])
        self._focus_chat_input()

    def handle_send(self, prompt: str):
        if self.worker and self.worker.isRunning():
            return
        self._touch_activity()
        self._last_was_voice = False
        self.hud.chat.add("you", prompt)
        self._start_worker(prompt=prompt)

    def handle_attach(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self.hud,
            "Attach files",
            "",
            "All Files (*.*)",
        )
        if paths:
            self.hud.chat.add_attachments(paths)
            self._focus_chat_input()

    def handle_files_added(self, paths: list):
        valid = [p for p in paths if p and Path(p).exists()]
        if not valid:
            return
        if not self.hud.is_open():
            self.hud.open("chat")
        self.hud.chat.add_attachments(valid)
        self._focus_chat_input()

    def handle_send_files(self, prompt: str, paths: list):
        if self.worker and self.worker.isRunning():
            return
        self._touch_activity()
        self._last_was_voice = False
        names = ", ".join(Path(p).name for p in paths)
        display = f"{prompt}\n📎 {names}" if prompt else f"📎 {names}"
        self.hud.chat.add("you", display)
        self._start_worker(prompt=prompt, file_paths=paths)

    def toggle_talk(self):
        if self.worker and self.worker.isRunning():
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
                self.cat.set_state("listening")
                self.hud.open("chat")
                self.hud.chat.set_status("listening")
            except Exception:
                self.hud.open("chat")
                self.hud.chat.add(
                    "cat",
                    "No microphone detected on this PC. Connect a mic or headset to use voice input.",
                )
        else:
            self._is_recording = False
            self.cat.set_state("idle")
            self.hud.chat.set_status("idle")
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
            self._last_was_voice = True
            self.hud.chat.add("you", "🎤 Voice instruction")
            self._start_worker(audio_bytes=buf.getvalue())

    def _retire_worker(self, w: AgentWorker | None) -> None:
        if w is None:
            return
        if w.isRunning():
            self._retired_workers.append(w)
            w.finished.connect(lambda _w=w: self._retired_workers.remove(_w) if _w in self._retired_workers else None)

    def _start_worker(
        self,
        prompt: str = "",
        audio_bytes: bytes | None = None,
        file_paths: list[str] | None = None,
    ):
        if self.worker is not None:
            self._retire_worker(self.worker)
        self.cat.set_state("thinking")
        self.hud.set_busy(True)
        self.hud.chat.set_status("thinking")

        self.worker = AgentWorker(
            self.agent, prompt=prompt, audio_bytes=audio_bytes, file_paths=file_paths
        )
        self.worker.status_changed.connect(self._on_status_changed)
        self.worker.confirm_requested.connect(self._on_confirm_requested)
        self.worker.finished_signal.connect(self._on_reply)
        self.worker.start()

    def handle_stop(self):
        if self.worker and self.worker.isRunning():
            old = self.worker
            old.request_cancel()
            self._retire_worker(old)
            self.worker = None
            self.cat.set_state("idle")
            self.hud.set_busy(False)
            self.hud.chat.set_status("idle")

    def _on_status_changed(self, text: str):
        # Keep CatWidget lively while running tools
        self.cat.set_state("thinking")

    def _on_confirm_requested(self, details: str):
        self.hud.ask(details)

    def _on_confirm_answered(self, approved: bool):
        if self.worker:
            self.worker.resolve_confirm(approved)

    def _on_reply(self, ok: bool, text: str):
        if self.sender() is not self.worker:
            return
        self.cat.set_state("talking" if (self.settings.speak and self._last_was_voice) else "idle")
        self.hud.set_busy(False)
        self.hud.chat.set_status("idle")
        if self.settings.wake_word:
            self.wake_listener.set_paused(False)
        self.hud.chat.add("cat", text)
        if self.settings.speak and self._last_was_voice:
            speak_text_async(text, cute=bool(self.settings.cute_voice))
            QTimer.singleShot(2500, lambda: self.cat.set_state("idle"))
        self._nap_timer.start(60_000)

    def _on_wake_triggered(self):
        if self.worker and self.worker.isRunning():
            return
        self.cat.set_state("listening")
        self.hud.open("chat")
        self.hud.chat.set_status("listening")
        _play_chime(880, 90)

    def _on_wake_command(self, wav_bytes: bytes):
        self.wake_listener.set_paused(True)
        self._last_was_voice = True
        self.hud.chat.add("you", "🎤 Voice instruction")
        self._start_worker(audio_bytes=wav_bytes)

    def _clear_hotkeys(self):
        for hk in self._registered_hotkeys:
            try:
                keyboard.remove_hotkey(hk)
            except Exception:
                pass
        self._registered_hotkeys.clear()

    def _register_hotkeys(self):
        self._clear_hotkeys()
        pairs = [
            (self.settings.hotkey_chat, "chat"),
            (self.settings.hotkey_voice, "talk"),
            (self.settings.hotkey_quick, "quick"),
            (getattr(self.settings, "hotkey_tablet", "ctrl+alt+t"), "tablet"),
        ]
        for combo, act in pairs:
            if combo:
                try:
                    hk = keyboard.add_hotkey(combo, lambda a=act: self._hotkey_fired.emit(a))
                    self._registered_hotkeys.append(hk)
                except Exception:
                    pass

    def _on_hotkey_capture(self, capturing: bool):
        if capturing:
            self._clear_hotkeys()
        else:
            self._register_hotkeys()

    def _on_hotkey_action(self, action: str):
        if action == "chat":
            self.toggle_chat()
        elif action == "talk":
            self.toggle_talk()
        elif action == "quick":
            if self._menu is not None and self._menu.isVisible():
                self._menu.close()
            else:
                self.show_radial_menu(self.cat.head_anchor())
        elif action == "tablet":
            self.toggle_tablet_keyboard()

    def _on_settings_saved(self):
        new_av = getattr(self.settings, "avatar", "spidyy")
        sync_app_settings_to_nyx(self.settings)
        if new_av != self._active_avatar:
            import subprocess
            self._clear_hotkeys()
            self.wake_listener.stop()
            self.wake_listener.wait(800)
            subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=str(APP_DIR))
            self.app.quit()
            return
        self.agent.reload_config()
        self.cat.set_avatar(new_av)
        self.cat.set_seasonal_enabled(bool(self.settings.seasonal_effect))
        self.hud.chat.set_cat_name(self.settings.cat_name)
        self.wake_listener.set_paused(not bool(self.settings.wake_word))
        self._register_hotkeys()

    def quit_app(self):
        self.tab_kb.stop()
        self.tab_overlay.close()
        self.tab_pill.close()
        self.agent.save_history_now()
        self._clear_hotkeys()
        self.wake_listener.stop()
        self.wake_listener.wait(1000)
        self.app.quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    fonts.load()
    if ASSET_ICO.exists():
        app.setWindowIcon(QIcon(str(ASSET_ICO)))

    ctrl = NyxController(app)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
