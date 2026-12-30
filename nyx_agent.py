import asyncio
import difflib
import inspect
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import httpx2
from google import genai
from google.genai import types
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

import windows_gui_mcp as gui

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "nyx_config.json"
HISTORY_PATH = APP_DIR / "nyx_history.json"
SESSIONS_PATH = APP_DIR / "nyx_sessions.json"

PROVIDERS = {
    "gemini": {
        "label": "Gemini",
        "tier": "free",
        "default_model": "gemini-2.5-flash",
    },
    "groq": {
        "label": "Groq",
        "tier": "free",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
    },
    "openrouter": {
        "label": "OpenRouter",
        "tier": "free",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
    },
    "ollama": {
        "label": "Ollama",
        "tier": "offline",
        "base_url": "http://localhost:11434/v1",
        "default_model": "llama3.2",
    },
    "openai": {
        "label": "OpenAI",
        "tier": "paid",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    "claude": {
        "label": "Claude",
        "tier": "paid",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-20250514",
    },
}

SENSITIVE_SUPERWORKS_TOOLS = {
    "superworks_chat_send_dm",
    "superworks_chat_send_message",
    "superworks_hrms_clock_in",
    "superworks_hrms_clock_out",
    "superworks_hrms_apply_leave",
    "superworks_hrms_approve_leave",
    "superworks_hrms_approve_attendance_request",
    "superworks_hrms_approve_expense",
}

IS_WIN = sys.platform == "win32"

DESTRUCTIVE_SHELL_RE = re.compile(
    r"\b(rm|del|rmdir|rd|remove-item|format|shutdown|restart-computer|taskkill|reg\s+delete|mkfs|poweroff|reboot)\b",
    re.IGNORECASE,
)

OS_LABEL = "Windows" if IS_WIN else "Linux"
SHELL_HINT = "PowerShell/CMD commands" if IS_WIN else "Bash/shell commands"

BASE_SYSTEM_PROMPT = f"""You are Nyx, a precise, strictly obedient {OS_LABEL} PC & Superworks assistant.

CRITICAL RULES:
1. DO ONLY WHAT THE USER EXPLICITLY ASKED. Never invent extra steps, never explore webpages, never click unrelated elements, and NEVER close windows/tabs/apps unless the user explicitly asks you to close them.
2. ACT ON SHORT INSTRUCTIONS USING CONVERSATION MEMORY. When the user gives a brief or follow-up instruction (e.g., "pair it", "open that", "send it"), use prior conversation context and start executing the tool immediately instead of asking unnecessary questions.
3. If the user sends only a URL (e.g. `http://...` or `https://...`) with no other instruction, call `open_app_or_url` once and immediately reply that you opened it. Do NOT take screenshots or press hotkeys afterward.
4. Always use the simplest, most direct tool for the job, and stop immediately once the requested task is done.

Available tools:
- PC Control:
  * `find_and_open(name, kind="folder")`: Search this PC (Desktop, Documents, Downloads, Home/Projects, drives) for a folder or file by name (even with typos) and open it in the file manager. ALWAYS use this when the user asks to open a folder or file by name!
  * `run_shell(command)`: {SHELL_HINT}, short `adb` commands (`adb devices`, `adb pull`, `adb shell pm clear`), scripts.
  * `adb_screenshot_and_open()`: ALWAYS use this to capture a fresh screenshot from the connected Android/ADB device and open it on the PC (uses a unique timestamped filename so it never opens an old screenshot).
  * `adb_install_apk(apk_path)`: ALWAYS use this to install an `.apk` file onto the connected Android/ADB device (handles spaces/parentheses in paths and large wireless APK transfers cleanly).
  * `adb_pair_device(host_port, pairing_code)`: ALWAYS use this to pair a wireless Android/ADB device (e.g. `192.168.0.14:33985`, `653620`) without hanging on interactive prompts.
  * Android App UI Control (ALWAYS use these — NEVER `take_screenshot` — when interacting with an Android device/app like onboarding, buttons, scrolling): `adb_get_screen()`, `adb_tap(x, y)`, `adb_swipe(x1, y1, x2, y2, duration_ms=300)`, `adb_input_text(text)`, `adb_keyevent(keycode)`.
  * `run_background(command)`: Start long-running/blocking commands detached in the background (ALWAYS use this for `adb shell screenrecord`, `scrcpy`, servers, etc., so chat never hangs!).
  * `open_app_or_url(target)`: Launch apps by exact exe/command, or open URLs.
  * Desktop GUI (ONLY use when the user asks to interact with a screen/UI): `list_windows`, `focus_window`, `find_elements`, `click_element`, `take_screenshot`, `click`, `type_text`, `press_hotkey`, `scroll`.
- Superworks MCP (`superworks_list_tools(query)` and `superworks_call(tool_name, arguments_json)`):
  * Common tools: `superworks_hrms_get_current_timing`, `superworks_hrms_clock_in`, `superworks_hrms_clock_out`, `superworks_hrms_list_employees`, `superworks_chat_list_dms`, `superworks_chat_send_dm`, `superworks_chat_list_channels`, `superworks_chat_send_message`.
  * Always use Superworks MCP tools for Superworks tasks instead of browser clicking.
- Self-Improvement (your own source folder is `{APP_DIR}`):
  * `read_self_file(filename, start_line=1, end_line=120)`: Read your own source files (`nyx_agent.py`, `nyx_widget.py`, `windows_gui_mcp.py`, `nyx_app/ui/hud.py`, etc.).
  * `update_self_file(filename, old_text, new_text)`: Improve or fix your own code (automatically syntax-checked and requires user confirmation).
  * Always verify exact filenames/timestamps (e.g., newest file by modified time) before copying or uploading recordings/files.
Be concise and report only what you actually did. Never claim a folder or file was opened unless the tool returned its real path."""


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {"provider": "gemini", "gemini_model": "gemini-2.5-flash"}


def get_gemini_api_key(cfg: dict[str, Any] | None = None) -> str:
    if cfg:
        k = (cfg.get("api_keys", {}).get("gemini") or "").strip()
        if k:
            return k
    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if key:
        return key
    if IS_WIN:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
                val, _ = winreg.QueryValueEx(reg, "GOOGLE_API_KEY")
                if val:
                    return str(val).strip()
        except OSError:
            pass
    return ""


def get_provider_key(provider: str, cfg: dict[str, Any]) -> str:
    if provider == "gemini":
        return get_gemini_api_key(cfg)
    return (cfg.get("api_keys", {}).get(provider) or "").strip()


def test_provider_connection(provider: str, api_key: str, model: str = "") -> tuple[bool, str]:
    """Verify connectivity and credentials for any configured provider."""
    info = PROVIDERS.get(provider)
    if not info:
        return False, f"Unknown provider: {provider}"
    chosen_model = model.strip() or info["default_model"]

    try:
        if provider == "gemini":
            if not api_key:
                return False, "Missing Gemini API key."
            client = genai.Client(api_key=api_key)
            client.models.generate_content(model=chosen_model, contents="Reply OK")
            return True, f"Connected ({chosen_model})"

        if provider == "claude":
            if not api_key:
                return False, "Missing Claude API key."
            resp = httpx2.post(
                f"{info['base_url']}/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": chosen_model,
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "Reply OK"}],
                },
                timeout=20.0,
            )
            if resp.status_code == 200:
                return True, f"Connected ({chosen_model})"
            return False, f"HTTP {resp.status_code}: {resp.text[:160]}"

        # OpenAI-compatible (groq, openrouter, ollama, openai)
        headers = {"Content-Type": "application/json"}
        if provider != "ollama":
            if not api_key:
                return False, f"Missing {info['label']} API key."
            headers["Authorization"] = f"Bearer {api_key}"
        resp = httpx2.post(
            f"{info['base_url']}/chat/completions",
            headers=headers,
            json={
                "model": chosen_model,
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "Reply OK"}],
            },
            timeout=20.0,
        )
        if resp.status_code == 200:
            return True, f"Connected ({chosen_model})"
        return False, f"HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as exc:
        return False, str(exc)[:180]


def _fn_to_openai_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    sig = inspect.signature(fn)
    props: dict[str, Any] = {}
    required: list[str] = []
    for pname, param in sig.parameters.items():
        ann = param.annotation
        ptype = "string"
        if ann is int:
            ptype = "integer"
        elif ann is bool:
            ptype = "boolean"
        elif ann is list[str] or getattr(ann, "__origin__", None) is list:
            ptype = "array"
        entry: dict[str, Any] = {"type": ptype}
        if ptype == "array":
            entry["items"] = {"type": "string"}
        props[pname] = entry
        if param.default is inspect.Parameter.empty:
            required.append(pname)
    return {
        "type": "function",
        "function": {
            "name": fn.__name__,
            "description": (fn.__doc__ or "").strip(),
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
            },
        },
    }


async def _mcp_list_tools(url: str, api_key: str) -> list[dict[str, Any]]:
    http_client = httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {api_key}"}, timeout=30.0
    )
    async with http_client:
        async with streamable_http_client(url, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await session.list_tools()
                return [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "inputSchema": getattr(t, "input_schema", None) or {},
                    }
                    for t in res.tools
                ]


async def _mcp_call_tool(
    url: str, api_key: str, tool_name: str, arguments: dict[str, Any]
) -> str:
    http_client = httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {api_key}"}, timeout=30.0
    )
    async with http_client:
        async with streamable_http_client(url, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await session.call_tool(tool_name, arguments)
                parts = []
                for item in res.content:
                    txt = getattr(item, "text", None)
                    parts.append(txt if txt is not None else str(item))
                return "\n".join(parts) if parts else "(Tool returned no content)"


class NyxAgent:
    """Multi-provider (Gemini, Groq, OpenRouter, Ollama, OpenAI, Claude) + Superworks MCP + PC/ADB agent."""

    def __init__(
        self,
        confirm_fn: Optional[Callable[[str, str], bool]] = None,
        status_fn: Optional[Callable[[str], None]] = None,
    ):
        self.cfg = load_config()
        self.provider = self.cfg.get("provider", "gemini")
        self.model = self._resolve_model()
        self.confirm_fn = confirm_fn
        self.status_fn = status_fn
        self.gemini_history: list[types.Content] = []
        self.oai_history: list[dict[str, Any]] = []
        self._sw_tools_cache: list[dict[str, Any]] | None = None
        self._sessions_data: dict[str, Any] = {"active_id": "", "sessions": []}
        self._saved_turns: list[dict[str, str]] = []
        self._load_history()

    def _sync_histories_from_turns(self):
        self.gemini_history.clear()
        self.oai_history.clear()
        for item in self._saved_turns:
            role = item.get("role", "")
            text = item.get("text", "")
            if not text:
                continue
            if role == "user":
                self.gemini_history.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=text)])
                )
                self.oai_history.append({"role": "user", "content": text})
            elif role == "assistant":
                self.gemini_history.append(
                    types.Content(role="model", parts=[types.Part.from_text(text=text)])
                )
                self.oai_history.append({"role": "assistant", "content": text})

    def _load_history(self):
        if SESSIONS_PATH.exists():
            try:
                data = json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("sessions"), list):
                    self._sessions_data = data
            except Exception:
                pass
        elif HISTORY_PATH.exists():
            # Migrate legacy single-chat history into first session
            try:
                old = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
                if isinstance(old, list) and old:
                    sid = uuid.uuid4().hex[:8]
                    first_u = next((m.get("text", "") for m in old if m.get("role") == "user"), "Previous chat")
                    self._sessions_data = {
                        "active_id": sid,
                        "sessions": [{
                            "id": sid,
                            "title": first_u[:40] or "Previous chat",
                            "updated_at": time.time(),
                            "turns": old[-40:],
                        }],
                    }
                    self._saved_turns = old[-40:]
                    self.save_history_now()
            except Exception:
                pass

        sessions = self._sessions_data.get("sessions", [])
        if not sessions:
            sid = uuid.uuid4().hex[:8]
            self._sessions_data = {
                "active_id": sid,
                "sessions": [{"id": sid, "title": "New chat", "updated_at": time.time(), "turns": []}],
            }
        active_id = self._sessions_data.get("active_id")
        cur = next((s for s in sessions if s.get("id") == active_id), sessions[0])
        self._sessions_data["active_id"] = cur["id"]
        self._saved_turns = list(cur.get("turns", []))[-40:]
        self._sync_histories_from_turns()

    def _active_session(self) -> dict[str, Any]:
        sid = self._sessions_data.get("active_id")
        for s in self._sessions_data.get("sessions", []):
            if s.get("id") == sid:
                return s
        s = {"id": uuid.uuid4().hex[:8], "title": "New chat", "updated_at": time.time(), "turns": []}
        self._sessions_data.setdefault("sessions", []).insert(0, s)
        self._sessions_data["active_id"] = s["id"]
        return s

    def save_history_now(self):
        try:
            cur = self._active_session()
            cur["turns"] = self._saved_turns[-40:]
            cur["updated_at"] = time.time()
            first_u = next((m.get("text", "") for m in cur["turns"] if m.get("role") == "user"), "")
            if first_u:
                cur["title"] = first_u.replace("\n", " ")[:42]
            # Keep up to 25 most recent non-empty sessions + active
            kept = [
                s for s in self._sessions_data.get("sessions", [])
                if s.get("id") == cur["id"] or s.get("turns")
            ]
            kept.sort(key=lambda s: s.get("updated_at", 0), reverse=True)
            self._sessions_data["sessions"] = kept[:25]
            SESSIONS_PATH.write_text(
                json.dumps(self._sessions_data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_turn(self, user_text: str, reply_text: str, user_ts: str | None = None):
        now_ts = time.strftime("%I:%M %p").lstrip("0")
        if user_text:
            self._saved_turns.append({"role": "user", "text": user_text, "ts": user_ts or now_ts})
        if reply_text:
            self._saved_turns.append({"role": "assistant", "text": reply_text, "ts": now_ts})
        self._saved_turns = self._saved_turns[-40:]
        self.save_history_now()

    def get_saved_turns(self) -> list[dict[str, str]]:
        return list(self._saved_turns)

    def list_sessions(self) -> list[dict[str, Any]]:
        active_id = self._sessions_data.get("active_id")
        out = []
        for s in sorted(self._sessions_data.get("sessions", []), key=lambda x: x.get("updated_at", 0), reverse=True):
            turns = s.get("turns") or []
            if not turns and s.get("id") != active_id:
                continue
            out.append({
                "id": s["id"],
                "title": s.get("title") or "New chat",
                "count": len(turns),
                "active": s["id"] == active_id,
            })
        return out

    def switch_session(self, session_id: str) -> list[dict[str, str]]:
        self.save_history_now()
        for s in self._sessions_data.get("sessions", []):
            if s.get("id") == session_id:
                self._sessions_data["active_id"] = session_id
                self._saved_turns = list(s.get("turns", []))[-40:]
                self._sync_histories_from_turns()
                self.save_history_now()
                return list(self._saved_turns)
        return list(self._saved_turns)

    def _resolve_model(self) -> str:
        prov = self.cfg.get("provider", "gemini")
        models = self.cfg.get("models", {})
        if models.get(prov):
            return models[prov]
        if prov == "gemini" and self.cfg.get("gemini_model"):
            return self.cfg["gemini_model"]
        return PROVIDERS.get(prov, PROVIDERS["gemini"])["default_model"]

    def reload_config(self):
        self.cfg = load_config()
        self.provider = self.cfg.get("provider", "gemini")
        self.model = self._resolve_model()

    def _system_prompt(self) -> str:
        user_name = (self.cfg.get("user_name") or "").strip()
        lang = (self.cfg.get("language") or "English").strip()
        extra = []
        if user_name:
            extra.append(f"The user's name is {user_name}.")
        if lang and lang.lower() != "english":
            extra.append(f"Reply in {lang} unless the user writes in another language.")
        if extra:
            return BASE_SYSTEM_PROMPT + "\n" + " ".join(extra)
        return BASE_SYSTEM_PROMPT

    def _emit_status(self, text: str):
        if self.status_fn is not None:
            try:
                self.status_fn(text)
            except Exception:
                pass

    def reset(self):
        """Archive current session (if non-empty) and start a fresh chat session."""
        if self._saved_turns:
            self.save_history_now()
        else:
            # Remove empty current session before creating a fresh one
            sid = self._sessions_data.get("active_id")
            self._sessions_data["sessions"] = [
                s for s in self._sessions_data.get("sessions", []) if s.get("id") != sid
            ]
        new_sid = uuid.uuid4().hex[:8]
        self._sessions_data.setdefault("sessions", []).insert(
            0, {"id": new_sid, "title": "New chat", "updated_at": time.time(), "turns": []}
        )
        self._sessions_data["active_id"] = new_sid
        self._saved_turns.clear()
        self.gemini_history.clear()
        self.oai_history.clear()
        self.save_history_now()

    def _ask_confirm(self, title: str, details: str) -> bool:
        if self.confirm_fn is None:
            return True
        return bool(self.confirm_fn(title, details))

    def _ensure_sw_tools(self) -> list[dict[str, Any]]:
        if self._sw_tools_cache is None:
            url = self.cfg.get("superworks_mcp_url", "")
            key = self.cfg.get("superworks_api_key", "")
            if not url or not key:
                return []
            self._sw_tools_cache = asyncio.run(_mcp_list_tools(url, key))
        return self._sw_tools_cache

    def _build_tools(self):
        def run_shell(command: str) -> str:
            """Run a shell command on this PC (PowerShell on Windows, Bash on Linux) for ADB, scripts, system info, etc."""
            if DESTRUCTIVE_SHELL_RE.search(command):
                if not self._ask_confirm("Confirm Shell Command", command):
                    return "Action cancelled by user."
            env = os.environ.copy()
            if IS_WIN and r"C:\platform-tools" not in env.get("PATH", ""):
                env["PATH"] = env.get("PATH", "") + r";C:\platform-tools"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            shell_cmd = (
                ["powershell", "-NoProfile", "-Command", command]
                if IS_WIN
                else ["bash", "-lc", command]
            )
            cmd_timeout = 120 if ("adb" in command.lower() and "install" in command.lower()) else 45
            try:
                proc = subprocess.run(
                    shell_cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=cmd_timeout,
                    creationflags=flags,
                )
            except subprocess.TimeoutExpired:
                return f"Command timed out after {cmd_timeout}s. For long-running commands like screenrecord or scrcpy, use run_background(command) instead."
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode == 0:
                return out or "(Command succeeded with no output)"
            return f"Exit {proc.returncode}: {err or out}"

        def adb_screenshot_and_open() -> str:
            """Capture a fresh screenshot from the connected Android/ADB device using a unique timestamped filename and open it on the PC."""
            import tempfile

            adb = "adb"
            if IS_WIN and Path(r"C:\platform-tools\adb.exe").exists():
                adb = r"C:\platform-tools\adb.exe"
            ts = time.strftime("%Y%m%d_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"
            out_path = Path(tempfile.gettempdir()) / f"adb_ss_{ts}.png"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0

            proc = subprocess.run(
                [adb, "exec-out", "screencap", "-p"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=20,
                creationflags=flags,
            )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 1024:
                out_path.write_bytes(proc.stdout)
            else:
                # Fallback via /sdcard/nyx_ss_<ts>.png
                remote = f"/sdcard/nyx_ss_{ts}.png"
                subprocess.run([adb, "shell", "screencap", "-p", remote], stdin=subprocess.DEVNULL, capture_output=True, timeout=20, creationflags=flags)
                subprocess.run([adb, "pull", remote, str(out_path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=20, creationflags=flags)
                subprocess.run([adb, "shell", "rm", "-f", remote], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, creationflags=flags)

            if not out_path.exists() or out_path.stat().st_size < 1024:
                err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
                return f"Failed to capture ADB screenshot: {err or 'no device or empty image'}"

            if IS_WIN:
                os.startfile(str(out_path))
            else:
                opener = shutil.which("xdg-open") or "xdg-open"
                subprocess.Popen([opener, str(out_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Captured fresh ADB screenshot and opened: {out_path}"

        def adb_install_apk(apk_path: str) -> str:
            """Install an APK file onto the connected Android/ADB device (handles spaces in paths and wireless transfers)."""
            p = Path(apk_path.strip().strip('"').strip("'"))
            if not p.exists():
                return f"APK file not found: {p}"
            adb = "adb"
            if IS_WIN and Path(r"C:\platform-tools\adb.exe").exists():
                adb = r"C:\platform-tools\adb.exe"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            try:
                proc = subprocess.run(
                    [adb, "install", "-r", "-d", str(p)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    creationflags=flags,
                )
            except subprocess.TimeoutExpired:
                return f"ADB install timed out after 180s for {p.name}."
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode == 0 and "Success" in out:
                return f"Installed `{p.name}` on the connected Android device."
            return f"ADB install failed (exit {proc.returncode}): {err or out}"

        def adb_pair_device(host_port: str, pairing_code: str) -> str:
            """Pair a wireless Android/ADB device using ip:port and 6-digit pairing code."""
            hp = host_port.strip()
            code = pairing_code.strip()
            adb = "adb"
            if IS_WIN and Path(r"C:\platform-tools\adb.exe").exists():
                adb = r"C:\platform-tools\adb.exe"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            try:
                proc = subprocess.run(
                    [adb, "pair", hp, code],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    creationflags=flags,
                )
            except subprocess.TimeoutExpired:
                return f"ADB pair timed out after 20s for {hp}. Verify wireless debugging pairing dialog is still open."
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode == 0:
                try:
                    dev_res = subprocess.run(
                        [adb, "devices"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        creationflags=flags,
                    )
                    devs = (dev_res.stdout or "").strip()
                except Exception:
                    devs = ""
                return f"{out or 'Paired successfully.'}\n{devs}".strip()
            return f"ADB pair failed (exit {proc.returncode}): {err or out}"

        def _adb_exe() -> str:
            if IS_WIN and Path(r"C:\platform-tools\adb.exe").exists():
                return r"C:\platform-tools\adb.exe"
            return "adb"

        def adb_get_screen() -> str:
            """Capture the connected Android device screen (attached visually) and list UI elements with tap coordinates."""
            import xml.etree.ElementTree as ET

            adb = _adb_exe()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            try:
                p_img = subprocess.run(
                    [adb, "exec-out", "screencap", "-p"],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15, creationflags=flags,
                )
                if p_img.returncode == 0 and p_img.stdout:
                    self._pending_screenshot = p_img.stdout
            except Exception:
                pass

            elements: list[str] = []
            try:
                subprocess.run(
                    [adb, "shell", "uiautomator", "dump", "/sdcard/_nyx_ui.xml"],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=12, creationflags=flags,
                )
                p_xml = subprocess.run(
                    [adb, "shell", "cat", "/sdcard/_nyx_ui.xml"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=10, creationflags=flags,
                )
                xml_txt = (p_xml.stdout or "").strip()
                if "<hierarchy" in xml_txt:
                    xml_txt = xml_txt[xml_txt.index("<hierarchy"):]
                    root = ET.fromstring(xml_txt)
                    for node in root.iter("node"):
                        txt = (node.attrib.get("text") or "").strip()
                        desc = (node.attrib.get("content-desc") or "").strip()
                        rid = (node.attrib.get("resource-id") or "").split("/")[-1]
                        clickable = node.attrib.get("clickable") == "true"
                        bounds = node.attrib.get("bounds") or ""
                        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
                        if not m:
                            continue
                        x1, y1, x2, y2 = map(int, m.groups())
                        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                        if txt or desc or (clickable and (x2 - x1) > 10 and (y2 - y1) > 10):
                            label = txt or desc or rid or "element"
                            elements.append(f"- {label!r} (tap {cx}, {cy}){' [clickable]' if clickable else ''}")
                            if len(elements) >= 45:
                                break
            except Exception as exc:
                elements.append(f"(UI dump unavailable: {exc})")

            if not elements and not self._pending_screenshot:
                return "Failed to read connected Android screen (check `adb devices`)."
            return "Android screen captured.\nVisible UI elements:\n" + ("\n".join(elements) if elements else "(No XML elements; inspect attached screenshot.)")

        def adb_tap(x: int, y: int) -> str:
            """Tap at (x, y) on the connected Android device."""
            adb = _adb_exe()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            proc = subprocess.run(
                [adb, "shell", "input", "tap", str(int(x)), str(int(y))],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=flags,
            )
            if proc.returncode == 0:
                return f"Tapped ({int(x)}, {int(y)}) on Android device."
            return f"ADB tap failed: {(proc.stderr or proc.stdout).strip()}"

        def adb_swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> str:
            """Swipe from (x1, y1) to (x2, y2) on the connected Android device."""
            adb = _adb_exe()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            proc = subprocess.run(
                [adb, "shell", "input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(max(50, int(duration_ms)))],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=flags,
            )
            if proc.returncode == 0:
                return f"Swiped ({x1}, {y1}) -> ({x2}, {y2}) on Android device."
            return f"ADB swipe failed: {(proc.stderr or proc.stdout).strip()}"

        def adb_input_text(text: str) -> str:
            """Type text into the focused field on the connected Android device."""
            adb = _adb_exe()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            escaped = text.replace(" ", "%s")
            proc = subprocess.run(
                [adb, "shell", "input", "text", escaped],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=flags,
            )
            if proc.returncode == 0:
                return f"Typed text on Android device."
            return f"ADB input text failed: {(proc.stderr or proc.stdout).strip()}"

        def adb_keyevent(keycode: str) -> str:
            """Send an Android keyevent (e.g. KEYCODE_BACK, KEYCODE_HOME, KEYCODE_ENTER)."""
            adb = _adb_exe()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
            proc = subprocess.run(
                [adb, "shell", "input", "keyevent", str(keycode).strip()],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=flags,
            )
            if proc.returncode == 0:
                return f"Sent keyevent {keycode} to Android device."
            return f"ADB keyevent failed: {(proc.stderr or proc.stdout).strip()}"

        def run_background(command: str) -> str:
            """Start a long-running command detached in the background (use for adb shell screenrecord, scrcpy, servers, etc.)."""
            if DESTRUCTIVE_SHELL_RE.search(command):
                if not self._ask_confirm("Confirm Background Command", command):
                    return "Action cancelled by user."
            env = os.environ.copy()
            if IS_WIN and r"C:\platform-tools" not in env.get("PATH", ""):
                env["PATH"] = env.get("PATH", "") + r";C:\platform-tools"
            if IS_WIN:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-Command", command],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=flags,
                )
            else:
                proc = subprocess.Popen(
                    ["bash", "-lc", command],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )
            return f"Started in background (PID {proc.pid}): {command}"

        def superworks_list_tools(query: str = "") -> str:
            """Search available Superworks MCP tools by keyword (e.g. 'chat', 'dm', 'clock', 'employee', 'leave') and return their names and input schemas."""
            tools = self._ensure_sw_tools()
            if not tools:
                return "Superworks MCP is not configured."
            needle = query.lower().strip()
            matches = [
                t
                for t in tools
                if not needle
                or needle in t["name"].lower()
                or needle in t["description"].lower()
            ]
            lines = []
            for t in matches[:20]:
                schema = json.dumps(t["inputSchema"], ensure_ascii=False)
                lines.append(f"- {t['name']}: {t['description']}\n  schema: {schema}")
            return "\n".join(lines) if lines else f"No Superworks tools matched '{query}'."

        def superworks_call(tool_name: str, arguments_json: str = "{}") -> str:
            """Call a Superworks MCP tool by exact tool_name with a JSON string of arguments."""
            url = self.cfg.get("superworks_mcp_url", "")
            key = self.cfg.get("superworks_api_key", "")
            if not url or not key:
                return "Superworks MCP is not configured."
            try:
                args = json.loads(arguments_json) if arguments_json.strip() else {}
            except json.JSONDecodeError as exc:
                return f"Invalid arguments_json: {exc}"

            if tool_name in SENSITIVE_SUPERWORKS_TOOLS:
                preview = f"Tool: {tool_name}\nArguments: {json.dumps(args, indent=2, ensure_ascii=False)}"
                if not self._ask_confirm("Confirm Superworks Action", preview):
                    return "Action cancelled by user."

            res = asyncio.run(_mcp_call_tool(url, key, tool_name, args))
            return res[:12000] + ("\n...(truncated)" if len(res) > 12000 else "")

        def take_screenshot(show_grid: bool = True) -> str:
            """Capture the Windows screen as a PNG and save it for visual inspection. Returns screen size and active window."""
            res = gui.take_screenshot(show_grid=show_grid)
            self._pending_screenshot = res[1].data
            return res[0]

        def find_and_open(name: str, kind: str = "folder") -> str:
            """Search common PC locations (Desktop, Documents, Downloads, OneDrive, D:\\, F:\\, etc.) for a folder or file by name (supports typos/partial names) and open it."""
            query = name.strip().lower()
            for suffix in (" folder", " directory", " dir"):
                if query.endswith(suffix):
                    query = query[: -len(suffix)].strip()
            if not query:
                return "No folder or file name provided."

            home = Path.home()
            roots = [
                home / "Desktop",
                home / "Documents",
                home / "Downloads",
                home,
            ]
            if IS_WIN:
                roots.append(home / "OneDrive")
                for drive in ("D:\\", "E:\\", "F:\\"):
                    if os.path.exists(drive):
                        roots.append(Path(drive))
            else:
                for p in (home / "Projects", Path("/mnt")):
                    if p.exists():
                        roots.append(p)

            skip_dirs = {
                "node_modules", ".git", "__pycache__", "appdata",
                "windows", "program files", "program files (x86)",
                "$recycle.bin", "system volume information", "__macosx",
            }
            q_tokens = set(re.findall(r"[a-z0-9]+", query))
            candidates: list[tuple[float, Path]] = []
            seen: set[str] = set()

            def scan(path: Path, depth: int):
                if depth > 3:
                    return
                try:
                    with os.scandir(path) as it:
                        for entry in it:
                            ename = entry.name
                            elower = ename.lower()
                            if elower in skip_dirs or elower.startswith("."):
                                continue
                            full = str(entry.path)
                            if full in seen:
                                continue
                            seen.add(full)
                            is_dir = entry.is_dir(follow_symlinks=False)
                            want = (
                                (kind == "folder" and is_dir)
                                or (kind == "file" and not is_dir)
                                or (kind == "any")
                            )
                            if want:
                                e_tokens = set(re.findall(r"[a-z0-9]+", elower))
                                score = 0.0
                                if elower == query:
                                    score = 10.0
                                elif query in elower:
                                    score = 5.0 + len(query) / max(len(elower), 1)
                                else:
                                    overlap = len(q_tokens & e_tokens)
                                    ratio = difflib.SequenceMatcher(None, query, elower).ratio()
                                    if overlap > 0 or ratio >= 0.55:
                                        score = overlap * 2.0 + ratio
                                if score >= 1.5:
                                    candidates.append((score, Path(full)))
                            if is_dir and depth < 3:
                                scan(Path(full), depth + 1)
                except OSError:
                    pass

            for r in roots:
                if r.exists():
                    scan(r, 0)

            if not candidates:
                return f"Could not find any {kind} matching '{name}' on this PC."

            candidates.sort(key=lambda item: (-item[0], len(str(item[1]))))
            _, best_path = candidates[0]
            if IS_WIN:
                if best_path.is_dir():
                    subprocess.Popen(["explorer.exe", str(best_path)])
                else:
                    os.startfile(str(best_path))
            else:
                opener = shutil.which("xdg-open") or "xdg-open"
                subprocess.Popen([opener, str(best_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Opened: {best_path}"

        def press_hotkey(keys: list[str]) -> str:
            """Press a single key or hotkey combination, e.g. ['enter'], ['ctrl', 'l'], ['alt', 'tab']."""
            combo = "+".join(k.lower() for k in keys)
            if combo in {"alt+f4", "ctrl+w", "ctrl+shift+w", "ctrl+q"}:
                if not self._ask_confirm("Confirm Window Close Hotkey", f"Hotkey: {combo}"):
                    return "Action cancelled by user."
            return gui.press_hotkey(keys)

        def read_self_file(filename: str, start_line: int = 1, end_line: int = 120) -> str:
            """Read lines from one of Nyx's own source/config files inside the app directory."""
            target = (APP_DIR / filename).resolve()
            if not str(target).startswith(str(APP_DIR.resolve())) or not target.is_file():
                return f"File not found inside app directory: {filename}"
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            s = max(1, int(start_line))
            e = min(len(lines), max(s, int(end_line)))
            return "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))

        def update_self_file(filename: str, old_text: str, new_text: str) -> str:
            """Safely update one of Nyx's own Python/config files with user confirmation and syntax check."""
            target = (APP_DIR / filename).resolve()
            if not str(target).startswith(str(APP_DIR.resolve())) or not target.is_file():
                return f"File not found inside app directory: {filename}"
            if target.name in {"nyx_config.json", "nyx_history.json"}:
                return "Use Settings UI to modify private config/history files."
            content = target.read_text(encoding="utf-8")
            if old_text not in content:
                return f"Could not find exact old_text in {filename}."
            preview = f"File: {filename}\nReplace:\n{old_text[:300]}\nWith:\n{new_text[:300]}"
            if not self._ask_confirm("Confirm Self-Improvement Edit", preview):
                return "Self-edit cancelled by user."
            updated = content.replace(old_text, new_text, 1)
            backup = content
            target.write_text(updated, encoding="utf-8")
            if target.suffix == ".py":
                try:
                    py_compile.compile(str(target), doraise=True)
                except py_compile.PyCompileError as exc:
                    target.write_text(backup, encoding="utf-8")
                    return f"Reverted edit due to syntax error: {exc}"
            return f"Updated {filename} successfully. Restart Nyx to apply Python code changes."

        self._pending_screenshot: bytes | None = None

        return [
            find_and_open,
            adb_screenshot_and_open,
            adb_get_screen,
            adb_tap,
            adb_swipe,
            adb_input_text,
            adb_keyevent,
            adb_install_apk,
            adb_pair_device,
            run_shell,
            run_background,
            superworks_list_tools,
            superworks_call,
            read_self_file,
            update_self_file,
            gui.open_app_or_url,
            gui.list_windows,
            gui.focus_window,
            gui.find_elements,
            gui.click_element,
            take_screenshot,
            gui.click,
            gui.type_text,
            press_hotkey,
            gui.scroll,
        ]

    def _run_provider_once(
        self,
        prov: str,
        user_text: str,
        cancel_check: Optional[Callable[[], bool]],
        audio_bytes: Optional[bytes],
        file_paths: Optional[list[str]] = None,
    ) -> str:
        old_p, old_m = self.provider, self.model
        try:
            self.provider = prov
            models = self.cfg.get("models", {})
            if prov == old_p:
                self.model = old_m
            else:
                self.model = models.get(prov) or PROVIDERS[prov]["default_model"]
            if prov == "gemini":
                return self._chat_gemini(user_text, cancel_check, audio_bytes, file_paths)
            if prov == "claude":
                return self._chat_claude(user_text, cancel_check, audio_bytes)
            return self._chat_openai_compat(user_text, cancel_check, audio_bytes)
        finally:
            self.provider, self.model = old_p, old_m

    def chat(
        self,
        user_text: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
        audio_bytes: Optional[bytes] = None,
        file_paths: Optional[list[str]] = None,
    ) -> str:
        user_ts = time.strftime("%I:%M %p").lstrip("0")
        last_err: Exception | None = None
        reply = ""
        for attempt in range(3):
            if cancel_check and cancel_check():
                return "(Stopped by user.)"
            try:
                reply = self._run_provider_once(
                    self.provider, user_text, cancel_check, audio_bytes, file_paths
                )
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                msg = str(exc).lower()
                if any(k in msg for k in ("11001", "getaddrinfo", "timeout", "timed out", "429", "connect")):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break

        if last_err is not None and not (cancel_check and cancel_check()):
            # If Gemini hit 429 on primary model, try alternate Gemini model with separate quota
            if self.provider == "gemini" and "429" in str(last_err):
                for alt_gem in ("gemini-3.1-flash-lite", "gemini-2.5-flash"):
                    if alt_gem == self.model:
                        continue
                    old_m = self.model
                    try:
                        self.model = alt_gem
                        reply = self._run_provider_once(
                            "gemini", user_text, cancel_check, audio_bytes, file_paths
                        )
                        if reply == "(Stopped by user.)":
                            return reply
                        reply = f"[{alt_gem}] {reply}"
                        last_err = None
                        break
                    except Exception:
                        continue
                    finally:
                        self.model = old_m

        if last_err is not None and not (cancel_check and cancel_check()):
            # Try backup configured providers if primary failed
            for alt in ("groq", "openrouter", "gemini", "ollama"):
                if cancel_check and cancel_check():
                    return "(Stopped by user.)"
                if alt == self.provider:
                    continue
                if alt != "ollama" and not get_provider_key(alt, self.cfg):
                    continue
                try:
                    reply = self._run_provider_once(
                        alt, user_text, cancel_check, audio_bytes, file_paths
                    )
                    if reply == "(Stopped by user.)":
                        return reply
                    reply = f"[{PROVIDERS[alt]['label']} backup] {reply}"
                    last_err = None
                    break
                except Exception:
                    continue

        if last_err is not None:
            err_s = str(last_err)
            if "11001" in err_s or "getaddrinfo" in err_s.lower():
                return "Network/DNS error (getaddrinfo failed). Check your internet connection or switch to Ollama (offline) in Settings."
            if "429" in err_s:
                return "Gemini free-tier quota limit reached (429). Wait ~30s, create a key in a NEW Google Cloud project, or switch to Groq/OpenRouter in Settings -> AI & Voice."
            return f"Error: {err_s[:240]}"

        if reply != "(Stopped by user.)":
            if user_text:
                label = user_text
            elif file_paths:
                label = "📎 " + ", ".join(Path(p).name for p in file_paths)
            else:
                label = "🎤 Voice instruction"
            self._save_turn(label, reply, user_ts=user_ts)
        return reply

    def _chat_gemini(
        self,
        user_text: str,
        cancel_check: Optional[Callable[[], bool]],
        audio_bytes: Optional[bytes],
        file_paths: Optional[list[str]] = None,
    ) -> str:
        key = get_gemini_api_key(self.cfg)
        if not key:
            return "Missing Gemini API key. Open Settings -> AI & Voice to add it."
        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=30_000),
        )
        tools = self._build_tools()
        tool_map = {fn.__name__: fn for fn in tools}

        parts: list[types.Part] = []
        if audio_bytes:
            parts.append(types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav"))
            parts.append(
                types.Part.from_text(
                    text=user_text
                    or "Listen to the user's voice instruction, briefly state what you heard, and execute ONLY what they asked."
                )
            )
        else:
            attach_notes = []
            for fp in file_paths or []:
                p = Path(fp)
                if not p.is_file():
                    continue
                ext = p.suffix.lower()
                mime_map = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".gif": "image/gif",
                    ".bmp": "image/bmp",
                }
                if ext in mime_map:
                    parts.append(types.Part.from_bytes(data=p.read_bytes(), mime_type=mime_map[ext]))
                    attach_notes.append(f"[Attached image: {p}]")
                else:
                    attach_notes.append(f"[Attached file: {p}]")
                    if ext in {".txt", ".md", ".py", ".json", ".csv", ".log", ".yaml", ".yml"} and p.stat().st_size <= 32768:
                        attach_notes.append(f"Content of {p.name}:\n{p.read_text(encoding='utf-8', errors='replace')}")
            combined = user_text
            if attach_notes:
                combined = (user_text + "\n\n" if user_text else "Analyze or act on the attached file(s):\n\n") + "\n".join(attach_notes)
            parts.append(types.Part.from_text(text=combined))

        self.gemini_history.append(types.Content(role="user", parts=parts))

        config = types.GenerateContentConfig(
            system_instruction=self._system_prompt(),
            tools=tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
        )

        last_tool_results: list[str] = []
        for _ in range(20):
            if cancel_check and cancel_check():
                return "(Stopped by user.)"
            try:
                resp = client.models.generate_content(
                    model=self.model,
                    contents=self.gemini_history,
                    config=config,
                )
            except Exception as exc:
                if last_tool_results:
                    return "\n".join(last_tool_results)
                raise exc
            if cancel_check and cancel_check():
                return "(Stopped by user.)"
            if not resp.candidates:
                return "\n".join(last_tool_results) if last_tool_results else "Gemini returned no response candidates."
            cand = resp.candidates[0]
            if not cand.content or not cand.content.parts:
                reason = getattr(cand, "finish_reason", "unknown")
                return "\n".join(last_tool_results) if last_tool_results else f"No response content returned (finish_reason: {reason})."
            self.gemini_history.append(cand.content)

            fn_calls = [p.function_call for p in (cand.content.parts or []) if p.function_call]
            if not fn_calls:
                text_parts = [p.text for p in (cand.content.parts or []) if p.text]
                return "\n".join(text_parts).strip() or ("\n".join(last_tool_results) if last_tool_results else "(Done)")

            response_parts = []
            extra_image_parts = []
            for fc in fn_calls:
                if cancel_check and cancel_check():
                    return "(Stopped by user.)"
                self._emit_status(f"Running {fc.name}...")
                fn = tool_map.get(fc.name)
                args = dict(fc.args or {})
                try:
                    result = fn(**args) if fn else f"Unknown tool: {fc.name}"
                except Exception as exc:
                    result = f"Tool error: {exc}"
                last_tool_results = [str(result)]

                response_parts.append(
                    types.Part.from_function_response(
                        name=fc.name,
                        response={"result": str(result)},
                    )
                )
                if fc.name in ("take_screenshot", "adb_get_screen") and self._pending_screenshot:
                    extra_image_parts.append(
                        types.Part.from_bytes(
                            data=self._pending_screenshot, mime_type="image/png"
                        )
                    )
                    self._pending_screenshot = None

            self.gemini_history.append(
                types.Content(role="user", parts=response_parts + extra_image_parts)
            )

        return "Reached maximum tool-calling steps without a final answer."

    def _transcribe_with_gemini_fallback(self, audio_bytes: bytes) -> str:
        """If current provider isn't Gemini, use Gemini (if key exists) or local Vosk to transcribe audio."""
        gem_key = get_gemini_api_key(self.cfg)
        if gem_key:
            try:
                client = genai.Client(api_key=gem_key)
                resp = client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=[
                        types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav"),
                        types.Part.from_text(text="Transcribe this audio verbatim. Return only the spoken words."),
                    ],
                )
                return (resp.text or "").strip()
            except Exception:
                pass
        return "(Voice audio could not be transcribed for this provider; switch to Gemini for native audio.)"

    def _chat_openai_compat(
        self,
        user_text: str,
        cancel_check: Optional[Callable[[], bool]],
        audio_bytes: Optional[bytes],
    ) -> str:
        info = PROVIDERS[self.provider]
        key = get_provider_key(self.provider, self.cfg)
        if self.provider != "ollama" and not key:
            return f"Missing {info['label']} API key. Open Settings -> AI & Voice to add it."

        if audio_bytes and not user_text:
            user_text = self._transcribe_with_gemini_fallback(audio_bytes)

        tools = self._build_tools()
        tool_map = {fn.__name__: fn for fn in tools}
        oai_tools = [_fn_to_openai_schema(fn) for fn in tools]

        self.oai_history.append({"role": "user", "content": user_text})
        headers = {"Content-Type": "application/json"}
        if self.provider != "ollama":
            headers["Authorization"] = f"Bearer {key}"

        for _ in range(20):
            if cancel_check and cancel_check():
                return "(Stopped by user.)"
            messages = [{"role": "system", "content": self._system_prompt()}] + self.oai_history
            resp = httpx2.post(
                f"{info['base_url']}/chat/completions",
                headers=headers,
                json={
                    "model": self.model,
                    "messages": messages,
                    "tools": oai_tools,
                    "tool_choice": "auto",
                },
                timeout=60.0,
            )
            if resp.status_code != 200:
                return f"{info['label']} API error ({resp.status_code}): {resp.text[:220]}"

            data = resp.json()
            msg = data["choices"][0]["message"]
            self.oai_history.append(msg)

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return (msg.get("content") or "").strip() or "(Done)"

            for tc in tool_calls:
                if cancel_check and cancel_check():
                    return "(Stopped by user.)"
                fname = tc["function"]["name"]
                self._emit_status(f"Running {fname}...")
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                fn = tool_map.get(fname)
                try:
                    result = fn(**args) if fn else f"Unknown tool: {fname}"
                except Exception as exc:
                    result = f"Tool error: {exc}"
                self.oai_history.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": str(result),
                    }
                )

        return "Reached maximum tool-calling steps without a final answer."

    def _chat_claude(
        self,
        user_text: str,
        cancel_check: Optional[Callable[[], bool]],
        audio_bytes: Optional[bytes],
    ) -> str:
        key = get_provider_key("claude", self.cfg)
        if not key:
            return "Missing Claude API key. Open Settings -> AI & Voice to add it."

        if audio_bytes and not user_text:
            user_text = self._transcribe_with_gemini_fallback(audio_bytes)

        tools = self._build_tools()
        tool_map = {fn.__name__: fn for fn in tools}
        claude_tools = [
            {
                "name": s["function"]["name"],
                "description": s["function"]["description"],
                "input_schema": s["function"]["parameters"],
            }
            for s in (_fn_to_openai_schema(fn) for fn in tools)
        ]

        self.oai_history.append({"role": "user", "content": user_text})
        headers = {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        for _ in range(20):
            if cancel_check and cancel_check():
                return "(Stopped by user.)"
            resp = httpx2.post(
                f"{PROVIDERS['claude']['base_url']}/messages",
                headers=headers,
                json={
                    "model": self.model,
                    "max_tokens": 1024,
                    "system": self._system_prompt(),
                    "messages": self.oai_history,
                    "tools": claude_tools,
                },
                timeout=60.0,
            )
            if resp.status_code != 200:
                return f"Claude API error ({resp.status_code}): {resp.text[:220]}"

            data = resp.json()
            blocks = data.get("content") or []
            self.oai_history.append({"role": "assistant", "content": blocks})

            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            if not tool_uses:
                texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
                return "\n".join(texts).strip() or "(Done)"

            tool_results = []
            for tu in tool_uses:
                if cancel_check and cancel_check():
                    return "(Stopped by user.)"
                fname = tu["name"]
                self._emit_status(f"Running {fname}...")
                fn = tool_map.get(fname)
                args = tu.get("input") or {}
                try:
                    result = fn(**args) if fn else f"Unknown tool: {fname}"
                except Exception as exc:
                    result = f"Tool error: {exc}"
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu["id"],
                        "content": str(result),
                    }
                )
            self.oai_history.append({"role": "user", "content": tool_results})

        return "Reached maximum tool-calling steps without a final answer."
