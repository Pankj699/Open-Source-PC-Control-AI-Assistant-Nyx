# Nyx — Open-Source PC Control AI Assistant

**Nyx** is an open-source, Kuro-inspired floating 3D black-cat AI desktop companion for Windows that talks, tracks your cursor, reacts to drags, and executes real tasks on your PC.

## Features
- **Animated 60 FPS Desktop Pet:** Cursor-tracking eyes, natural blinking, animated 3D tail, lime-green ground aura, sparkle particles, throw momentum, and dizzy `> <` eyes on fast drags.
- **5-Button Radial Arc Menu:** Right-click Nyx for **Chat**, **Talk**, **Focus Timer** (`15m / 25m / 50m / Break`), **Settings**, and **Quit**.
- **Multi-Provider AI Brain:** Supports **Gemini** (free), **Groq** (free), **OpenRouter** (free), **Ollama** (offline), **OpenAI**, and **Claude** with a built-in connection **Test** button.
- **PC, ADB & GUI Control:** Run PowerShell/ADB commands, smart fuzzy folder/file search (`find_and_open`), open URLs/apps, and Windows UI Automation (`windows_gui_mcp.py`).
- **Superworks Remote MCP:** Connect your Superworks MCP key for direct DMs, Clock In/Out, and timing queries with inline **Confirm / Cancel** safety prompts.
- **Voice & Offline Wake Word:** Push-to-talk `🎤` button, optional **"Hi Nyx"** offline wake-word listener (Vosk), and Windows TTS voice replies.

---

## Setup Guide (Windows)

### 1. Prerequisites
- **Windows 10 or 11**
- **Python 3.10+** (make sure **Add Python to PATH** is checked during installation)
- An API key from at least one provider (free options: [Google AI Studio (Gemini)](https://aistudio.google.com/app/apikey), [Groq Console](https://console.groq.com/), [OpenRouter](https://openrouter.ai/), or local [Ollama](https://ollama.com/))

### 2. Clone & Install Dependencies
```powershell
git clone https://github.com/Pankj699/Open-Source-PC-Control-AI-Assistant-Nyx.git
cd Open-Source-PC-Control-AI-Assistant-Nyx
pip install -r requirements.txt
```

### 3. Configure Your AI Brain
Copy `nyx_config.example.json` to `nyx_config.json`:
```powershell
copy nyx_config.example.json nyx_config.json
```
You can either:
- **Configure in the app (easiest):** Launch Nyx, **right-click the cat → ⚙ Settings → AI & Voice**, pick your provider (`Gemini`, `Groq`, `OpenRouter`, `Ollama`, `OpenAI`, or `Claude`), paste your API key, click **Test**, and click **Save & Apply**.
- **Or edit `nyx_config.json` / set `GOOGLE_API_KEY`:** Add your key under `api_keys` in `nyx_config.json` (or set a Windows environment variable `GOOGLE_API_KEY`).

### 4. Optional Setup
- **Offline Wake Word (`"Hi Nyx"` / `"Hello Nyx"`):**
  1. Download [`vosk-model-small-en-us-0.15.zip`](https://huggingface.co/rhasspy/vosk-models/resolve/main/en/vosk-model-small-en-us-0.15.zip).
  2. Extract it into `models\vosk-model-small-en-us-0.15\` inside the repo folder.
  3. Make sure a microphone/headset is connected and enable `"Hi Nyx" hands-free` in **Settings → AI & Voice**.
- **Superworks MCP Integration:**
  Add your `superworks_mcp_url` (`https://mcp.superworks.com/mcp`) and `superworks_api_key` in `nyx_config.json`.
- **Android ADB Commands:**
  Install Android Platform Tools (`adb.exe`) in `C:\platform-tools` or add `adb` to your Windows `PATH`.

### 5. Run (Windows)
```powershell
pythonw nyx_widget.py
```
Or double-click **`launch_nyx.vbs`** (you can also create a Desktop shortcut to `launch_nyx.vbs` using `assets\nyx.ico`).

---

## Setup Guide (Linux)

### 1. System Packages (Ubuntu / Debian)
```bash
sudo apt update
sudo apt install -y python3-pip python3-venv libportaudio2 xclip wmctrl xdotool speech-dispatcher
```
*(Note: On Wayland, global hotkeys/screen clicking work best under an X11 session or XWayland.)*

### 2. Clone, Install & Run
```bash
git clone https://github.com/Pankj699/Open-Source-PC-Control-AI-Assistant-Nyx.git
cd Open-Source-PC-Control-AI-Assistant-Nyx
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp nyx_config.example.json nyx_config.json
python3 nyx_widget.py
```

---

## Controls
- **Left-click Nyx:** Open / hide the chat window.
- **Right-click Nyx:** Open / close the 5-button radial menu (**Chat**, **Talk**, **Focus**, **Settings**, **Quit**).
- **Drag & toss Nyx:** Move anywhere on screen (shake fast for dizzy eyes and tail whip!).
- **Up / Down arrows in chat:** Cycle through previously sent prompts.

## License
[MIT](LICENSE)
