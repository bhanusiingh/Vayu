# Vayu — Local-First Windows 11 Desktop AI Assistant

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2011-0078D6?logo=windows11&logoColor=white)
![LLM](https://img.shields.io/badge/Ollama-qwen3.5%3A4b-000000)
![UI](https://img.shields.io/badge/UI-PySide6%20Ghost%20HUD-41CD52)
![Tests](https://img.shields.io/badge/Tests-433%20Passing-22C55E)

**Vayu** is a privacy-first, offline-capable AI desktop assistant for Windows 11 powered by local **Ollama (`qwen3.5:4b`)** running at **100% GPU VRAM**, a non-intrusive **PySide6 Ghost HUD**, **37 built-in tools**, **12 native zero-admin Windows quick toggles**, **universal app launching**, **screen vision with WinRT OCR/UIA click grounding**, and **resilient offline voice** (Faster-Whisper + Piper TTS).

---

## Key Features

### Zero-Focus Ghost HUD & Screen-Share Privacy
* **No Focus Disruption (`WS_EX_NOACTIVATE`):** Spawns flush at the top-center of your display (`10px` margin, freely draggable) using `SW_SHOWNOACTIVATE` and `WM_MOUSEACTIVATE -> MA_NOACTIVATE`, so summoning or interacting with Vayu never steals OS focus from your active IDE, game, or browser.
* **Ghost Typing:** Click the input bar to type directly into Vayu via a low-level keyboard hook (`WH_KEYBOARD_LL`) without shifting window focus.
* **Screen-Share Exclusion (`WDA_EXCLUDEFROMCAPTURE`):** All three overlay surfaces (`VayuHUD`, `VayuWaveOverlay`, `VayuCursorOverlay`) enforce Windows Ring-3 capture exclusion (`0x11`) so Vayu stays hidden during Discord, Google Meet, Zoom, and OBS screen shares.
* **Clean Wrapping UI:** Dedicated non-overlapping `18px` inline hover-hint strip (zero native `QToolTip` popups) and `FlowLayout` wrapping tool pills with zero horizontal overflow.

### Screen Vision & Pixel-Accurate Grounding
* **`1280x720` Screen Vision:** Captures the active screen cleanly for multimodal reasoning while staying inside a 6 GB GPU VRAM envelope.
* **Deterministic Clicking (`click_target_id`, `click_screen_text`, `click_ui_element`):** Combines dark-mode-aware Windows 11 **WinRT OCR** (automatic inversion + 2x upscaling + cross-line word-span matching) and **.NET UIAutomationClient** to locate buttons, options, and window controls by exact physical pixel coordinates—filtering out browser chrome and taskbar clutter automatically.
* **Normalized `0–1000` Visual Grid:** Falls back to a labeled `0–1000` Pillow coordinate grid for unlabeled icons and canvases.
* **Scoped Vision Execution:** Read-only screen queries (`F9`) run stateless and tool-free (`tools=[]`) for instant answers, while screen-action prompts (`F10`) scope exclusively to the 5 click/type tools.

### Dual-Mode Cursor Control
* **Virtual Mode (`Cursor: Vayu` — Default):** Renders Vayu's own glowing cyan vector cursor (`VayuCursorOverlay`) with click ripples; saves your real cursor position, fires DPI-safe `SendInput` clicks (`MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`), and restores your pointer immediately.
* **Real Mode (`Cursor: Real`):** Smooth cubic-eased control over the hardware mouse with an instant **human-override kill switch** (nudging your mouse `> 40px` or pressing `Esc` cancels control immediately).
* Toggle anytime via the top toolbar icon, footer pill, or chat/voice commands.

### 12 Native Windows 11 Quick Toggles (Zero Admin)
Bundled into one unified `system_toggle` tool backed by a **<50 ms English + Hinglish Fast-Path router** (no LLM latency for routine toggles):

| Toggle | Native Windows 11 Backend | Example Commands |
| :--- | :--- | :--- |
| **Wi-Fi** | WinRT `Windows.Devices.Radios` | `"wifi off"`, `"wifi chalu karo"` |
| **Bluetooth** | WinRT `Windows.Devices.Radios` | `"bluetooth on"`, `"bluetooth band karo"` |
| **Mobile Hotspot** | WinRT `NetworkOperatorTetheringManager` (real SSID/password readout) | `"hotspot on"`, `"hotspot kholo"` |
| **Night Light** | Windows `CloudStore` `BlueLightReduction` registry state | `"night light on"`, `"warm screen off"` |
| **Display Brightness** | WMI `WmiMonitorBrightnessMethods` | `"brightness 40%"`, `"screen dim karo"` |
| **Speaker Volume & Mute** | Core Audio `IAudioEndpointVolume` | `"mute audio"`, `"volume 60%"` |
| **Microphone Mute** | Core Audio capture endpoint | `"mute mic"`, `"mic off"` |
| **Dark / Light Mode** | `Personalize` registry + `WM_SETTINGCHANGE` broadcast | `"dark mode on"`, `"light mode"` |
| **Keep Awake (Caffeine)** | Win32 `SetThreadExecutionState` (auto-resets on exit) | `"keep awake on"`, `"sleep band karo"` |
| **Hide Desktop Icons** | Win32 `SHELLDLL_DefView` toggle | `"hide desktop icons"`, `"show desktop icons"` |
| **Pin Active Window** | Win32 `SetWindowPos` (`HWND_TOPMOST`) | `"pin this window"`, `"unpin window"` |
| **Power & Screen** | `LockWorkStation` / `SC_MONITORPOWER` / `SetSuspendState` *(sleep gated by safety confirmation)* | `"lock pc"`, `"turn off screen"` |

### Universal Windows 11 App Launcher
* Indexes every installed app on your PC with a 5-minute TTL cache combining **Microsoft Store / UWP AUMIDs** (`Get-StartApps`), **Start Menu `.lnk` shortcuts**, and **Registry `App Paths`** (`HKLM` / `HKCU`).
* Fuzzy-matches typos and aliases (e.g., `"vs code"`, `"calculator"`, `"nitrosense"`, `"brave"`) and suggests top 3 closest installed apps if not found.

### Resilient Offline Voice & 16k Context Guard
* **Offline Voice Pipeline:** Faster-Whisper STT + Piper TTS + OpenWakeWord with resilient PortAudio host-API fallback (**WASAPI → DirectSound → MME → WDM-KS callback adapter**) and automatic NumPy `16 kHz` mono resampling.
* **16k Context Window Guard (`NUM_CTX = 16384`):** Automatically strips historical screenshots from prior turns, compacts stale tool traces, caps tool outputs at 1,800 chars, trims history at a 75% token budget, and auto-recovers from Ollama HTTP `400` context errors and malformed tool XML (`500` / `-1`).
* **Persistent SQLite Memory & Lazy CLI:** Local SQLite memory store (`data/vayu_memory.db`) plus a fast terminal mode (`python -m vayu`) that stays completely free of `PySide6` imports.

---

## Default Hotkeys

Vayu defaults to a **modifier-free `single_key` profile** (intercepted cleanly via `WH_KEYBOARD_LL`), with a `legacy` (`Ctrl+Alt+*`) profile available in `.env`. Every key is customizable via `.env`.

| Key (`single_key`) | Action |
| :--- | :--- |
| **`F8`** | Show / Hide Vayu Ghost HUD |
| **`F9`** | 1-Press Quick Screen Read & Answer (stateless, zero-tool vision) |
| **`F10`** | 1-Press Quick Screen Scan & Click (`click_target_id`) |
| **`F7`** | Push-to-Talk Voice Input |
| **`F6`** | Toggle Click-Through Pass-Through Mode |
| **`Pause`** *(configurable, e.g. `Insert`)* | Instant Panic Hide (HUD + Wave + Cursor) |
| **`ScrollLock`** *(configurable, e.g. `F12`)* | Quit Vayu cleanly |

> **Tip for compact laptop keyboards:** If your keyboard lacks `Pause` or `ScrollLock`, set `HOTKEY_PANIC_HIDE=Insert` and `HOTKEY_QUIT=F12` in `.env`.

---

## Project Architecture

```text
Vayu/
├── src/vayu/
│   ├── __main__.py              # Entry point (lazy CLI vs. PySide6 HUD)
│   ├── config.py                # Pydantic settings & defaults
│   ├── core/
│   │   ├── agent.py             # Tool loop, vision scoping, Fast-Path dispatch
│   │   ├── brain.py             # Ollama client, 16k context guard, XML/400 retry
│   │   ├── fast_path.py         # <50ms English + Hinglish regex router
│   │   ├── prompts.py           # System prompt & strict click hierarchy
│   │   └── safety.py            # Confirmation gates for destructive/sleep actions
│   ├── tools/
│   │   ├── app_indexer.py       # Universal UWP + Start Menu + Registry indexer
│   │   ├── system_toggles.py    # 12 native Windows 11 quick toggles
│   │   ├── screen_grounding.py  # Dark-mode WinRT OCR, UIA, Set-of-Mark targets
│   │   ├── cursor_control.py    # Dual-mode (virtual/real) DPI-safe SendInput engine
│   │   ├── desktop_control.py   # Window focus & external HWND helpers
│   │   └── builtin.py           # 37 registered tool definitions
│   ├── ui/
│   │   ├── hud.py               # Ghost HUD, top toolbar, non-overlapping hint strip
│   │   ├── cursor_overlay.py    # Stealth cyan virtual cursor & click ripple
│   │   ├── flow_layout.py       # Wrapping badge layout (zero horizontal overflow)
│   │   ├── hotkeys.py           # WH_KEYBOARD_LL swallowing hook & RegisterHotKey fallback
│   │   └── stealth.py           # WDA_EXCLUDEFROMCAPTURE & WS_EX_NOACTIVATE helpers
│   ├── vision/
│   │   ├── capture.py           # 1280x720 mss capture + 0-1000 Pillow click grid
│   │   └── router.py            # Vision intent & click-grid classification
│   └── voice/
│       ├── audio.py             # Resilient WASAPI/DirectSound/MME/WDM-KS mic capture
│       ├── stt.py / tts.py      # Offline Faster-Whisper & Piper TTS
│       └── session.py           # Barge-in & spoken interrupt management
├── scripts/
│   └── build_exe.py             # PyInstaller standalone Vayu.exe builder
├── tests/                       # 433 unit & headless UI tests
└── .env.example                 # Configuration template
```

---

## Quick Start

### Prerequisites
* **OS:** Windows 11 (64-bit)
* **Python:** 3.12+
* **Local LLM:** [Ollama](https://ollama.com/) with `qwen3.5:4b` pulled (`ollama pull qwen3.5:4b`)
* **Hardware Recommended:** NVIDIA GPU with 6 GB+ VRAM (tested at 100% VRAM on RTX 4050 Laptop GPU)

### 1. Clone & Install
```powershell
git clone [https://github.com/bhanusiingh/Vayu.git](https://github.com/bhanusiingh/Vayu.git)
cd Vayu
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
```

### 2. Run Vayu
* **Desktop Ghost HUD:**
  ```powershell
  .\.venv\Scripts\python.exe -m vayu --hud
  ```
* **Lightweight CLI (zero PySide6 imports):**
  ```powershell
  .\.venv\Scripts\python.exe -m vayu
  ```

### 3. Build Standalone `Vayu.exe`
```powershell
.\.venv\Scripts\python.exe scripts\build_exe.py --name Vayu
Copy-Item .env dist\Vayu\.env -Force
if (Test-Path models) { Copy-Item models dist\Vayu\models -Recurse -Force }
.\dist\Vayu\Vayu.exe
```

---

## Running the Test Suite

```powershell
$env:QT_QPA_PLATFORM="offscreen"
.\.venv\Scripts\pytest.exe -v
```
* **Status:** `433 passed` covering the 16k context guard, tool routing, universal app indexing, all 12 Windows quick toggles, WinRT OCR/UIA click grounding, dual-mode cursor control, Ghost HUD focus retention, `WH_KEYBOARD_LL` hotkeys, and resilient microphone fallback.

---

## Future Scope & Roadmap

* **Remote Phone Companion (Control Laptop from Phone):** A lightweight, PIN-protected local FastAPI web interface reachable from a smartphone over LAN or Mobile Hotspot—allowing you to send text/voice commands, trigger Windows quick toggles (volume, brightness, media, lock/sleep, apps), check laptop status, and chat with your local GPU-hosted Vayu instance from across the room when away from your desk.
* **Pinned Core Memory:** Always-on user profile and standing-instruction memory cards injected cleanly on every turn without manual repetition.
* **Silent Windows Startup Mode:** One-click Windows startup registration (`Vayu.exe --tray`) for seamless background launch at boot.
* **Custom Multi-Step Routines & Macros:** User-defined voice/chat workflows (e.g., `"coding mode"` -> open VS Code, start Docker, enable Keep Awake, dim screen to 60%).
* **Compact Laptop Hotkey Defaults:** Native `Insert` (Panic Hide) and `Numpad *` (Quit) presets for keyboards without dedicated `Pause`/`ScrollLock` keys.

---

## Author

Built by **[Bhanu Pratap Singh](https://github.com/bhanusiingh)** (`linkedin.com/in/bhanup-singh`).
tart Ollama from the system tray so it loads the environment variables, then pull the multimodal model:

```powershell
ollama pull qwen3.5:4b

```

### 2. Clone & Install Vayu

```powershell
git clone [https://github.com/bhanusiingh/Vayu.git](https://github.com/bhanusiingh/Vayu.git)
cd Vayu

python -m venv .venv
.\.venv\Scripts\activate
pip install -e .
.\.venv\Scripts\playwright.exe install chromium
copy .env.example .env

```

### 3. Run Vayu

```powershell
# Fast text CLI (zero voice/GUI overhead on startup)
python -m vayu

# Floating Spotlight Desktop HUD + Windows System Tray daemon (Ctrl+Alt+V / Ctrl+Alt+Space)
python -m vayu --hud

# Start silently in Windows System Tray
python -m vayu --hud --tray

# Silent launcher (no black console window — pinnable to Taskbar or Start Menu)
.\scripts\launch_vayu.bat

# Build a standalone native Windows .exe (`DesktopHost.exe`, optional PyInstaller or Nuitka)
.\.venv\Scripts\python.exe .\scripts\build_exe.py --name DesktopHost --compiler pyinstaller --onefile

# Hands-free voice mode ("Vayu, ...", "Hi Vayu, ...", "Wake up bro, ...")
python -m vayu --voice

# Push-to-Talk voice mode
python -m vayu --ptt
```

#### Pinning or Auto-Starting on Windows 11 Startup
- **Pin / Desktop Shortcut:** Create a shortcut to `scripts\launch_vayu.bat` (uses `.venv\Scripts\pythonw.exe` so zero console window stays open).
- **Auto-Start Silently in Tray:** Press `Win + R`, run `shell:startup`, and drop a shortcut to `scripts\launch_vayu.vbs` inside the Startup folder. Vayu will start silently in the System Tray on sign-in, ready via `Ctrl+Alt+V` (HUD) or `Ctrl+Alt+Space` (Push-to-Talk).

---

## Commands & Examples

### Interactive CLI Slash Commands

| Command | Action |
| --- | --- |
| `/voice` / `/ptt` | Switch into hands-free wake-word or Push-to-Talk voice mode |
| `/speak on\|off` | Toggle Piper TTS voice replies while typing in CLI |
| `/deep <prompt>` | Run a single turn with `think=True` reasoning trace |
| `/think on\|off` | Toggle default thinking mode |
| `/screen [question]` | Capture full screen (`960px` fast preset) and analyze with `qwen3.5:4b` |
| `/screen-hd [question]` | Capture high-detail screen (`1280px`) for fine editor text |
| `/window [question]` | Capture foreground window and analyze |
| `/cam [question]` | Capture a single webcam frame (`640px`, immediately releases camera) |
| `/memory` / `/remember <fact>` / `/forget <q>` | Inspect, pin, or forget persistent SQLite FTS5 facts |
| `/history <query>` | Full-text FTS5 search over past conversation sessions |
| `/tools` | View all registered tools and confirmation requirements |
| `/vram` | Live Ollama `/api/ps` GPU VRAM residency diagnostics |
| `/browser-close` | Shut down lazy Playwright Chromium session to free RAM |
| `/devices` | List detected Windows audio input/output devices |
| `/clear` / `/exit` | Clear session history / exit cleanly |

### Example Prompts

* **Instant Fast-Path:** `"open downloads"`, `"open youtube in brave"`, `"open chrome and select Bhanu profile"`, `"open chrome in guest mode"`, `"remember that my favorite IDE is VS Code"`, `"system stats"`
* **Multi-Step Agent:** `"create desktop/bs.cpp with binary search code and open youtube"`
* **Voice & Messaging:** `"Vayu, message Ashwani on WhatsApp saying how are you"` *(asks for confirmation before sending)*
* **Spoken Interrupt:** While Vayu is talking, say `"shut up"`, `"stop"`, `"mute"`, or `"chup"` (or press `Esc`) to halt speech immediately
* **Browser & Tabs:** `"play lofi beats on youtube"`, `"pause video"`, `"close the WhatsApp tab in Brave"`
* **Vision:** `"look at my screen and explain this C++ compiler error"`, `"what am I holding in front of the camera?"`
* **Coding:** `"give me binary search code"` *(renders syntax-highlighted C++ card with 1-click Copy, speaks only a concise summary)*

---

## Testing

```powershell
.\.venv\Scripts\pytest.exe -v

```

All filesystem, SQLite memory, browser, and headless Qt HUD (`QT_QPA_PLATFORM=offscreen`) tests are isolated inside temporary directories (`tmp_path`) and mocked streams so running tests never modifies real desktop files or `data/vayu_memory.db`.

---

## Roadmap

* [x] **Phase 1:** Core streaming Ollama brain (`qwen3.5:4b`), VRAM diagnostics, Rich CLI & `SentenceBuffer`
* [x] **Phase 2:** Sub-50 ms Fast-Path Router, safe Windows 11 tools, multi-step agent loop & Hinglish support
* [x] **Phase 3:** CPU-only real-time voice loop (`faster-whisper`, streaming `piper-tts`, barge-in)
* [x] **Phase 4:** Native Chrome/Brave/Edge profile launcher, 46 ms TTS warmup, lazy Playwright & HTTP web reader
* [x] **Phase 5:** Hardened Windows OS deletion shield & Eyes of Vayu multimodal vision (screen, window, webcam)
* [x] **Phase 5.5:** Native `"Vayu"` wake word, anti-loop guard, Win32 tab closing, Guest/profile creation & WhatsApp automation
* [x] **Phase 6:** Expanded wake phrases, spoken voice interrupt (`"shut up"`/`"stop"`/`"chup"`), CPU Whisper `tiny` speedup, Vision TTFT optimization (`960px` / `/screen-hd` + pure visual Q&A), & SQLite WAL+FTS5 persistent memory
* [x] **Phase 7:** Sleek floating Windows 11 desktop HUD (`PySide6-Essentials`), zero-admin global Win32 hotkeys (`Ctrl+Alt+V` / `Ctrl+Alt+Space`), & single-instance System Tray daemon
* [x] **Phase 7.5:** Maximum Safe Ring-3 Stealth (`WDA_EXCLUDEFROMCAPTURE`, `PySide6` `Error 8` DWM fallback, click-through `WS_EX_TRANSPARENT`, `WS_EX_NOACTIVATE`, panic hide, silent stealth) & zero-console `.exe` builder (`scripts/build_exe.py`)

```

