"""Centralized runtime and PyInstaller/Nuitka frozen bundle path resolution for Vayu."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running from a frozen PyInstaller / Nuitka executable."""
    return bool(getattr(sys, "frozen", False))


def get_app_root() -> Path:
    """Return writable app directory (`.exe` parent when frozen, repository root in dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def get_bundle_dir() -> Path:
    """Return read-only bundled resource root (`sys._MEIPASS` if frozen, else app root)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return get_app_root()


def resolve_runtime_path(relative_or_abs: str | Path) -> Path:
    """Resolve `relative_or_abs` against `get_app_root()` unless already absolute."""
    raw = str(relative_or_abs).strip()
    if raw == ":memory:":
        return Path(":memory:")
    expanded = Path(os.path.expandvars(raw)).expanduser()
    if expanded.is_absolute():
        return expanded
    return (get_app_root() / expanded).resolve()
