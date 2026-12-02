"""Safe Windows 11 system tools (allowlisted apps, telemetry, time, clipboard)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import pyperclip

from vayu.tools.app_indexer import WindowsAppIndex, get_default_app_index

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


_UNSAFE_APP_CHARS_RE = re.compile(r"[;&|><`$\n\r\t/\\]")


def open_app(
    app_name: str,
    *,
    app_index: WindowsAppIndex | None = None,
) -> str:
    """Launch any indexed Windows 11 desktop, Start Menu, or Store app safely (no shell=True)."""
    raw = (app_name or "").strip()
    if not raw or _UNSAFE_APP_CHARS_RE.search(raw):
        return f"Blocked: App '{app_name}' contains unsafe or invalid characters."

    key = " ".join(raw.lower().split())
    canonical = APP_ALIASES.get(key)
    if canonical is not None:
        if canonical == "settings":
            os.startfile("ms-settings:")
            return "Opened Windows Settings."

        executable = _resolve_app_executable(canonical)
        if executable is not None:
            subprocess.Popen(
                [executable],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return f"Opened app: {canonical}"

    index = app_index or get_default_app_index()
    resolved_app, suggestions = index.resolve(raw)
    if resolved_app is None:
        if suggestions:
            return (
                f"Blocked: App '{app_name}' was not found. "
                f"Closest installed apps: {', '.join(suggestions)}."
            )
        return f"Blocked: App '{app_name}' was not found among installed Windows apps."

    try:
        if resolved_app.launch_kind == "lnk":
            os.startfile(resolved_app.target)
        elif resolved_app.launch_kind == "aumid":
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{resolved_app.target}"],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                [resolved_app.target],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception as exc:
        return f"Error: Could not launch '{resolved_app.name}': {exc}"
    return f"Opened app: {resolved_app.name}"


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


_HOTSPOT_ACTION_ALIASES: dict[str, str] = {
    "on": "on",
    "enable": "on",
    "start": "on",
    "open": "on",
    "chalu": "on",
    "kholo": "on",
    "off": "off",
    "disable": "off",
    "stop": "off",
    "close": "off",
    "band": "off",
    "status": "status",
    "check": "status",
    "info": "status",
    "password": "status",
    "ssid": "status",
    "credentials": "status",
}


def _build_hotspot_winrt_script(action: str) -> str:
    """Build hidden Windows PowerShell 5.1 WinRT script using NetworkOperatorTetheringManager."""
    if action not in {"on", "off", "status"}:
        raise ValueError(f"Unsupported hotspot action: {action!r}")

    return f"""
$ErrorActionPreference = 'Stop'
$act = '{action}'
try {{
    [void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType=WindowsRuntime]
    [void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType=WindowsRuntime]
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
        $_.Name -eq 'AsTask' -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }})[0]
    function Await-WinRT($WinRtTask, $ResultType) {{
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        if (-not $netTask.Wait(10000)) {{
            throw 'WinRT tethering operation timed out after 10 seconds.'
        }}
        return $netTask.Result
    }}
    $profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if ($null -eq $profile) {{
        @{{ ok = $false; status = 'NoInternetProfile'; state = 'Off'; ssid = ''; passphrase = ''; error = 'No active internet connection profile found (connect to Wi-Fi or Ethernet first to share Mobile Hotspot).' }} | ConvertTo-Json -Compress
        exit 0
    }}
    $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
    if ($null -eq $mgr) {{
        @{{ ok = $false; status = 'Unsupported'; state = 'Off'; ssid = ''; passphrase = ''; error = 'Mobile Hotspot tethering manager is unavailable on this network adapter.' }} | ConvertTo-Json -Compress
        exit 0
    }}
    $opStatus = 'StatusQuery'
    $opErr = ''
    if ($act -eq 'on') {{
        if ($mgr.TetheringOperationalState.ToString() -ne 'On') {{
            $op = Await-WinRT ($mgr.StartTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
            $opStatus = $op.Status.ToString()
            if ($op.AdditionalErrorMessage) {{ $opErr = [string]$op.AdditionalErrorMessage }}
        }} else {{
            $opStatus = 'Success'
        }}
    }} elseif ($act -eq 'off') {{
        if ($mgr.TetheringOperationalState.ToString() -ne 'Off') {{
            $op = Await-WinRT ($mgr.StopTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
            $opStatus = $op.Status.ToString()
            if ($op.AdditionalErrorMessage) {{ $opErr = [string]$op.AdditionalErrorMessage }}
        }} else {{
            $opStatus = 'Success'
        }}
    }}
    $state = $mgr.TetheringOperationalState.ToString()
    $ap = $mgr.GetCurrentAccessPointConfiguration()
    $ssid = if ($ap -and $ap.Ssid) {{ [string]$ap.Ssid }} else {{ '' }}
    $passphrase = if ($ap -and $ap.Passphrase) {{ [string]$ap.Passphrase }} else {{ '' }}
    @{{ ok = $true; status = $opStatus; state = $state; ssid = $ssid; passphrase = $passphrase; error = $opErr }} | ConvertTo-Json -Compress
}} catch {{
    @{{ ok = $false; status = 'Exception'; state = 'Unknown'; ssid = ''; passphrase = ''; error = $_.Exception.Message }} | ConvertTo-Json -Compress
}}
""".strip()


def _parse_winrt_json(stdout: str) -> dict[str, Any] | None:
    """Extract the final JSON object emitted by the hidden WinRT PowerShell subprocess."""
    for raw_line in reversed((stdout or "").splitlines()):
        line = raw_line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


def toggle_mobile_hotspot(action: str = "on") -> str:
    """Control or inspect Windows 11 Mobile Hotspot cleanly via WinRT NetworkOperatorTetheringManager."""
    key = " ".join((action or "on").strip().lower().split())
    canonical = _HOTSPOT_ACTION_ALIASES.get(key)
    if canonical is None:
        return "Error: Unsupported Mobile Hotspot action. Use 'on', 'off', or 'status'."

    ps_script = _build_hotspot_winrt_script(canonical)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        ps_script,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            shell=False,
            creationflags=creationflags,
        )
    except FileNotFoundError:
        if sys.platform != "win32":
            return "Error: Windows Mobile Hotspot requires Windows 11 PowerShell WinRT."
        return "Error: powershell.exe could not be found on this system."
    except subprocess.TimeoutExpired:
        return "Error: Mobile Hotspot WinRT command timed out after 15 seconds."
    except Exception as exc:
        return f"Error: Failed to invoke Windows Mobile Hotspot WinRT API: {exc}"

    payload = _parse_winrt_json(proc.stdout)
    if payload is None:
        stderr_hint = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit code {proc.returncode}"
        return f"Error: Mobile Hotspot returned unreadable output ({stderr_hint[:180]})."

    ok = bool(payload.get("ok", False))
    state = str(payload.get("state") or "Unknown")
    status = str(payload.get("status") or "Unknown")
    ssid = str(payload.get("ssid") or "")
    passphrase = str(payload.get("passphrase") or "")
    extra_err = str(payload.get("error") or "").strip()

    if not ok or status in {"NoInternetProfile", "Unsupported", "Exception"}:
        detail = extra_err or f"status={status}, state={state}"
        return f"Error: Mobile Hotspot {canonical} failed — {detail}"

    if canonical == "on":
        if state == "On" or status == "Success":
            ssid_text = ssid or "(not configured)"
            pass_text = passphrase or "(not configured)"
            return f"Mobile Hotspot is ON (state={state}, status={status}). SSID: {ssid_text} | Password: {pass_text}"
        detail = f" ({extra_err})" if extra_err else ""
        return f"Error: Mobile Hotspot failed to turn on (status={status}, state={state}).{detail}"

    if canonical == "off":
        if state == "Off" or status == "Success":
            ssid_text = ssid or "(not configured)"
            return f"Mobile Hotspot is OFF (state={state}, status={status}). SSID: {ssid_text}"
        detail = f" ({extra_err})" if extra_err else ""
        return f"Error: Mobile Hotspot did not turn off (status={status}, state={state}).{detail}"

    ssid_text = ssid or "(not configured)"
    pass_text = passphrase or "(not configured)"
    return f"Mobile Hotspot Status: {state} | SSID: {ssid_text} | Password: {pass_text}"
