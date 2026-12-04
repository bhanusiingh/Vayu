"""Configuration settings for Vayu powered by Pydantic Settings."""

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from vayu.paths import resolve_runtime_path


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and `.env`.

    Defaults are tuned for an Acer Nitro V15 with an NVIDIA RTX 4050 (6 GB VRAM)
    running local Ollama with `qwen3.5:4b` and CPU-only voice models.
    """

    model_config = SettingsConfigDict(
        env_file=str(resolve_runtime_path(".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @model_validator(mode="after")
    def _resolve_runtime_paths(self) -> "Settings":
        for attr in (
            "MODELS_DIR",
            "MEMORY_DB_PATH",
            "BROWSER_PROFILE_DIR",
            "WAKE_WORD_MODEL_PATH",
        ):
            raw = str(getattr(self, attr, "")).strip()
            if raw and raw != ":memory:":
                object.__setattr__(self, attr, str(resolve_runtime_path(raw)))
        return self

    OLLAMA_HOST: str = Field(
        default="http://127.0.0.1:11434",
        description="Base URL for the local Ollama server.",
    )
    MODEL_NAME: str = Field(
        default="qwen3.5:4b",
        description="Default local Ollama model tag.",
    )
    # 16384 fits cleanly alongside weights in 6 GB VRAM.
    # 32768 also fits when Ollama runs with OLLAMA_KV_CACHE_TYPE=q8_0.
    NUM_CTX: int = Field(
        default=16384,
        gt=0,
        description="Context window size passed to Ollama (32768 fits with OLLAMA_KV_CACHE_TYPE=q8_0).",
    )
    KEEP_ALIVE: str = Field(
        default="-1",
        description='Ollama keep_alive duration ("-1" keeps the model pinned in VRAM).',
    )
    DEFAULT_THINK: bool = Field(
        default=False,
        description="Disable reasoning traces by default for minimal TTFT.",
    )
    MAX_HISTORY_TURNS: int = Field(
        default=16,
        ge=0,
        description="Maximum conversation turns retained in the sliding history window.",
    )
    CONTEXT_BUDGET_RATIO: float = Field(
        default=0.75,
        gt=0.25,
        le=0.95,
        description="Maximum fraction of NUM_CTX used before oldest conversation turns are trimmed.",
    )
    TOOL_RESULT_MAX_CHARS: int = Field(
        default=1800,
        ge=200,
        description="Maximum characters retained for any single tool result in conversation history.",
    )
    TEMPERATURE: float = Field(
        default=0.4,
        ge=0.0,
        le=2.0,
        description="Sampling temperature for generation.",
    )

    # Phase 3 / Phase 6: CPU-only voice settings (optimized for i5-13420H latency)
    # "tiny" cuts CPU STT latency ~2-3x (~250-500 ms); set "base" for higher accuracy.
    STT_MODEL_SIZE: str = Field(
        default="tiny",
        description='faster-whisper CPU model size ("tiny" for speed, "base"/"small" for accuracy).',
    )
    STT_CPU_THREADS: int = Field(
        default=6,
        ge=1,
        description="CPU threads allocated to faster-whisper int8 inference (tuned for i5-13420H).",
    )
    TTS_VOICE: str = Field(
        default="en_US-ryan-medium",
        description="Piper TTS voice model identifier.",
    )
    TTS_SPEED: float = Field(
        default=1.05,
        gt=0.25,
        le=3.0,
        description="Piper TTS playback cadence (>1.0 is slightly faster).",
    )
    WAKE_WORD_ENABLED: bool = Field(
        default=True,
        description="Enable wake word listening in hands-free voice mode.",
    )
    WAKE_WORD_ENGINE: str = Field(
        default="vad_keyword",
        description='Wake word engine: "vad_keyword" (native wake phrases via STT) or "openwakeword".',
    )
    WAKE_WORD_NAME: str = Field(
        default="vayu",
        description='Primary spoken wake word for vad_keyword mode (default: "vayu").',
    )
    WAKE_PHRASES: str = Field(
        default=(
            "vayu,hey vayu,ok vayu,hi vayu,hello vayu,"
            "wake up vayu,wake up bro,wake up,hi,hello,hey,uth ja,sun vayu"
        ),
        description="Comma-separated start-of-utterance wake phrases (with one-breath command support).",
    )
    WAKE_WORD_MODEL_PATH: str = Field(
        default="models/wakeword/vayu.onnx",
        description="Optional custom wake word ONNX model path.",
    )
    WAKE_WORD_THRESHOLD: float = Field(
        default=0.5,
        gt=0.0,
        le=1.0,
        description="Confidence threshold for openWakeWord detection.",
    )
    VOICE_SILENCE_SEC: float = Field(
        default=0.65,
        gt=0.1,
        description="Trailing silence duration (seconds) before ending voice recording.",
    )
    VOICE_MIN_SPEECH_SEC: float = Field(
        default=0.25,
        ge=0.05,
        description="Minimum speech duration (seconds) required to accept an utterance.",
    )
    VOICE_FOLLOWUP_SECONDS: float = Field(
        default=10.0,
        ge=0.0,
        description="Follow-up listening window after Vayu finishes speaking.",
    )
    VOICE_MIC_BARGE_IN: bool = Field(
        default=False,
        description="Allow raw microphone energy barge-in during playback (recommended with headphones).",
    )
    VOICE_INTERRUPT_ENABLED: bool = Field(
        default=True,
        description="Enable spoken voice interrupt phrases ('shut up', 'stop', 'mute', 'chup') during TTS.",
    )
    VOICE_INTERRUPT_PHRASES: str = Field(
        default=(
            "shut up,shutup,stop,mute,chup,chup ho ja,chup kar,"
            "quiet,silence,bas,bas kar,ruko,enough,cancel,band karo"
        ),
        description="Comma-separated spoken phrases that cancel Vayu mid-sentence.",
    )
    VOICE_INTERRUPT_RMS_RATIO: float = Field(
        default=1.85,
        gt=0.5,
        description="Mic RMS multiplier above speaker-output baseline to trigger interrupt check.",
    )
    VOICE_INTERRUPT_MIN_RMS: float = Field(
        default=0.045,
        ge=0.001,
        le=1.0,
        description="Minimum normalized int16 mic RMS amplitude to evaluate a spoken interrupt.",
    )
    MODELS_DIR: str = Field(
        default="models",
        description="Root directory for locally cached voice/wakeword model files.",
    )

    # Phase 4: Playwright browser control settings
    BROWSER_PROFILE_DIR: str = Field(
        default=".vayu_browser_profile",
        description="Persistent user-data directory for Vayu's lazy Playwright browser.",
    )
    BROWSER_IDLE_TIMEOUT_SEC: float = Field(
        default=300.0,
        gt=0.0,
        description="Idle seconds before Playwright browser auto-closes to free RAM.",
    )
    BROWSER_HEADLESS: bool = Field(
        default=False,
        description="Run Playwright Chromium headless (false keeps YouTube visible).",
    )
    BROWSER_NAV_TIMEOUT_MS: int = Field(
        default=15000,
        gt=0,
        description="Default navigation timeout in milliseconds for Playwright.",
    )

    # Phase 5 / Phase 9.2: Multimodal Vision presets
    VISION_MAX_WIDTH: int = Field(
        default=1280,
        ge=320,
        description="Default pixel width ceiling for screen/window captures sent to qwen3.5:4b.",
    )
    VISION_MAX_HEIGHT: int = Field(
        default=720,
        ge=180,
        description="Default pixel height ceiling for standard 1280x720 screen/window captures.",
    )
    VISION_HD_MAX_WIDTH: int = Field(
        default=1280,
        ge=320,
        description="High-detail pixel width for `/screen-hd` captures.",
    )
    VISION_WEBCAM_MAX_WIDTH: int = Field(
        default=640,
        ge=160,
        description="Default pixel width for fast single-frame webcam captures.",
    )
    VISION_JPEG_QUALITY: int = Field(
        default=82,
        ge=30,
        le=100,
        description="JPEG compression quality for vision captures.",
    )
    VISION_WEBCAM_INDEX: int = Field(
        default=0,
        ge=0,
        description="Default OpenCV webcam index.",
    )

    def effective_vision_max_height(self) -> int | None:
        """Return height ceiling when enabled and compatible with any width override."""
        if self.VISION_MAX_HEIGHT <= 0:
            return None
        if "VISION_MAX_HEIGHT" in self.model_fields_set or self.VISION_MAX_WIDTH <= 1280:
            return int(self.VISION_MAX_HEIGHT)
        return None

    # Phase 6: Zero-VRAM Persistent SQLite FTS5 Memory settings
    MEMORY_ENABLED: bool = Field(
        default=True,
        description="Enable SQLite WAL + FTS5 persistent long-term memory.",
    )
    MEMORY_DB_PATH: str = Field(
        default="data/vayu_memory.db",
        description="Path to local SQLite FTS5 memory database.",
    )
    MEMORY_MAX_PINNED_FACTS: int = Field(
        default=8,
        ge=0,
        description="Maximum pinned facts injected per prompt.",
    )
    MEMORY_MAX_INJECT_CHARS: int = Field(
        default=1200,
        ge=0,
        description="Hard character ceiling on injected memory context block.",
    )

    # Phase 7 / Phase 7.5: Floating Desktop HUD, Stealth & System Tray Daemon
    HUD_HOTKEY: str = Field(
        default="ctrl+alt+v",
        description="Global Windows hotkey to show/focus or hide the floating Vayu HUD.",
    )
    HUD_PTT_HOTKEY: str = Field(
        default="ctrl+alt+space",
        description="Global Windows hotkey to summon the HUD and start Push-to-Talk.",
    )
    HUD_VISION_HOTKEY: str = Field(
        default="ctrl+alt+s",
        description="Global Windows hotkey for passive screen capture + analysis without stealing focus.",
    )
    HUD_CLICK_THROUGH_HOTKEY: str = Field(
        default="ctrl+alt+t",
        description="Global Windows hotkey to toggle HUD click-through pass-through mode.",
    )
    HUD_PANIC_HOTKEY: str = Field(
        default="ctrl+alt+shift+h",
        description="Global Windows hotkey to instantly hide the HUD and abort active voice/TTS.",
    )
    HUD_OPACITY_UP_HOTKEY: str = Field(
        default="ctrl+alt+up",
        description="Global Windows hotkey to increase HUD opacity.",
    )
    HUD_OPACITY_DOWN_HOTKEY: str = Field(
        default="ctrl+alt+down",
        description="Global Windows hotkey to decrease HUD opacity.",
    )
    HUD_QUIT_HOTKEY: str = Field(
        default="ctrl+alt+q",
        description="Global Windows hotkey to cleanly exit the background daemon.",
    )
    HUD_START_MINIMIZED: bool = Field(
        default=False,
        description="Start silently minimized into the Windows System Tray.",
    )
    HUD_SPEAK_REPLIES: bool = Field(
        default=False,
        description="Speak typed HUD responses aloud via Piper TTS (voice turns always speak).",
    )
    HUD_OPACITY: float = Field(
        default=0.96,
        ge=0.25,
        le=1.0,
        description="Floating HUD window opacity (0.25–1.0).",
    )
    HUD_STEALTH_CAPTURE: bool = Field(
        default=True,
        description="Apply Win32 WDA_EXCLUDEFROMCAPTURE to hide HUD from screen captures/recordings.",
    )
    HUD_STEALTH_WINDOW_TITLE: str = Field(
        default="",
        description="Native Win32 window title for the HUD (blank avoids exposing app name).",
    )
    HUD_HIDE_TRAY: bool = Field(
        default=False,
        description="Hide the Windows System Tray icon completely (100% hotkey-driven).",
    )
    HUD_NO_ACTIVATE_ON_SHOW: bool = Field(
        default=False,
        description="Keep WS_EX_NOACTIVATE when showing/passive-updating so underlying focus is preserved.",
    )
    HUD_SILENT_STEALTH: bool = Field(
        default=False,
        description="Suppress all wake/done/error chimes and automatic TTS replies.",
    )
    HUD_FOLLOW_CURSOR_SCREEN: bool = Field(
        default=True,
        description="Position the floating HUD near top-center of whichever monitor holds the cursor.",
    )
    # Phase 8.5: Click-to-Write target selection
    CLICK_TO_WRITE_ENABLED: bool = Field(
        default=True,
        description="Enable zero-admin Win32 click-target picker for write_where_i_click.",
    )
    CLICK_TO_WRITE_TIMEOUT_SEC: float = Field(
        default=15.0,
        gt=0.5,
        le=120.0,
        description="Seconds to wait for user click before cancelling write_where_i_click.",
    )

    # Phase 8.7 / 8.8: Floating HUD Spawn Position, Free Drag & Luminous Animations
    HUD_OPEN_POSITION: str = Field(
        default="top_center",
        description='Default HUD spawn alignment on active monitor: "top_center", "center", or "remember".',
    )
    HUD_TOP_MARGIN_PX: int = Field(
        default=10,
        ge=0,
        description='Top-edge pixel margin when HUD_OPEN_POSITION is "top_center".',
    )
    HUD_DRAGGABLE: bool = Field(
        default=True,
        description="Allow smooth mouse dragging of the floating HUD after it opens.",
    )
    HUD_RESET_POSITION_ON_SHOW: bool = Field(
        default=True,
        description="Re-center the HUD on each fresh summon when HUD_OPEN_POSITION is center/top_center.",
    )
    HUD_ANIMATION_ENABLED: bool = Field(
        default=True,
        description="Enable entrance fade/glide reveal and luminous rim trace (False for reduced motion).",
    )
    HUD_ANIMATION_WAVE_ENABLED: bool = Field(
        default=True,
        description="Enable the stealth-protected outer expanding wave pulse on HUD summon.",
    )

    # Phase 9: Dual-Mode Stealth Cursor Engine
    CURSOR_MODE: str = Field(
        default="virtual",
        description='Default cursor automation mode: "virtual" (Vayu overlay + instant restore) or "real" (hardware pointer).',
    )
    CURSOR_GLIDE_MS: int = Field(
        default=260,
        ge=0,
        le=2000,
        description="Milliseconds for smooth cursor movement glides.",
    )
    CURSOR_HUMAN_OVERRIDE_PX: int = Field(
        default=40,
        ge=5,
        le=500,
        description="Mouse delta threshold in pixels that yields real cursor control back to the user.",
    )

    # Phase 9.5: Zero-Focus-Loss Ghost HUD + Modifier-Free Single-Key Hotkeys + Topmost Guard
    HUD_NO_ACTIVATE_MODE: bool = Field(
        default=True,
        description="Ghost Mode: HUD never steals OS foreground focus when shown, clicked, or dragged.",
    )
    HUD_TOPMOST_KEEPALIVE_MS: int = Field(
        default=180,
        ge=0,
        le=5000,
        description="Periodic SWP_NOACTIVATE HWND_TOPMOST re-assert interval in ms while HUD is visible (0 disables).",
    )
    HOTKEY_PROFILE: str = Field(
        default="single_key",
        description='Active global hotkey profile: "single_key" (zero modifiers) or "legacy" (Ctrl+Alt+*).',
    )
    HOTKEY_TOGGLE_HUD: str = Field(
        default="F8",
        description="Single-key global hotkey to show/hide Vayu Ghost HUD without stealing focus.",
    )
    HOTKEY_QUICK_VISION: str = Field(
        default="F9",
        description="Single-key global hotkey to capture screen and answer read-only without stealing focus.",
    )
    HOTKEY_QUICK_CLICK: str = Field(
        default="F10",
        description="Single-key global hotkey to capture screen and click target via click_target_id without stealing focus.",
    )
    HOTKEY_PTT: str = Field(
        default="F7",
        description="Single-key global hotkey for Push-to-Talk.",
    )
    HOTKEY_PASS_THROUGH: str = Field(
        default="F6",
        description="Single-key global hotkey to toggle Ghost HUD click-through pass-through.",
    )
    HOTKEY_PANIC_HIDE: str = Field(
        default="Pause",
        description="Single-key global hotkey to instantly hide HUD, overlays, and abort voice/TTS.",
    )
    HOTKEY_QUIT: str = Field(
        default="ScrollLock",
        description="Single-key global hotkey to cleanly exit the background daemon.",
    )


def get_settings() -> Settings:
    """Create a fresh Settings instance from the current environment."""
    return Settings()


settings = Settings()
