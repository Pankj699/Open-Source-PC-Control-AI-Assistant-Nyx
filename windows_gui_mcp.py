import ctypes
import io
import os
import shutil
import subprocess
import sys
import time
from typing import Optional

import pyautogui
import pyperclip
from mcp.server.mcpserver import Image, MCPServer
from PIL import ImageDraw

IS_WIN = sys.platform == "win32"

if IS_WIN:
    import pygetwindow as gw
    import uiautomation as auto
    import win32con
    import win32gui
    import win32process
else:
    gw = None
    auto = None
    win32con = None
    win32gui = None
    win32process = None

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.15

mcp = MCPServer("windows_gui")


def _active_window_title() -> str:
    if IS_WIN and win32gui:
        return win32gui.GetWindowText(win32gui.GetForegroundWindow())
    if shutil.which("xdotool"):
        try:
            return subprocess.check_output(
                ["xdotool", "getactivewindow", "getwindowname"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            ).strip()
        except Exception:
            pass
    return ""


def _force_focus_hwnd(hwnd: int) -> None:
    """Reliably bring a window handle to the foreground on Windows."""
    if not IS_WIN:
        return
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    else:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

    fg_hwnd = win32gui.GetForegroundWindow()
    cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
    fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
    target_tid = win32process.GetWindowThreadProcessId(hwnd)[0]

    attached_fg = False
    attached_target = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid:
            attached_target = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, target_tid, True))
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    finally:
        if attached_target:
            ctypes.windll.user32.AttachThreadInput(cur_tid, target_tid, False)
        if attached_fg:
            ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)


@mcp.tool()
def list_windows() -> str:
    """List visible open desktop and browser windows with their titles and bounds."""
    if not IS_WIN:
        if shutil.which("wmctrl"):
            try:
                out = subprocess.check_output(["wmctrl", "-lG"], text=True, timeout=3)
                return out.strip() or "No visible windows found."
            except Exception as exc:
                return f"Could not list windows: {exc}"
        return "Window listing on Linux requires 'wmctrl' (sudo apt install wmctrl)."
    rows = []
    for win in gw.getAllWindows():
        title = (win.title or "").strip()
        if not title or not win.visible or win.width <= 0 or win.height <= 0:
            continue
        rows.append(
            f"- {title} (left={win.left}, top={win.top}, width={win.width}, height={win.height})"
        )
    return "\n".join(rows) if rows else "No visible windows found."


@mcp.tool()
def focus_window(title_substring: str) -> str:
    """Focus and bring to the front the first visible window whose title contains title_substring (case-insensitive)."""
    if not IS_WIN:
        if shutil.which("wmctrl"):
            try:
                subprocess.run(["wmctrl", "-a", title_substring], check=False, timeout=3)
                return f"Requested focus for '{title_substring}'."
            except Exception as exc:
                return f"Could not focus window: {exc}"
        return "Window focusing on Linux requires 'wmctrl' (sudo apt install wmctrl)."
    needle = title_substring.lower().strip()
    matches = [
        w
        for w in gw.getAllWindows()
        if w.title and needle in w.title.lower() and w.width > 0 and w.height > 0
    ]
    if not matches:
        return f"No window found matching '{title_substring}'."
    win = matches[0]
    try:
        _force_focus_hwnd(win._hWnd)
        time.sleep(0.25)
        fg_title = _active_window_title()
        return f"Focused window: {win.title} (bounds: left={win.left}, top={win.top}, width={win.width}, height={win.height}; active={fg_title})"
    except Exception as exc:
        return f"Found '{win.title}' but could not focus it: {exc}"


@mcp.tool()
def take_screenshot(show_grid: bool = True):
    """Capture the current Windows screen as a PNG image. Set show_grid=True to draw a 200px coordinate grid for accurate clicking."""
    shot = pyautogui.screenshot().convert("RGBA")
    w, h = shot.size

    if show_grid:
        overlay = shot.copy()
        draw = ImageDraw.Draw(overlay)
        for x in range(0, w, 200):
            draw.line([(x, 0), (x, h)], fill=(255, 60, 60, 70), width=1)
            draw.rectangle([(x + 2, 2), (x + 42, 18)], fill=(0, 0, 0, 170))
            draw.text((x + 5, 4), str(x), fill=(255, 110, 110, 255))
        for y in range(200, h, 200):
            draw.line([(0, y), (w, y)], fill=(255, 60, 60, 70), width=1)
            draw.rectangle([(2, y + 2), (42, y + 18)], fill=(0, 0, 0, 170))
            draw.text((5, y + 4), str(y), fill=(255, 110, 110, 255))
        shot = overlay.convert("RGB")

    fg_title = _active_window_title()
    buf = io.BytesIO()
    shot.save(buf, format="PNG")
    return [
        f"Screenshot captured. Screen resolution: {w}x{h} pixels. Active foreground window: {fg_title}",
        Image(data=buf.getvalue(), format="png"),
    ]


@mcp.tool()
def click(x: int, y: int, button: str = "left", clicks: int = 1) -> str:
    """Click the mouse at screen pixel coordinates (x, y). button can be 'left', 'right', or 'middle'."""
    pyautogui.moveTo(x, y, duration=0.15)
    pyautogui.click(x=x, y=y, clicks=clicks, button=button)
    return f"Clicked {button} button ({clicks}x) at ({x}, {y})."


@mcp.tool()
def type_text(text: str, press_enter: bool = False) -> str:
    """Type text into the currently focused field. Supports Unicode/newlines via clipboard paste, and optionally presses Enter."""
    if text:
        if text.isascii() and "\n" not in text and len(text) < 120:
            pyautogui.write(text, interval=0.02)
        else:
            pyperclip.copy(text)
            time.sleep(0.05)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.05)
    if press_enter:
        pyautogui.press("enter")
    return f"Typed {len(text)} characters" + (" and pressed Enter." if press_enter else ".")


@mcp.tool()
def press_hotkey(keys: list[str]) -> str:
    """Press a single key or hotkey combination, e.g. ['enter'], ['ctrl', 'l'], ['alt', 'tab']."""
    if not keys:
        return "No keys provided."
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)
    return f"Pressed: {'+'.join(keys)}"


@mcp.tool()
def scroll(amount: int, x: Optional[int] = None, y: Optional[int] = None) -> str:
    """Scroll vertically by amount (positive=up, negative=down), optionally at (x, y)."""
    if x is not None and y is not None:
        pyautogui.moveTo(x, y, duration=0.1)
    pyautogui.scroll(amount)
    return f"Scrolled {amount}."


@mcp.tool()
def open_app_or_url(target: str) -> str:
    """Open a URL in the default browser or launch an app/executable/file."""
    if IS_WIN:
        try:
            os.startfile(target)
            return f"Opened: {target}"
        except OSError:
            subprocess.Popen(target, shell=True)
            return f"Launched: {target}"
    opener = shutil.which("xdg-open")
    if opener and (target.startswith(("http://", "https://", "/")) or os.path.exists(target)):
        subprocess.Popen([opener, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Opened: {target}"
    subprocess.Popen(target, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Launched: {target}"


def _resolve_uia_root(window_title_substring: str = ""):
    if not IS_WIN or auto is None or gw is None:
        return None
    if window_title_substring.strip():
        needle = window_title_substring.lower().strip()
        for w in gw.getAllWindows():
            if w.title and needle in w.title.lower() and w.width > 0 and w.height > 0:
                return auto.ControlFromHandle(w._hWnd)
    fg = win32gui.GetForegroundWindow()
    return auto.ControlFromHandle(fg) if fg else auto.GetRootControl()


@mcp.tool()
def find_elements(
    window_title_substring: str = "",
    query: str = "",
    max_results: int = 30,
) -> str:
    """Find UI elements (buttons, inputs, links, list items) in a desktop app or browser window and return their exact center (x, y) coordinates."""
    if not IS_WIN or auto is None:
        return "UI Automation element tree is Windows-only; use take_screenshot + click on Linux."
    with auto.UIAutomationInitializerInThread():
        root = _resolve_uia_root(window_title_substring)
        needle = query.lower().strip()
        results = []
        queue = [(root, 0)]
        visited = 0
        while queue and len(results) < max_results and visited < 1200:
            ctrl, depth = queue.pop(0)
            visited += 1
            try:
                name = (ctrl.Name or "").strip()
                ctype = ctrl.ControlTypeName or ""
                rect = ctrl.BoundingRectangle
                if (
                    name
                    and rect
                    and rect.width() > 0
                    and rect.height() > 0
                    and (not needle or needle in name.lower() or needle in ctype.lower())
                ):
                    cx = (rect.left + rect.right) // 2
                    cy = (rect.top + rect.bottom) // 2
                    results.append(f"- [{ctype}] '{name}' -> center=({cx}, {cy})")
                if depth < 12:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
            except Exception:
                continue
        return "\n".join(results) if results else f"No matching UI elements found (visited {visited})."


@mcp.tool()
def click_element(name_substring: str, window_title_substring: str = "") -> str:
    """Find a UI element by its text/name in a desktop app or browser window and click its exact center."""
    if not IS_WIN or auto is None:
        return "UI Automation element clicking is Windows-only; use take_screenshot + click on Linux."
    if window_title_substring.strip():
        focus_window(window_title_substring)
    with auto.UIAutomationInitializerInThread():
        root = _resolve_uia_root(window_title_substring)
        needle = name_substring.lower().strip()
        queue = [(root, 0)]
        visited = 0
        while queue and visited < 1200:
            ctrl, depth = queue.pop(0)
            visited += 1
            try:
                name = (ctrl.Name or "").strip()
                rect = ctrl.BoundingRectangle
                if name and needle in name.lower() and rect and rect.width() > 0 and rect.height() > 0:
                    cx = (rect.left + rect.right) // 2
                    cy = (rect.top + rect.bottom) // 2
                    pyautogui.moveTo(cx, cy, duration=0.15)
                    pyautogui.click(x=cx, y=cy)
                    return f"Clicked '{name}' ({ctrl.ControlTypeName}) at ({cx}, {cy})."
                if depth < 12:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
            except Exception:
                continue
        return f"Could not find UI element matching '{name_substring}'."


if __name__ == "__main__":
    mcp.run()
