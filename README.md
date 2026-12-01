
# Vayu — Local Multimodal Desktop AI Assistant

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2011-0078D6?logo=windows11&logoColor=white)
![LLM](https://img.shields.io/badge/Ollama-qwen3.5%3A4b-000000?logo=ollama&logoColor=white)
![Execution](https://img.shields.io/badge/Privacy-100%25%20Local-16A34A)

**Vayu** is a fast, 100% local Windows 11 desktop AI assistant built with Python, [Ollama (`qwen3.5:4b`)](https://ollama.com/library/qwen3.5), CPU-bound real-time voice I/O, native multimodal vision, and safe OS/browser automation. Engineered to run completely offline on a **6 GB Laptop GPU (NVIDIA RTX 4050)** without VRAM spillover or cloud API costs.

---

## Performance Benchmarks (RTX 4050 6 GB + i5-13420H)

| Metric | Measured Result | Engineering Detail |
| :--- | :--- | :--- |
| **GPU VRAM Residency** | **100.0% GPU** (`3.13 / 3.13 GB`) | `qwen3.5:4b` pinned with `keep_alive=-1`, Flash Attention & `q8_0` KV cache |
| **Fast-Path Actions** | **0.2 – 32 ms** | Deterministic router bypasses LLM for single-intent OS/browser commands |
| **Warm LLM TTFT** | **110 – 170 ms** | Dynamic `think=False` default (`think=True` on demand via `/deep`) |
| **Generation Speed** | **55 – 62 tok/s** | Zero CPU spillover verified live via `/api/ps` |
| **Warm TTS First Chunk** | **46 ms** | Preloaded CPU Piper ONNX worker with sentence-level streaming & barge-in |
| **HTTP Web Reader** | **~390 ms** | `httpx` + `BeautifulSoup` first; lazy Playwright launches only when needed |

---

## Architecture: Smart GPU / CPU Split

To keep responses snappy inside a 6 GB VRAM ceiling, Vayu strictly isolates GPU and CPU workloads:

```text
Mic Input ("Vayu, ...") ──► [CPU] VAD + Wake Word + Faster-Whisper (int8)
                                              │
                                              ▼
                                    ┌───────────────────┐
                                    │ Fast-Path Router  │──(<50 ms)──► Instant OS / Browser Action
                                    └─────────┬─────────┘
                                              │ (multi-step / Q&A / vision)
                                              ▼
Screen / Window / Webcam ──► [GPU RTX 4050] Ollama qwen3.5:4b (100% VRAM)
                                      │                 ▲
                            (tool calls + loop guard)   │ (tool results)
                                      ▼                 │
                            Windows / Browser / WhatsApp / Safety Shield
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │  Rich Terminal UI (full Markdown & C++ code)  │
                      │  + SentenceBuffer ──► [CPU] Piper TTS Stream  │
                      └───────────────────────────────────────────────┘

```

---

## Key Features

### Brain & Multilingual Intelligence

* **Dynamic Thinking Mode:** Runs with `think=False` by default for instant conversational speed; use `/deep <prompt>` or `/think on` for step-by-step reasoning and debugging.
* **Strict English & Romanized Hinglish Matching:** Responds in crisp English for English inputs and clean Latin-script Hinglish (zero Devanagari) for Hinglish inputs.
* **Developer-First Defaults:** Defaults DSA and algorithm requests to clean, modern **C++** with a 1-sentence time/space complexity summary while keeping spoken replies concise.
* **Anti-Loop Agent Guard:** Deduplicates repeated tool calls per turn to prevent redundant launches or infinite retry loops.

### Real-Time Local Voice Pipeline (100% CPU)

* **Native "Vayu" Wake Word:** Supports one-breath commands (*"Vayu, open YouTube"*) via lightweight VAD + keyword detection, plus optional custom `openWakeWord` `.onnx` models.
* **Push-to-Talk & Follow-Up Window:** Switch seamlessly between `--voice` (hands-free) and `--ptt`, with a configurable 10-second active conversation window.
* **Sentence-Streaming Piper TTS + Barge-In:** Uses [Piper (`OHF-Voice/piper1-gpl`)](https://github.com/OHF-Voice/piper1-gpl) loaded once into memory; speaks complete sentences while tokens are still streaming, strips fenced code blocks so syntax is never read aloud, and interrupts in `<100 ms` via `Esc`/`Space`.

### Safe Windows 11 & Browser Automation

* **Native Browser Profile Engine:** Dynamically reads Chrome, Brave, and Edge `Local State` JSON to launch specific profiles (`--profile-directory`), native Guest mode (`--guest`), or create new named profiles (`create_browser_profile`).
* **Smart Browser & Tab Control:** Instant default-browser launches, Win32 active tab closing (`close_browser_tab`), lazy thread-safe Playwright YouTube playback/media controls (`play_youtube_video`, `browser_control`), and low-RAM `httpx`/`BeautifulSoup` web search & summarization.
* **WhatsApp Web Automation:** Persistent Playwright profile for searching contacts and drafting/sending WhatsApp messages—strictly gated behind explicit confirmation.
* **Hardened System File Deletion Shield:** Multi-layer protection (`safety.py`) hard-blocks deleting drive roots, Windows OS folders, `AppData`, top-level user directories (`Desktop`/`Downloads` themselves), Win32 `FILE_ATTRIBUTE_SYSTEM` files, critical system extensions (`.sys`, `.dll`, `.efi`, etc.), `.git`, `.venv`, and Vayu's own codebase. Normal user files remain deletable safely to the Windows Recycle Bin (`send2trash`) with unambiguous confirmation.

### Eyes of Vayu (Multimodal Vision)

* **Zero Extra VRAM:** Feeds screen captures (`mss`), active-window crops (Win32 `ctypes` + DWM), and single-frame webcam snapshots (auto-released immediately) directly into `qwen3.5:4b`'s native vision projector.
* **History Hygiene:** Automatically strips heavy base64 image payloads from conversation history after each turn while keeping a compact text summary.

---

## Project Structure

```text
Vayu/
├── pyproject.toml
├── requirements.txt
├── .env.example
├── src/vayu/
│   ├── __main__.py              # Rich CLI + --voice / --ptt entry points
│   ├── config.py                # Pydantic Settings tuned for RTX 4050
│   ├── core/
│   │   ├── agent.py             # Multi-step tool loop, Fast-Path & anti-loop guard
│   │   ├── brain.py             # Sync/async streaming Ollama client (vision + tools)
│   │   ├── diagnostics.py       # Ollama health & /api/ps VRAM residency checks
│   │   ├── fast_path.py         # Sub-50 ms deterministic command router
│   │   ├── prompts.py           # Vayu persona, Hinglish rules & C++ DSA default
│   │   ├── text_utils.py        # split_for_speech() & streaming SentenceBuffer
│   │   └── types.py             # Message, StreamEvent, AgentEvent, TurnMetrics
│   ├── tools/
│   │   ├── builtin.py           # Tool registry builder
│   │   ├── registry.py          # Ollama JSON Schema tool registry
│   │   ├── filesystem.py        # Safe file/folder CRUD & Recycle Bin deletion
│   │   ├── safety.py            # Multi-layer Windows OS deletion shield
│   │   ├── browser.py           # Website launch, web search & browser tools
│   │   ├── browser_profiles.py  # Chrome/Brave/Edge Local State discovery & creation
│   │   ├── browser_controller.py# Lazy thread-safe Playwright worker & idle shutdown
│   │   ├── web_reader.py        # Fast httpx + BeautifulSoup extractor & DDG search
│   │   ├── desktop_control.py   # Win32 window focus & real browser tab closing
│   │   ├── whatsapp.py          # Confirmation-gated WhatsApp Web automation
│   │   └── system.py            # Allowlisted apps, psutil stats, time, clipboard
│   ├── voice/
│   │   ├── audio.py             # 16 kHz sounddevice capture, VAD & chimes
│   │   ├── stt.py               # CPU int8 Faster-Whisper + vocabulary tuning
│   │   ├── tts.py               # Preloaded streaming Piper TTS + <100 ms barge-in
│   │   ├── wakeword.py          # "Vayu" VAD-keyword & openWakeWord ONNX detector
│   │   └── session.py           # Hands-free & PTT voice loop + spoken confirmations
│   ├── vision/
│   │   ├── capture.py           # mss screen, Win32 window & lazy OpenCV webcam
│   │   └── router.py            # Natural English/Hinglish visual intent detector
│   ├── memory/                  # (Phase 6) SQLite FTS5 persistent memory & RollingContextGuard
│   │   ├── store.py             # Thread-safe WAL + FTS5 facts & chat archive
│   │   └── context.py           # <5 ms recall injector & rolling turn summary
│   └── ui/                      # (Phase 7) Floating desktop HUD, hotkeys & tray daemon
│       ├── theme.py             # Obsidian dark palette & QSS tokens
│       ├── icons.py             # QPainter vector icons & animated VayuStateOrb
│       ├── markdown_blocks.py   # Streaming code/prose splitter & syntax-highlighted cards
│       ├── hotkeys.py           # Zero-admin Win32 RegisterHotKey filter
│       ├── controller.py        # Non-blocking worker thread bridge (AI/Voice/Vision)
│       ├── hud.py               # Frameless top-center HUD & modal-free confirmations
│       ├── tray.py              # Windows System Tray daemon & menu
│       └── app.py               # Software-GL zero-VRAM QApplication & single-instance IPC
├── scripts/
│   ├── launch_vayu.bat          # Console-free HUD launcher (`pythonw -m vayu --hud`)
│   └── launch_vayu.vbs          # Silent tray daemon autostart (`pythonw -m vayu --hud --tray`)
└── tests/                       # Comprehensive unit, UI, & safety test suite

```

---

## Quick Start (Windows 11)

### 1. Install Ollama & Configure RTX 4050 VRAM Settings

```powershell
winget install -e --id Ollama.Ollama

# Enable Flash Attention + quantized KV cache so 16K–32K context stays 100% on a 6 GB GPU
[System.Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
[System.Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")

```

Restart Ollama from the system tray so it loads the environment variables, then pull the multimodal model:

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

