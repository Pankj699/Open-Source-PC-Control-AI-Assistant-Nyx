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
_UHID_MOUSE_ID = 1
_UHID_MOUSE_DESC = bytes([
    0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x09, 0x01,
    0xA1, 0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x03,
    0x15, 0x00, 0x25, 0x01, 0x95, 0x03, 0x75, 0x01,
    0x81, 0x02, 0x95, 0x01, 0x75, 0x05, 0x81, 0x01,
    0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x09, 0x38,
    0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x03,
    0x81, 0x06, 0xC0, 0xC0,
])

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


def list_installed_packages(adb_path: str = "") -> tuple[bool, list[str] | str]:
    """Return user-installed package names on the connected Android device."""
    adb = resolve_adb(adb_path)
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    try:
        res = subprocess.run(
            [adb, "shell", "pm", "list", "packages", "-3"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=flags,
        )
    except Exception as e:
        return False, f"ADB error: {e}"
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "No ADB device connected.").strip()
    pkgs = sorted(
        ln.split(":", 1)[1].strip()
        for ln in (res.stdout or "").splitlines()
        if ln.strip().startswith("package:")
    )
    if not pkgs:
        return False, "No third-party apps found."
    return True, pkgs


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
        self._capture_keyboard = True
        self._capture_mouse = True
        self._tab_w = 1920
        self._tab_h = 1200
        self._cur_x = 960
        self._cur_y = 600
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
        capture_keyboard: bool = True,
        capture_mouse: bool = True,
    ) -> tuple[bool, str]:
        if self._active:
            return True, "Already active"
        ok, info = is_device_connected(adb_path)
        if not ok:
            return False, info

        import keyboard

        self._adb = resolve_adb(adb_path)
        self._capture_keyboard = bool(capture_keyboard)
        self._capture_mouse = bool(capture_mouse)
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

        if self._capture_keyboard:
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
            if self._use_scrcpy and self._capture_mouse:
                try:
                    # UHID_DESTROY (type=14, id=1) so Android removes the virtual mouse cursor
                    self._ctrl_sock.sendall(struct.pack(">BH", 14, _UHID_MOUSE_ID))
                except Exception:
                    pass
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

    def send_mouse_uhid(self, dx: int, dy: int, buttons: int = 0, wheel: int = 0) -> None:
        if self._active:
            self._q.put(("mouse_uhid", (int(dx), int(dy), int(buttons), int(wheel))))

    def send_mouse_scroll(self, delta_steps: float) -> None:
        if self._active:
            self._q.put(("mouse_scroll", float(delta_steps)))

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
                    "5.2", "video=false", "audio=false", "control=true",
                    "tunnel_forward=true", "send_device_meta=false", "send_dummy_byte=true",
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
            )
            s = None
            for _ in range(30):
                if not self._active:
                    return False
                try:
                    cand = socket.create_connection(("127.0.0.1", SCRCPY_PORT), timeout=1.0)
                    b = cand.recv(1)
                    if b:
                        s = cand
                        break
                    cand.close()
                except OSError:
                    pass
                time.sleep(0.1)
            if s is None:
                return False
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._ctrl_sock = s
            self._tab_w, self._tab_h = get_tablet_screen_size(self._adb)
            self._cur_x = self._tab_w // 2
            self._cur_y = self._tab_h // 2
            if self._capture_mouse:
                # Register real UHID mouse device so Android displays the native arrow cursor
                create_pkt = struct.pack(">BHHHBH", 12, _UHID_MOUSE_ID, 0, 0, 0, len(_UHID_MOUSE_DESC)) + _UHID_MOUSE_DESC
                s.sendall(create_pkt)
                # Send a tiny initial move so Android activates the cursor immediately
                s.sendall(struct.pack(">BHHBbbb", 13, _UHID_MOUSE_ID, 4, 0, 1, 1, 0))
            self._use_scrcpy = True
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
            if kind == "mouse_uhid":
                dx, dy, btns, wh = val  # type: ignore[misc]
                while True:
                    try:
                        nxt = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        self._q.put(None)
                        break
                    if nxt[0] == "mouse_uhid" and nxt[1][2] == btns and nxt[1][3] == 0 and wh == 0:
                        dx += nxt[1][0]
                        dy += nxt[1][1]
                    else:
                        self._dispatch_item(("mouse_uhid", (dx, dy, btns, wh)))
                        self._dispatch_item(nxt)
                        dx = None
                        break
                if dx is not None:
                    self._dispatch_item(("mouse_uhid", (dx, dy, btns, wh)))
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
            if kind == "mouse_uhid":
                dx, dy, btns, wh = val  # type: ignore[misc]
                self._cur_x = max(0, min(self._tab_w - 1, self._cur_x + int(dx)))
                self._cur_y = max(0, min(self._tab_h - 1, self._cur_y + int(dy)))
                wh_c = max(-127, min(127, int(wh)))
                rx, ry = int(dx), int(dy)
                while True:
                    sx = max(-127, min(127, rx))
                    sy = max(-127, min(127, ry))
                    self._send_scrcpy_pkt(struct.pack(">BHHBbbb", 13, _UHID_MOUSE_ID, 4, int(btns) & 0x07, sx, sy, wh_c))
                    rx -= sx
                    ry -= sy
                    wh_c = 0
                    if rx == 0 and ry == 0:
                        break
                return
            if kind == "mouse_scroll":
                steps = float(val)  # positive = scroll up, negative = scroll down
                vs = max(-32767, min(32767, int(steps * 16384)))
                self._send_scrcpy_pkt(
                    struct.pack(">BiiHHhhi", 3, self._cur_x, self._cur_y, self._tab_w, self._tab_h, 0, vs, 0)
                )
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
