"""Ollama health, model availability, and /api/ps VRAM residency diagnostics."""

from __future__ import annotations

import shutil
import subprocess
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field


class GpuResidencyStatus(BaseModel):
    """Snapshot of a model's memory placement reported by Ollama `/api/ps`."""

    model: str
    loaded: bool = False
    size_bytes: int = Field(default=0, ge=0)
    size_vram_bytes: int = Field(default=0, ge=0)
    vram_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    context_length: int | None = None
    expires_at: str | None = None
    is_fully_on_gpu: bool = False
    spilled_to_cpu: bool = False
    warning: str | None = None
    error: str | None = None

    @property
    def size_gb(self) -> float:
        return self.size_bytes / (1024**3)

    @property
    def size_vram_gb(self) -> float:
        return self.size_vram_bytes / (1024**3)

    @property
    def cpu_bytes(self) -> int:
        return max(0, self.size_bytes - self.size_vram_bytes)

    @property
    def cpu_gb(self) -> float:
        return self.cpu_bytes / (1024**3)


class OllamaHealthReport(BaseModel):
    """Overall Ollama reachability, model presence, and GPU residency summary."""

    reachable: bool
    host: str
    model_name: str
    model_present: bool = False
    available_models: list[str] = Field(default_factory=list)
    residency: GpuResidencyStatus | None = None
    error: str | None = None


def _normalize_host(host: str) -> str:
    return host.rstrip("/")


def _model_matches(entry_name: str | None, target_model: str) -> bool:
    """Match model tags flexibly (e.g., `llama3` matches `llama3:latest`)."""
    if not entry_name:
        return False
    if entry_name == target_model:
        return True
    if ":" not in target_model and entry_name == f"{target_model}:latest":
        return True
    return False


def _parse_ps_payload(payload: dict, model_name: str) -> GpuResidencyStatus:
    """Convert Ollama `/api/ps` JSON into a `GpuResidencyStatus` with spill warnings."""
    models = payload.get("models") or []
    matched: dict | None = None
    for entry in models:
        if _model_matches(entry.get("model") or entry.get("name"), model_name):
            matched = entry
            break

    if matched is None:
        return GpuResidencyStatus(
            model=model_name,
            loaded=False,
            warning=f"Model '{model_name}' is not currently loaded in Ollama /api/ps.",
        )

    size_bytes = int(matched.get("size") or 0)
    size_vram_bytes = int(matched.get("size_vram") or 0)
    context_length = matched.get("context_length")
    expires_at = matched.get("expires_at")

    if size_bytes > 0:
        raw_pct = (size_vram_bytes / size_bytes) * 100.0
        vram_percent = round(min(100.0, max(0.0, raw_pct)), 1)
    else:
        vram_percent = 0.0

    spilled_to_cpu = size_bytes > 0 and size_vram_bytes < size_bytes
    is_fully_on_gpu = size_bytes > 0 and not spilled_to_cpu

    warning: str | None = None
    if size_bytes > 0 and size_vram_bytes == 0:
        warning = (
            f"Model '{model_name}' is running 100% on CPU (0% VRAM). "
            "Verify NVIDIA CUDA availability and free GPU memory."
        )
    elif spilled_to_cpu:
        cpu_mb = (size_bytes - size_vram_bytes) / (1024**2)
        warning = (
            f"GPU spill detected for '{model_name}': {vram_percent:.1f}% in VRAM "
            f"({cpu_mb:.0f} MB spilled to system RAM/CPU). "
            "Reduce NUM_CTX or enable OLLAMA_KV_CACHE_TYPE=q8_0 to fit in 6 GB VRAM."
        )

    return GpuResidencyStatus(
        model=matched.get("model") or matched.get("name") or model_name,
        loaded=True,
        size_bytes=size_bytes,
        size_vram_bytes=size_vram_bytes,
        vram_percent=vram_percent,
        context_length=int(context_length) if context_length is not None else None,
        expires_at=str(expires_at) if expires_at is not None else None,
        is_fully_on_gpu=is_fully_on_gpu,
        spilled_to_cpu=spilled_to_cpu,
        warning=warning,
    )


def _parse_tags_payload(
    payload: dict,
    host: str,
    model_name: str,
) -> tuple[bool, list[str]]:
    """Extract available model names and whether `model_name` is installed."""
    models = payload.get("models") or []
    names = [str(m.get("name") or m.get("model")) for m in models if m.get("name") or m.get("model")]
    present = any(_model_matches(name, model_name) for name in names)
    return present, names


def check_gpu_residency(
    host: str,
    model_name: str,
    *,
    timeout: float = 3.0,
    client: httpx.Client | None = None,
) -> GpuResidencyStatus:
    """Query Ollama `/api/ps` and verify GPU VRAM residency for `model_name`."""
    url = f"{_normalize_host(host)}/api/ps"
    try:
        if client is not None:
            resp = client.get(url, timeout=timeout)
        else:
            with httpx.Client(timeout=timeout) as http_client:
                resp = http_client.get(url)
        resp.raise_for_status()
        return _parse_ps_payload(resp.json(), model_name)
    except Exception as exc:
        return GpuResidencyStatus(
            model=model_name,
            loaded=False,
            error=f"Failed to query /api/ps: {exc}",
        )


async def acheck_gpu_residency(
    host: str,
    model_name: str,
    *,
    timeout: float = 3.0,
    client: httpx.AsyncClient | None = None,
) -> GpuResidencyStatus:
    """Async version of `check_gpu_residency` querying Ollama `/api/ps`."""
    url = f"{_normalize_host(host)}/api/ps"
    try:
        if client is not None:
            resp = await client.get(url, timeout=timeout)
        else:
            async with httpx.AsyncClient(timeout=timeout) as http_client:
                resp = await http_client.get(url)
        resp.raise_for_status()
        return _parse_ps_payload(resp.json(), model_name)
    except Exception as exc:
        return GpuResidencyStatus(
            model=model_name,
            loaded=False,
            error=f"Failed to query /api/ps: {exc}",
        )


def check_ollama_health(
    host: str,
    model_name: str,
    *,
    timeout: float = 3.0,
    client: httpx.Client | None = None,
) -> OllamaHealthReport:
    """Check Ollama reachability, installed model presence, and current GPU residency."""
    base = _normalize_host(host)
    tags_url = f"{base}/api/tags"
    try:
        if client is not None:
            tags_resp = client.get(tags_url, timeout=timeout)
            tags_resp.raise_for_status()
            present, names = _parse_tags_payload(tags_resp.json(), base, model_name)
            residency = check_gpu_residency(base, model_name, timeout=timeout, client=client)
        else:
            with httpx.Client(timeout=timeout) as http_client:
                tags_resp = http_client.get(tags_url)
                tags_resp.raise_for_status()
                present, names = _parse_tags_payload(tags_resp.json(), base, model_name)
                residency = check_gpu_residency(base, model_name, timeout=timeout, client=http_client)

        return OllamaHealthReport(
            reachable=True,
            host=base,
            model_name=model_name,
            model_present=present,
            available_models=names,
            residency=residency,
            error=None if present else f"Model '{model_name}' not found in Ollama. Run: ollama pull {model_name}",
        )
    except Exception as exc:
        return OllamaHealthReport(
            reachable=False,
            host=base,
            model_name=model_name,
            model_present=False,
            error=f"Cannot reach Ollama at {base}: {exc}",
        )


async def acheck_ollama_health(
    host: str,
    model_name: str,
    *,
    timeout: float = 3.0,
    client: httpx.AsyncClient | None = None,
) -> OllamaHealthReport:
    """Async version of `check_ollama_health`."""
    base = _normalize_host(host)
    tags_url = f"{base}/api/tags"
    try:
        if client is not None:
            tags_resp = await client.get(tags_url, timeout=timeout)
            tags_resp.raise_for_status()
            present, names = _parse_tags_payload(tags_resp.json(), base, model_name)
            residency = await acheck_gpu_residency(base, model_name, timeout=timeout, client=client)
        else:
            async with httpx.AsyncClient(timeout=timeout) as http_client:
                tags_resp = await http_client.get(tags_url)
                tags_resp.raise_for_status()
                present, names = _parse_tags_payload(tags_resp.json(), base, model_name)
                residency = await acheck_gpu_residency(base, model_name, timeout=timeout, client=http_client)

        return OllamaHealthReport(
            reachable=True,
            host=base,
            model_name=model_name,
            model_present=present,
            available_models=names,
            residency=residency,
            error=None if present else f"Model '{model_name}' not found in Ollama. Run: ollama pull {model_name}",
        )
    except Exception as exc:
        return OllamaHealthReport(
            reachable=False,
            host=base,
            model_name=model_name,
            model_present=False,
            error=f"Cannot reach Ollama at {base}: {exc}",
        )


def _is_tags_reachable(base_url: str, client: httpx.Client | None = None) -> bool:
    tags_url = f"{base_url}/api/tags"
    try:
        if client is not None:
            resp = client.get(tags_url, timeout=1.5)
        else:
            with httpx.Client(timeout=1.5) as http_client:
                resp = http_client.get(tags_url)
        return resp.status_code < 500
    except Exception:
        return False


def ensure_ollama_running(
    host: str,
    wait_sec: float = 8.0,
    *,
    client: httpx.Client | None = None,
    popen_fn: Any = None,
    which_fn: Any = None,
    sleep_fn: Any = None,
) -> bool:
    """Ensure local Ollama HTTP API is reachable, launching `ollama serve` silently if needed."""
    base = _normalize_host(host)
    if _is_tags_reachable(base, client=client):
        return True

    which = which_fn or shutil.which
    ollama_exe = which("ollama")
    if not ollama_exe:
        return False

    spawner = popen_fn or subprocess.Popen
    sleeper = sleep_fn or time.sleep
    popen_kwargs: dict[str, Any] = {
        "shell": False,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        popen_kwargs["creationflags"] = create_no_window

    try:
        spawner([ollama_exe, "serve"], **popen_kwargs)
    except Exception:
        return False

    poll_interval = 0.4
    max_wait = max(0.2, float(wait_sec))
    deadline = time.monotonic() + max_wait
    virtual_elapsed = 0.0
    while True:
        if _is_tags_reachable(base, client=client):
            return True
        if time.monotonic() >= deadline or virtual_elapsed >= max_wait:
            return False
        sleeper(poll_interval)
        virtual_elapsed += poll_interval
