"""Configuration settings for Vayu powered by Pydantic Settings."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and `.env`.

    Defaults are tuned for an Acer Nitro V15 with an NVIDIA RTX 4050 (6 GB VRAM)
    running local Ollama with `qwen3.5:4b` and CPU-only voice models.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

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
    TEMPERATURE: float = Field(
        default=0.4,
        ge=0.0,
        le=2.0,
        description="Sampling temperature for generation.",
    )

    # Phase 3: CPU-only voice settings
    STT_MODEL_SIZE: str = Field(
        default="base",
        description='faster-whisper CPU model size ("tiny", "base", "small").',
    )
    STT_CPU_THREADS: int = Field(
        default=4,
        ge=1,
        description="CPU threads allocated to faster-whisper int8 inference.",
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
        description='Wake word engine: "vad_keyword" (native Vayu via STT) or "openwakeword".',
    )
    WAKE_WORD_NAME: str = Field(
        default="vayu",
        description='Primary spoken wake word for vad_keyword mode (default: "vayu").',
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
    VOICE_FOLLOWUP_SECONDS: float = Field(
        default=10.0,
        ge=0.0,
        description="Follow-up listening window after Vayu finishes speaking.",
    )
    VOICE_MIC_BARGE_IN: bool = Field(
        default=False,
        description="Allow microphone barge-in during playback (recommended with headphones).",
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

    # Phase 5: Multimodal Vision settings
    VISION_MAX_WIDTH: int = Field(
        default=1280,
        ge=320,
        description="Maximum pixel width for screen/window captures sent to qwen3.5:4b.",
    )
    VISION_JPEG_QUALITY: int = Field(
        default=85,
        ge=30,
        le=100,
        description="JPEG compression quality for vision captures.",
    )
    VISION_WEBCAM_INDEX: int = Field(
        default=0,
        ge=0,
        description="Default OpenCV webcam index.",
    )


def get_settings() -> Settings:
    """Create a fresh Settings instance from the current environment."""
    return Settings()


settings = Settings()
