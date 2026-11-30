"""Unit tests for `vayu.config` and RTX 4050 defaults."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from vayu.config import Settings, get_settings
from vayu.core.brain import resolve_keep_alive


def test_default_settings_match_rtx_4050_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for var in (
        "OLLAMA_HOST",
        "MODEL_NAME",
        "NUM_CTX",
        "KEEP_ALIVE",
        "DEFAULT_THINK",
        "MAX_HISTORY_TURNS",
        "TEMPERATURE",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.OLLAMA_HOST == "http://127.0.0.1:11434"
    assert cfg.MODEL_NAME == "qwen3.5:4b"
    assert cfg.NUM_CTX == 16384
    assert cfg.KEEP_ALIVE == "-1"
    assert cfg.DEFAULT_THINK is False
    assert cfg.MAX_HISTORY_TURNS == 16
    assert cfg.TEMPERATURE == 0.4


def test_settings_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11435")
    monkeypatch.setenv("MODEL_NAME", "qwen3.5:4b")
    monkeypatch.setenv("NUM_CTX", "32768")
    monkeypatch.setenv("KEEP_ALIVE", "10m")
    monkeypatch.setenv("DEFAULT_THINK", "true")
    monkeypatch.setenv("MAX_HISTORY_TURNS", "8")
    monkeypatch.setenv("TEMPERATURE", "0.2")

    cfg = get_settings()
    assert cfg.OLLAMA_HOST == "http://127.0.0.1:11435"
    assert cfg.NUM_CTX == 32768
    assert cfg.KEEP_ALIVE == "10m"
    assert cfg.DEFAULT_THINK is True
    assert cfg.MAX_HISTORY_TURNS == 8
    assert cfg.TEMPERATURE == 0.2


def test_settings_loads_dotenv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NUM_CTX", raising=False)
    monkeypatch.delenv("DEFAULT_THINK", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("NUM_CTX=32768\nDEFAULT_THINK=true\n", encoding="utf-8")

    cfg = Settings(_env_file=env_file)
    assert cfg.NUM_CTX == 32768
    assert cfg.DEFAULT_THINK is True


def test_settings_validation_rejects_invalid_bounds() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, NUM_CTX=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, MAX_HISTORY_TURNS=-1)


def test_resolve_keep_alive_normalizes_integer_strings() -> None:
    assert resolve_keep_alive("-1") == -1
    assert resolve_keep_alive("0") == 0
    assert resolve_keep_alive("5m") == "5m"
    assert resolve_keep_alive(-1) == -1
