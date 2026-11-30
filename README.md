# Vayu — Phase 1 (Core Architecture & Low-Latency Local Brain)

**Vayu** is a high-speed, 100% local Windows 11 desktop AI assistant built for an Acer Nitro V15 (Intel i5-13420H, 16 GB RAM, NVIDIA RTX 4050 6 GB VRAM) and powered by local Ollama (`qwen3.5:4b`).

Phase 1 establishes the core low-latency brain, configuration, GPU residency diagnostics, speech-vs-display text pipeline, vision/tool-ready contracts, and interactive Rich CLI.

## Setup (Windows PowerShell)

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies and package in editable mode
pip install -r requirements.txt
pip install -e . --no-build-isolation

# 3. Copy environment configuration (optional — defaults work out of the box)
Copy-Item .env.example .env
```

### Recommended Ollama Environment Variables (RTX 4050 6 GB VRAM)

For optimal VRAM residency and 32K context headroom on a 6 GB GPU, configure Ollama with:
- `OLLAMA_FLASH_ATTENTION=1`
- `OLLAMA_KV_CACHE_TYPE=q8_0` (enables `NUM_CTX=32768` cleanly within 6 GB VRAM)

Make sure the model is pulled:
```powershell
ollama pull qwen3.5:4b
```

## Running Vayu

```powershell
.\.venv\Scripts\python.exe -m vayu
```

### Interactive Slash Commands
- `/deep <prompt>` — Run a single turn with explicit reasoning enabled (`think=True`)
- `/think on|off` — Toggle default thinking mode for the session
- `/vram` — Inspect live Ollama `/api/ps` VRAM allocation and GPU residency %
- `/clear` — Reset conversation history
- `/exit` — Exit cleanly

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

## Architecture Roadmap
- **Phase 1 (Current):** `core/` brain, diagnostics, config, speech utilities, tool registry interface, Rich CLI
- **Phase 2:** `tools/` — Desktop automation, system queries, safe command/file tools
- **Phase 3:** `voice/` — Wake word, STT, streaming TTS fed by `SentenceBuffer`
- **Phase 5:** `vision/` — Screen & webcam capture routed through `Message.images`
- **Phase 6:** `memory/` — Persistent semantic & episodic local memory
- **Phase 7:** `ui/` — Native desktop overlay UI
