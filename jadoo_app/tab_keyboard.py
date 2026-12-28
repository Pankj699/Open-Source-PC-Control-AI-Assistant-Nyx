"""PC -> Android tablet keyboard bridge over ADB.

Intercepts PC keyboard input while active (via `keyboard.hook(..., suppress=True)`)
and forwards keystrokes and navigation keys to the connected Android device over
a persistent `adb shell` pipe for near-instant typing. Press the configured
switch hotkey (default `Ctrl+Alt+T`) or click "Switch to PC" anytime to toggle
back to PC control.
"""
from __future__ import annotations

import os
from pathlib import Path
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Callable

IS_WIN = sys.platform == "win32"
SCRCPY_SERVER_LOCAL = Path(__file__).resolve().parent.parent / "assets" / "scrcpy-server.jar"
SCRCPY_SERVER_REMOTE = "/data/local/tmp/scrcpy-server.jar"
SCRCPY_PORT = 27183

_SPECIAL_KEYCODES: dict[str, int] = {
    "enter": 66,
    "return": 66,
    "backspace": 67,
    "delete": 112,
    "tab": 61,
    "esc": 4,       # Android Back
    "escape": 4,
    "space": 62,
    "up": 19,
    "down": 20,
    "left": 21,
    "right": 22,
    "home": 122,    # MOVE_HOME
    "end": 123,     # MOVE_END
    "page up": 92,
    "page down": 93,
    "volume up": 24,
    "volume down": 25,
    "volume mute": 164,
    "print screen": 120,
}

_CTRL_KEYCODES: dict[str, int] = {
    "c": 278,   # KEYCODE_COPY
    "v": 279,   # KEYCODE_PASTE
    "x": 277,   # KEYCODE_CUT
    "b": 4,     # KEYCODE_BACK
    "h": 3,     # KEYCODE_HOME
    "r": 187,   # KEYCODE_APP_SWITCH (Recents)
}

_MOD_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "left ctrl": "ctrl",
    "right ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "left alt": "alt",
    "right alt": "alt",
    "alt gr": "alt",
    "shift": "shift",
    "left shift": "shift",
    "right shift": "shift",
    "win": "win",
    "windows": "win",
    "left windows": "win",
    "right windows": "win",
}


def resolve_adb(explicit: str = "") -> str:
    if explicit and Path(explicit).exists():
        return explicit
    if IS_WIN and Path(r"C:\platform-tools\adb.exe").exists():
        return r"C:\platform-tools\adb.exe"
    found = shutil.which("adb")
    return found or "adb"


def is_device_connected(adb_path: str = "") -> tuple[bool, str]:
    adb = resolve_adb(adb_path)
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    try:
        res = subprocess.run(
            [adb, "devices"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=flags,
        )
    except Exception as e:
        return False, f"ADB error: {e}"
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "adb devices failed").strip()
    lines = [ln.strip() for ln in res.stdout.splitlines()[1:] if ln.strip()]
    online = [ln.split()[0] for ln in lines if len(ln.split()) >= 2 and ln.split()[1] == "device"]
    if not online:
        return False, "No ADB tablet/device connected. Connect via USB or wireless ADB first."
    return True, online[0]


def get_tablet_screen_size(adb_path: str = "") -> tuple[int, int]:
    """Query connected Android device screen resolution via `adb shell wm size`."""
    adb = resolve_adb(adb_path)
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    try:
        res = subprocess.run(
            [adb, "shell", "wm", "size"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=flags,
        )
        # Prefer Override size if present, else Physical size
        matches = re.findall(r"(\d+)\s*x\s*(\d+)", res.stdout or "")
        if matches:
            w, h = matches[-1]
            return max(320, int(w)), max(320, int(h))
    except Exception:
        pass
    return 1920, 1200


def _parse_hotkey(combo: str) -> tuple[frozenset[str], str]:
    parts = [p.strip().lower() for p in (combo or "ctrl+alt+t").split("+") if p.strip()]
    mods: set[str] = set()
    main = ""
    for p in parts:
        if p in _MOD_ALIASES:
            mods.add(_MOD_ALIASES[p])
        else:
            main = p
    return frozenset(mods), main


def _escape_android_input_text(text: str) -> str:
    """Format text for `adb shell input text '...'`."""
    # Android's `input text` treats `%s` as space; single-quote wrap for sh
    out: list[str] = []
    for ch in text:
        if ch == " ":
            out.append("%s")
        elif ch == "'":
            out.append("'\"'\"'")
        elif ch in ('"', "\\", "$", "`", "!", "&", "|", ";", "(", ")", "<", ">", "*", "?", "~", "#"):
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "'" + "".join(out) + "'"


class TabletKeyboardBridge:
    """Forwards PC keyboard events to the connected Android device over ADB."""

    def __init__(self) -> None:
        self._active = False
        self._hook = None
        self._q: queue.Queue[tuple[str, object] | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._scrcpy_proc: subprocess.Popen | None = None
        self._vid_sock: socket.socket | None = None
        self._ctrl_sock: socket.socket | None = None
        self._vid_thread: threading.Thread | None = None
        self._use_scrcpy = False
        self._tab_w = 1920
        self._tab_h = 1200
        self._adb = "adb"
        self._mods: set[str] = set()
        self._toggle_mods: frozenset[str] = frozenset({"ctrl", "alt"})
        self._toggle_key: str = "t"
        self._on_toggle: Callable[[], None] | None = None
        self._on_error: Callable[[str], None] | None = None
        self._last_toggle_t = 0.0

    @property
    def active(self) -> bool:
        return self._active

    def start(
        self,
        toggle_hotkey: str,
        on_toggle_requested: Callable[[], None],
        adb_path: str = "",
        on_error: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        if self._active:
            return True, "Already active"
        ok, info = is_device_connected(adb_path)
        if not ok:
            return False, info

        import keyboard

        self._adb = resolve_adb(adb_path)
        self._toggle_mods, self._toggle_key = _parse_hotkey(toggle_hotkey)
        self._on_toggle = on_toggle_requested
        self._on_error = on_error
        self._mods.clear()
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

        self._active = True
        self._worker = threading.Thread(target=self._worker_loop, daemon=True, name="TabletKeyboardADB")
        self._worker.start()

        try:
            self._hook = keyboard.hook(self._on_key_event, suppress=True)
        except Exception as e:
            self.stop()
            return False, f"Could not hook PC keyboard: {e}"

        return True, info

    def stop(self) -> None:
        self._active = False
        if self._hook is not None:
            try:
                import keyboard
                keyboard.unhook(self._hook)
            except Exception:
                pass
            self._hook = None
        self._mods.clear()
        self._q.put(None)
        if self._ctrl_sock is not None:
            try:
                self._ctrl_sock.close()
            except Exception:
                pass
            self._ctrl_sock = None
        if self._vid_sock is not None:
            try:
                self._vid_sock.close()
            except Exception:
                pass
            self._vid_sock = None
        if self._scrcpy_proc is not None:
            try:
                self._scrcpy_proc.terminate()
            except Exception:
                pass
            self._scrcpy_proc = None
        if self._use_scrcpy:
            flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
            try:
                subprocess.run([self._adb, "forward", "--remove", f"tcp:{SCRCPY_PORT}"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=2, creationflags=flags)
            except Exception:
                pass
            self._use_scrcpy = False
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write("exit\n")
                    self._proc.stdin.flush()
            except Exception:
                pass
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    def send_tap(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("tap", (int(x), int(y))))

    def send_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 200) -> None:
        if self._active:
            self._q.put(("swipe", (int(x1), int(y1), int(x2), int(y2), max(50, int(duration_ms)))))

    def send_keyevent(self, keycode: int) -> None:
        if self._active:
            self._q.put(("keyevent", int(keycode)))

    def send_mouse_move(self, x: int, y: int, pressed: bool = False) -> None:
        if self._active:
            self._q.put(("mouse_move", (int(x), int(y), bool(pressed))))

    def send_mouse_down(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("mouse_down", (int(x), int(y))))

    def send_mouse_up(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("mouse_up", (int(x), int(y))))

    def send_mouse_scroll(self, x: int, y: int, vscroll: float) -> None:
        if self._active:
            self._q.put(("mouse_scroll", (int(x), int(y), float(vscroll))))

    def _on_key_event(self, event) -> bool:
        if not self._active:
            return True
        name = (getattr(event, "name", "") or "").lower()
        etype = getattr(event, "event_type", "")

        if name in _MOD_ALIASES:
            mod = _MOD_ALIASES[name]
            if etype == "down":
                self._mods.add(mod)
            elif etype == "up":
                self._mods.discard(mod)
            return False

        if etype != "down":
            return False

        # Check toggle hotkey (e.g. Ctrl+Alt+T) -> switch back to PC
        if name == self._toggle_key and self._toggle_mods.issubset(self._mods):
            now = time.monotonic()
            if now - self._last_toggle_t > 0.35:
                self._last_toggle_t = now
                if self._on_toggle:
                    self._on_toggle()
            return False

        # Ctrl shortcuts on Android
        if "ctrl" in self._mods:
            if name in _CTRL_KEYCODES:
                self._q.put(("keyevent", _CTRL_KEYCODES[name]))
            return False

        if "alt" in self._mods or "win" in self._mods:
            return False

        if name in _SPECIAL_KEYCODES:
            self._q.put(("keyevent", _SPECIAL_KEYCODES[name]))
            return False

        raw_name = getattr(event, "name", "") or ""
        if len(raw_name) == 1:
            self._q.put(("text", raw_name))
        return False

    def _open_shell(self) -> subprocess.Popen | None:
        flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
        try:
            return subprocess.Popen(
                [self._adb, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=flags,
            )
        except Exception as e:
            if self._on_error:
                self._on_error(f"ADB shell failed: {e}")
            return None

    def _send_cmd(self, cmd: str) -> bool:
        for _ in range(2):
            if self._proc is None or self._proc.poll() is not None:
                self._proc = self._open_shell()
            if self._proc is None or self._proc.stdin is None:
                return False
            try:
                self._proc.stdin.write(cmd + "\n")
                self._proc.stdin.flush()
                return True
            except Exception:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None

    def send_tap(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("tap", (int(x), int(y))))

    def send_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 200) -> None:
        if self._active:
            self._q.put(("swipe", (int(x1), int(y1), int(x2), int(y2), max(50, int(duration_ms)))))

    def send_keyevent(self, keycode: int) -> None:
        if self._active:
            self._q.put(("keyevent", int(keycode)))

    def send_mouse_move(self, x: int, y: int, pressed: bool = False) -> None:
        if self._active:
            self._q.put(("mouse_move", (int(x), int(y), bool(pressed))))

    def send_mouse_down(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("mouse_down", (int(x), int(y))))

    def send_mouse_up(self, x: int, y: int) -> None:
        if self._active:
            self._q.put(("mouse_up", (int(x), int(y))))

    def send_mouse_scroll(self, x: int, y: int, vscroll: float) -> None:
        if self._active:
            self._q.put(("mouse_scroll", (int(x), int(y), float(vscroll))))
        return False

    def _start_scrcpy(self) -> bool:
        if not SCRCPY_SERVER_LOCAL.exists():
            return False
        flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
        try:
            subprocess.run(
                [self._adb, "push", str(SCRCPY_SERVER_LOCAL), SCRCPY_SERVER_REMOTE],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10, creationflags=flags, check=True,
            )
            subprocess.run(
                [self._adb, "forward", f"tcp:{SCRCPY_PORT}", "localabstract:scrcpy"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=flags, check=True,
            )
            self._scrcpy_proc = subprocess.Popen(
                [
                    self._adb, "shell", f"CLASSPATH={SCRCPY_SERVER_REMOTE}",
                    "app_process", "/", "com.genymobile.scrcpy.Server",
                    "1.20", "info", "0", "8000000", "0", "-1", "true", "-", "false", "true", "0", "false", "false", "-", "-", "false",
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
            )
            s1 = None
            for _ in range(30):
                if not self._active:
                    return False
                try:
                    cand = socket.create_connection(("127.0.0.1", SCRCPY_PORT), timeout=1.0)
                    b = cand.recv(1)
                    if b:
                        s1 = cand
                        break
                    cand.close()
                except OSError:
                    pass
                time.sleep(0.1)
            if s1 is None:
                return False
            s2 = socket.create_connection(("127.0.0.1", SCRCPY_PORT), timeout=2.0)
            s2.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Read 64-byte device name + 4-byte screen size (width, height)
            meta = b""
            s1.settimeout(2.0)
            while len(meta) < 68:
                chunk = s1.recv(68 - len(meta))
                if not chunk:
                    break
                meta += chunk
            if len(meta) == 68:
                w, h = struct.unpack(">HH", meta[64:68])
                if w >= 320 and h >= 320:
                    self._tab_w, self._tab_h = w, h
            else:
                self._tab_w, self._tab_h = get_tablet_screen_size(self._adb)
            self._vid_sock = s1
            self._ctrl_sock = s2
            self._use_scrcpy = True
            self._vid_thread = threading.Thread(target=self._drain_video, daemon=True, name="TabletVideoDrain")
            self._vid_thread.start()
            return True
        except Exception:
            return False

    def _drain_video(self) -> None:
        s = self._vid_sock
        if s is None:
            return
        s.settimeout(0.5)
        while self._active and self._vid_sock is s:
            try:
                data = s.recv(65536)
                if not data:
                    break
            except socket.timeout:
                continue
            except OSError:
                break

    def _send_scrcpy_pkt(self, pkt: bytes) -> bool:
        if self._ctrl_sock is None:
            return False
        try:
            self._ctrl_sock.sendall(pkt)
            return True
        except OSError:
            self._use_scrcpy = False
            return False

    def _worker_loop(self) -> None:
        if not self._start_scrcpy():
            self._use_scrcpy = False
            self._proc = self._open_shell()
        while self._active:
            try:
                item = self._q.get(timeout=0.25)
            except queue.Empty:
                continue
            if item is None:
                break
            kind, val = item
            if kind == "mouse_move":
                mx, my, pressed = val  # type: ignore[misc]
                while True:
                    try:
                        nxt = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        self._q.put(None)
                        break
                    if nxt[0] == "mouse_move":
                        mx, my, pressed = nxt[1]  # type: ignore[misc]
                    else:
                        self._dispatch_item(("mouse_move", (mx, my, pressed)))
                        self._dispatch_item(nxt)
                        mx = None
                        break
                if mx is not None:
                    self._dispatch_item(("mouse_move", (mx, my, pressed)))
            elif kind == "text":
                buf = [str(val)]
                deadline = time.monotonic() + (0.008 if self._use_scrcpy else 0.025)
                while time.monotonic() < deadline and len(buf) < 24:
                    try:
                        nxt = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        self._q.put(None)
                        break
                    if nxt[0] == "text":
                        buf.append(str(nxt[1]))
                    else:
                        self._dispatch_item(("text", "".join(buf)))
                        buf.clear()
                        self._dispatch_item(nxt)
                        break
                if buf:
                    self._dispatch_item(("text", "".join(buf)))
            else:
                self._dispatch_item(item)

    def _dispatch_item(self, item: tuple[str, object]) -> None:
        kind, val = item
        if self._use_scrcpy:
            if kind == "keyevent":
                kc = int(val)
                # ACTION_DOWN (0) then ACTION_UP (1)
                self._send_scrcpy_pkt(struct.pack(">BBiii", 0, 0, kc, 0, 0))
                self._send_scrcpy_pkt(struct.pack(">BBiii", 0, 1, kc, 0, 0))
                return
            if kind == "text":
                raw = str(val).encode("utf-8", errors="ignore")
                if raw:
                    self._send_scrcpy_pkt(struct.pack(">BI", 1, len(raw)) + raw)
                return
            if kind == "mouse_move":
                x, y, pressed = val  # type: ignore[misc]
                act = 2 if pressed else 7   # ACTION_MOVE (2) vs ACTION_HOVER_MOVE (7)
                press = 0xFFFF if pressed else 0
                btns = 1 if pressed else 0
                self._send_scrcpy_pkt(struct.pack(">BBqiiHHHi", 2, act, -1, int(x), int(y), self._tab_w, self._tab_h, press, btns))
                return
            if kind == "mouse_down":
                x, y = val  # type: ignore[misc]
                self._send_scrcpy_pkt(struct.pack(">BBqiiHHHi", 2, 0, -1, int(x), int(y), self._tab_w, self._tab_h, 0xFFFF, 1))
                return
            if kind == "mouse_up":
                x, y = val  # type: ignore[misc]
                self._send_scrcpy_pkt(struct.pack(">BBqiiHHHi", 2, 1, -1, int(x), int(y), self._tab_w, self._tab_h, 0, 0))
                return
            if kind == "mouse_scroll":
                x, y, vs = val  # type: ignore[misc]
                self._send_scrcpy_pkt(struct.pack(">BiiHHii", 3, int(x), int(y), self._tab_w, self._tab_h, 0, int(vs)))
                return

        # Fallback: adb shell pipe
        if kind == "keyevent":
            self._send_cmd(f"input keyevent {int(val)}")
        elif kind == "mouse_move":
            x, y, pressed = val  # type: ignore[misc]
            if pressed:
                self._send_cmd(f"input mouse motionevent MOVE {int(x)} {int(y)}")
        elif kind == "mouse_down":
            x, y = val  # type: ignore[misc]
            self._send_cmd(f"input mouse motionevent DOWN {int(x)} {int(y)}")
        elif kind == "mouse_up":
            x, y = val  # type: ignore[misc]
            self._send_cmd(f"input mouse motionevent UP {int(x)} {int(y)}")
        elif kind == "mouse_scroll":
            x, y, vs = val  # type: ignore[misc]
            self._send_cmd(f"input mouse scroll {int(x)} {int(y)} --axis VSCROLL,{vs:.1f}")
        elif kind == "tap":
            x, y = val  # type: ignore[misc]
            self._send_cmd(f"input tap {int(x)} {int(y)}")
        elif kind == "swipe":
            x1, y1, x2, y2, dur = val  # type: ignore[misc]
            self._send_cmd(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(dur)}")
        elif kind == "text":
            self._send_cmd(f"input text {_escape_android_input_text(str(val))}")
