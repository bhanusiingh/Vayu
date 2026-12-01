"""Desktop floating HUD, global hotkeys, and system tray daemon package (lazy-imported)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "VayuHUD",
    "VayuTrayIcon",
    "VayuUIController",
    "run_hud_app",
]


def __getattr__(name: str) -> Any:
    if name == "VayuHUD":
        from vayu.ui.hud import VayuHUD

        return VayuHUD
    if name == "VayuTrayIcon":
        from vayu.ui.tray import VayuTrayIcon

        return VayuTrayIcon
    if name == "VayuUIController":
        from vayu.ui.controller import VayuUIController

        return VayuUIController
    if name == "run_hud_app":
        from vayu.ui.app import run_hud_app

        return run_hud_app
    raise AttributeError(f"module 'vayu.ui' has no attribute {name!r}")
