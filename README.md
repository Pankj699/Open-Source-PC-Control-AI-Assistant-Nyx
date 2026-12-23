# Nyx — Animated AI Desktop Companion

**Nyx** is an open-source, Kuro-inspired floating 3D black-cat AI assistant for Windows that talks, tracks your cursor, reacts to drags, and executes real tasks on your PC.

## Features
- **Animated 60 FPS Desktop Pet:** Cursor-tracking eyes, natural blinking, animated 3D tail, lime-green ground aura, sparkle particles, throw momentum, and dizzy `> <` eyes on fast drags.
- **5-Button Radial Arc Menu:** Right-click Nyx for **Chat**, **Talk**, **Focus Timer** (15/25/50m + Break), **Settings**, and **Quit**.
- **Multi-Provider AI Brain:** Supports **Gemini** (free), **Groq** (free), **OpenRouter** (free), **Ollama** (offline), **OpenAI**, and **Claude** with a built-in connection tester.
- **PC, ADB & GUI Control:** Run PowerShell/ADB commands, smart fuzzy folder/file search (`find_and_open`), open URLs/apps, and Windows UI Automation (`windows_gui_mcp.py`).
- **Superworks Remote MCP:** Connect your Superworks MCP key for direct DMs, Clock In/Out, and timing queries with inline **Confirm / Cancel** safety prompts.
- **Voice & Offline Wake Word:** Push-to-talk `🎤` button, optional **"Hi Nyx"** offline wake-word listener (Vosk), and Windows TTS voice replies.

## Quick Start (Windows)
1. Clone this repository:
   ```bash
   git clone <your-repo-url>
   cd nyx-goose-widget
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Copy `nyx_config.example.json` to `nyx_config.json` and add your API key(s) (or configure them in **Right-click → Settings → AI & Voice**).
4. *(Optional, for offline `"Hi Nyx"` wake word)* Download `vosk-model-small-en-us-0.15` into `models/vosk-model-small-en-us-0.15/`.
5. Run Nyx:
   ```bash
   pythonw nyx_widget.py
   ```
