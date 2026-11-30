"""Safe Windows 11 system tools (allowlisted apps, telemetry, time, clipboard)."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import psutil
import pyperclip

APP_ALIASES: dict[str, str] = {
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "vs code": "vscode",
    "vscode": "vscode",
    "code": "vscode",
    "terminal": "terminal",
    "windows terminal": "terminal",
    "wt": "terminal",
    "powershell": "powershell",
    "explorer": "explorer",
    "file explorer": "explorer",
    "task manager": "taskmgr",
    "taskmgr": "taskmgr",
    "settings": "settings",
    "paint": "paint",
    "mspaint": "paint",
    "brave": "brave",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "msedge": "edge",
}

_APP_CANDIDATES: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "vscode": [
        "Code.exe",
        "code",
        r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
    ],
    "terminal": ["wt.exe", "powershell.exe"],
    "powershell": ["powershell.exe"],
    "explorer": ["explorer.exe"],
    "taskmgr": ["taskmgr.exe"],
    "paint": ["mspaint.exe"],
    "brave": [
        "brave.exe",
        "brave",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "chrome": [
        "chrome.exe",
        "chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        "msedge.exe",
        "msedge",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
}


def _resolve_app_executable(canonical_app: str) -> str | None:
    """Resolve an allowlisted app key to a verified executable path without shell=True."""
    for candidate in _APP_CANDIDATES.get(canonical_app, []):
        expanded = os.path.expandvars(candidate)
        if os.path.sep in expanded or "/" in expanded:
            if Path(expanded).is_file():
                return expanded
        else:
            found = shutil.which(expanded)
            if found:
                return found
    return None


def open_app(app_name: str) -> str:
    """Launch an allowlisted Windows 11 application safely (no shell=True)."""
    key = " ".join(app_name.strip().lower().split())
    canonical = APP_ALIASES.get(key)
    if canonical is None:
        allowed = ", ".join(sorted(set(APP_ALIASES.values())))
        return f"Blocked: App '{app_name}' is not in the safe allowlist ({allowed})."

    if canonical == "settings":
        os.startfile("ms-settings:")
        return "Opened Windows Settings."

    executable = _resolve_app_executable(canonical)
    if executable is None:
        return f"Error: Could not locate executable for allowlisted app '{app_name}'."

    subprocess.Popen(
        [executable],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return f"Opened app: {canonical}"


def get_system_info(cpu_interval: float = 0.02) -> str:
    """Return CPU %, RAM used/total GB, battery status, and C: drive free space."""
    cpu_pct = psutil.cpu_percent(interval=cpu_interval)
    vm = psutil.virtual_memory()
    used_gb = vm.used / (1024**3)
    total_gb = vm.total / (1024**3)

    battery = psutil.sensors_battery()
    if battery is None:
        battery_str = "AC power (no battery sensor)"
    else:
        plug_str = "plugged in" if battery.power_plugged else "on battery"
        battery_str = f"{battery.percent:.0f}% ({plug_str})"

    try:
        disk = psutil.disk_usage("C:\\")
        disk_free_gb = disk.free / (1024**3)
        disk_str = f"{disk_free_gb:.1f} GB free on C:"
    except OSError:
        disk_str = "C: drive unavailable"

    return (
        f"CPU: {cpu_pct:.0f}% | "
        f"RAM: {used_gb:.1f}/{total_gb:.1f} GB ({vm.percent:.0f}%) | "
        f"Battery: {battery_str} | "
        f"Storage: {disk_str}"
    )


def get_current_time() -> str:
    """Return the current local date, weekday, and time."""
    now = datetime.now()
    return now.strftime("%A, %d %B %Y, %I:%M %p")


def read_clipboard() -> str:
    """Read current text from the Windows clipboard."""
    try:
        text = pyperclip.paste()
    except Exception as exc:
        return f"Error: Could not read clipboard: {exc}"
    if not text:
        return "Clipboard is empty."
    return text


def write_clipboard(text: str) -> str:
    """Copy text to the Windows clipboard."""
    try:
        pyperclip.copy(text)
    except Exception as exc:
        return f"Error: Could not write to clipboard: {exc}"
    return f"Copied {len(text)} characters to clipboard."
