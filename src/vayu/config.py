"""Configuration settings for Vayu powered by Pydantic Settings."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and `.env`.

    Defaults are tuned for an Acer Nitro V15 with an NVIDIA RTX 4050 (6 GB VRAM)
    running local Ollama with `qwen3.5:4b`.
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


def get_settings() -> Settings:
    """Create a fresh Settings instance from the current environment."""
    return Settings()


settings = Settings()
