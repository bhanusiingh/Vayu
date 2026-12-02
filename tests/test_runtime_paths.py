"""Unit tests for Phase 8.5 centralized runtime path resolution and Ollama auto-start."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from vayu import paths
from vayu.config import Settings
from vayu.core.diagnostics import ensure_ollama_running


def test_runtime_paths_source_mode_and_frozen_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert paths.is_frozen() is False
    assert paths.get_app_root() == repo_root
    assert paths.get_bundle_dir() == repo_root
    assert paths.resolve_runtime_path("models") == (repo_root / "models").resolve()
    assert paths.resolve_runtime_path(":memory:") == Path(":memory:")
    abs_target = (tmp_path / "custom.db").resolve()
    assert paths.resolve_runtime_path(abs_target) == abs_target

    # Simulate PyInstaller one-dir / one-file frozen executable started from C:\Windows\System32
    install_dir = tmp_path / "PortableApp"
    bundle_dir = install_dir / "_internal"
    fake_exe = install_dir / "DesktopHost.exe"
    install_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)

    assert paths.is_frozen() is True
    assert paths.get_app_root() == fake_exe.resolve().parent
    assert paths.get_bundle_dir() == bundle_dir.resolve()
    assert paths.resolve_runtime_path(".env") == (install_dir / ".env").resolve()

    cfg = Settings(
        _env_file=None,
        MODELS_DIR="models",
        MEMORY_DB_PATH="data/vayu_memory.db",
        BROWSER_PROFILE_DIR=".vayu_browser_profile",
        WAKE_WORD_MODEL_PATH="models/wakeword/vayu.onnx",
    )
    assert Path(cfg.MODELS_DIR) == (install_dir / "models").resolve()
    assert Path(cfg.MEMORY_DB_PATH) == (install_dir / "data" / "vayu_memory.db").resolve()
    assert Path(cfg.BROWSER_PROFILE_DIR) == (install_dir / ".vayu_browser_profile").resolve()
    assert Path(cfg.WAKE_WORD_MODEL_PATH) == (install_dir / "models" / "wakeword" / "vayu.onnx").resolve()


class _MockTagsClient:
    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def get(self, url: str, timeout: float = 1.5) -> httpx.Response:
        _ = timeout
        self.calls += 1
        if self.calls <= self.fail_times:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))


def test_ensure_ollama_running_autostart_and_failure_cases() -> None:
    # Already up -> zero Popen calls
    spawned: list[tuple[list[str], dict[str, Any]]] = []
    ok_up = ensure_ollama_running(
        "http://127.0.0.1:11434",
        wait_sec=2.0,
        client=_MockTagsClient(fail_times=0),  # type: ignore[arg-type]
        popen_fn=lambda cmd, **kw: spawned.append((cmd, kw)),
        which_fn=lambda _n: "C:\\Ollama\\ollama.exe",
        sleep_fn=lambda _s: None,
    )
    assert ok_up is True
    assert spawned == []

    # Offline initially -> spawns `ollama serve` silently and succeeds on 3rd probe
    sleeps: list[float] = []
    ok_recovered = ensure_ollama_running(
        "http://127.0.0.1:11434",
        wait_sec=2.0,
        client=_MockTagsClient(fail_times=2),  # type: ignore[arg-type]
        popen_fn=lambda cmd, **kw: spawned.append((cmd, kw)),
        which_fn=lambda _n: "C:\\Ollama\\ollama.exe",
        sleep_fn=sleeps.append,
    )
    assert ok_recovered is True
    assert len(spawned) == 1
    assert spawned[0][0] == ["C:\\Ollama\\ollama.exe", "serve"]
    assert spawned[0][1]["shell"] is False

    # Missing ollama executable -> clean False
    assert (
        ensure_ollama_running(
            "http://127.0.0.1:11434",
            wait_sec=1.0,
            client=_MockTagsClient(fail_times=99),  # type: ignore[arg-type]
            which_fn=lambda _n: None,
            sleep_fn=lambda _s: None,
        )
        is False
    )

    # Timeout without ever recovering -> clean False
    assert (
        ensure_ollama_running(
            "http://127.0.0.1:11434",
            wait_sec=1.0,
            client=_MockTagsClient(fail_times=99),  # type: ignore[arg-type]
            popen_fn=lambda *_a, **_kw: None,
            which_fn=lambda _n: "C:\\Ollama\\ollama.exe",
            sleep_fn=lambda _s: None,
        )
        is False
    )
