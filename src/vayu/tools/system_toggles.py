"""Unified 12-in-1 native Windows 11 quick system toggles (WinRT, WMI, COM Core Audio, Win32, Registry)."""

from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wintypes
import json
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from typing import Any

from vayu.tools.desktop_control import (
    capture_current_external_window,
    get_last_external_window,
)
from vayu.tools.system import toggle_mobile_hotspot

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

_TARGET_ALIASES: dict[str, str] = {
    "hotspot": "hotspot",
    "mobile hotspot": "hotspot",
    "mobile_hotspot": "hotspot",
    "tethering": "hotspot",
    "wifi": "wifi",
    "wi-fi": "wifi",
    "wi fi": "wifi",
    "wireless": "wifi",
    "wlan": "wifi",
    "bluetooth": "bluetooth",
    "bt": "bluetooth",
    "night_light": "night_light",
    "night light": "night_light",
    "nightlight": "night_light",
    "blue light": "night_light",
    "bluelight": "night_light",
    "brightness": "brightness",
    "screen brightness": "brightness",
    "display brightness": "brightness",
    "volume": "volume",
    "audio": "volume",
    "sound": "volume",
    "speaker": "volume",
    "speakers": "volume",
    "master volume": "volume",
    "mic_mute": "mic_mute",
    "mic": "mic_mute",
    "microphone": "mic_mute",
    "mic mute": "mic_mute",
    "microphone mute": "mic_mute",
    "dark_mode": "dark_mode",
    "dark mode": "dark_mode",
    "light mode": "dark_mode",
    "theme": "dark_mode",
    "keep_awake": "keep_awake",
    "keep awake": "keep_awake",
    "awake": "keep_awake",
    "stay awake": "keep_awake",
    "caffeine": "keep_awake",
    "prevent sleep": "keep_awake",
    "desktop_icons": "desktop_icons",
    "desktop icons": "desktop_icons",
    "icons": "desktop_icons",
    "pin_window": "pin_window",
    "pin window": "pin_window",
    "pin": "pin_window",
    "always on top": "pin_window",
    "topmost": "pin_window",
    "power": "power",
    "lock": "power",
    "sleep": "power",
    "screen off": "power",
    "screen_off": "power",
    "display off": "power",
}

_KEEP_AWAKE_LOCK = threading.Lock()
_KEEP_AWAKE_ACTIVE = False

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002

_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002
_WM_COMMAND = 0x0111
_WM_SYSCOMMAND = 0x0112
_WM_APPCOMMAND = 0x0319
_SC_MONITORPOWER = 0xF170
_SHELL_TOGGLE_DESKTOP_ICONS = 0x7402

_APPCOMMAND_VOLUME_MUTE = 0x80000
_APPCOMMAND_VOLUME_DOWN = 0x90000
_APPCOMMAND_VOLUME_UP = 0xA0000
_APPCOMMAND_MICROPHONE_VOLUME_MUTE = 0x180000

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010

_NIGHT_LIGHT_STATE_SUBKEY = (
    r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current"
    r"\default$windows.data.bluelightreduction.bluelightreductionstate"
    r"\windows.data.bluelightreduction.bluelightreductionstate"
)
_PERSONALIZE_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

_WINRT_AWAIT_HELPER = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await-WinRT($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    if (-not $netTask.Wait(9000)) {
        throw 'WinRT operation timed out.'
    }
    return $netTask.Result
}
"""


def _parse_json_dict(raw: str) -> dict[str, Any] | None:
    for line in reversed((raw or "").splitlines()):
        cleaned = line.strip()
        if cleaned.startswith("{") and cleaned.endswith("}"):
            try:
                parsed = json.loads(cleaned)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


def _run_hidden_powershell(
    ps_script: str,
    *,
    timeout_sec: float = 15.0,
    run_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    runner = run_fn or subprocess.run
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
        proc = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            shell=False,
            creationflags=creationflags,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "powershell.exe could not be found."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"PowerShell WinRT command timed out ({timeout_sec:.0f}s)."}
    except Exception as exc:
        return {"ok": False, "error": f"Subprocess failed: {exc}"}

    payload = _parse_json_dict(getattr(proc, "stdout", ""))
    if payload is None:
        hint = (
            getattr(proc, "stderr", "").strip()
            or getattr(proc, "stdout", "").strip()
            or f"exit code {getattr(proc, 'returncode', 1)}"
        )
        return {"ok": False, "error": f"Unreadable PowerShell output ({hint[:160]})."}
    return payload


def _toggle_hotspot(action: str) -> str:
    act = action if action in {"on", "off", "status", "toggle"} else "status"
    if act == "toggle":
        current = toggle_mobile_hotspot("status")
        act = "off" if "Status: On" in current else "on"
    return toggle_mobile_hotspot(act)


def _toggle_radio(
    kind: str,
    action: str,
    *,
    run_fn: Callable[..., Any] | None = None,
) -> str:
    act = action if action in {"on", "off", "toggle", "status"} else "toggle"
    ps = f"""
$ErrorActionPreference = 'Stop'
$targetKind = '{kind}'
$act = '{act}'
try {{
    [void][Windows.Devices.Radios.Radio, Windows.Devices.Radios, ContentType=WindowsRuntime]
    [void][Windows.Devices.Radios.RadioState, Windows.Devices.Radios, ContentType=WindowsRuntime]
    [void][Windows.Devices.Radios.RadioAccessStatus, Windows.Devices.Radios, ContentType=WindowsRuntime]
    {_WINRT_AWAIT_HELPER}
    $radios = Await-WinRT ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $radio = $radios | Where-Object {{ $_.Kind.ToString() -eq $targetKind }} | Select-Object -First 1
    if ($null -eq $radio) {{
        @{{ ok = $false; kind = $targetKind; state = 'Unavailable'; error = "$targetKind radio hardware was not found on this device." }} | ConvertTo-Json -Compress
        exit 0
    }}
    $access = Await-WinRT ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
    if ($act -ne 'status') {{
        $cur = $radio.State.ToString()
        $want = if ($act -eq 'toggle') {{
            if ($cur -eq 'On') {{ 'Off' }} else {{ 'On' }}
        }} elseif ($act -eq 'on') {{
            'On'
        }} else {{
            'Off'
        }}
        $enumState = [Windows.Devices.Radios.RadioState]::$want
        $setRes = Await-WinRT ($radio.SetStateAsync($enumState)) ([Windows.Devices.Radios.RadioAccessStatus])
        $access = $setRes
    }}
    @{{ ok = $true; kind = $targetKind; name = [string]$radio.Name; state = $radio.State.ToString(); access = $access.ToString(); error = '' }} | ConvertTo-Json -Compress
}} catch {{
    @{{ ok = $false; kind = $targetKind; state = 'Unknown'; error = $_.Exception.Message }} | ConvertTo-Json -Compress
}}
""".strip()

    res = _run_hidden_powershell(ps, run_fn=run_fn)
    label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
    if not res.get("ok"):
        return f"Error: {label} {act} failed — {res.get('error', 'Unknown WinRT error')}"
    state = str(res.get("state") or "Unknown")
    access = str(res.get("access") or "")
    if act != "status" and access and access != "Allowed":
        return f"Error: Windows denied {label} radio control (access={access}, state={state})."
    if act == "status":
        return f"{label} Status: {state}."
    return f"{label} is now {state.upper()}."


def _bump_cloudstore_timestamp(buf: bytearray) -> None:
    """Increment the protobuf-encoded CloudStore varint timestamp starting at byte 10."""
    if len(buf) < 15:
        return
    value = 0
    shift = 0
    end_idx = 10
    for i in range(10, min(len(buf), 19)):
        b = buf[i]
        value |= (b & 0x7F) << shift
        end_idx = i
        if (b & 0x80) == 0:
            break
        shift += 7
    width = end_idx - 10 + 1
    next_val = value + 1
    for offset in range(width):
        byte_val = (next_val >> (7 * offset)) & 0x7F
        if offset < width - 1:
            byte_val |= 0x80
        buf[10 + offset] = byte_val


def _is_night_light_enabled(data: bytes) -> bool:
    if len(data) >= 25 and data[23] == 0x10 and data[24] == 0x00:
        return True
    return len(data) >= 19 and data[18] == 0x15 and len(data) >= 43


def _transform_night_light_bytes(data: bytes, enable: bool) -> bytes:
    """Return updated Windows 11 CloudStore BlueLightReductionState binary payload."""
    currently_on = _is_night_light_enabled(data)
    buf = bytearray(data)
    if enable and not currently_on and len(buf) >= 25:
        buf[18] = (buf[18] + 2) & 0xFF
        buf[23:23] = b"\x10\x00"
    elif not enable and currently_on and len(buf) >= 25 and buf[23] == 0x10 and buf[24] == 0x00:
        buf[18] = max(0, buf[18] - 2)
        del buf[23:25]
    _bump_cloudstore_timestamp(buf)
    return bytes(buf)


def _toggle_night_light(
    action: str,
    *,
    read_data_fn: Callable[[], bytes] | None = None,
    write_data_fn: Callable[[bytes], None] | None = None,
) -> str:
    act = action if action in {"on", "off", "toggle", "status"} else "toggle"

    def _default_read() -> bytes:
        if sys.platform != "win32" or winreg is None:
            raise OSError("Night Light requires Windows 11 registry.")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _NIGHT_LIGHT_STATE_SUBKEY, 0, winreg.KEY_READ) as key:
            raw, _typ = winreg.QueryValueEx(key, "Data")
            return bytes(raw)

    def _default_write(payload: bytes) -> None:
        if sys.platform != "win32" or winreg is None:
            raise OSError("Night Light requires Windows 11 registry.")
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _NIGHT_LIGHT_STATE_SUBKEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "Data", 0, winreg.REG_BINARY, payload)

    try:
        current_bytes = (read_data_fn or _default_read)()
    except Exception as exc:
        return f"Error: Could not inspect Windows Night Light state: {exc}"

    is_on = _is_night_light_enabled(current_bytes)
    if act == "status":
        return f"Night Light Status: {'On' if is_on else 'Off'}."

    target_on = (not is_on) if act == "toggle" else (act == "on")
    if target_on != is_on or len(current_bytes) >= 25:
        updated = _transform_night_light_bytes(current_bytes, target_on)
        try:
            (write_data_fn or _default_write)(updated)
        except Exception as exc:
            return f"Error: Could not update Night Light registry state: {exc}"
    return f"Night Light is now {'ON' if target_on else 'OFF'}."


def _toggle_brightness(
    action: str,
    value: int | None,
    *,
    run_fn: Callable[..., Any] | None = None,
) -> str:
    act = action if action in {"set", "up", "down", "status", "toggle"} else "status"
    if value is not None and act in {"toggle", "status"}:
        act = "set"

    target_val = -1 if value is None else max(0, min(100, int(value)))
    ps = f"""
$ErrorActionPreference = 'Stop'
$act = '{act}'
$val = {target_val}
try {{
    $curObj = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $curObj) {{
        @{{ ok = $false; error = 'Display brightness WMI control is unavailable on this monitor.' }} | ConvertTo-Json -Compress
        exit 0
    }}
    $cur = [int]$curObj.CurrentBrightness
    if ($act -eq 'status') {{
        @{{ ok = $true; brightness = $cur }} | ConvertTo-Json -Compress
        exit 0
    }}
    $newVal = if ($act -eq 'up') {{
        [Math]::Min(100, $cur + $(if ($val -gt 0) {{ $val }} else {{ 10 }}))
    }} elseif ($act -eq 'down') {{
        [Math]::Max(0, $cur - $(if ($val -gt 0) {{ $val }} else {{ 10 }}))
    }} elseif ($val -ge 0) {{
        [Math]::Max(0, [Math]::Min(100, $val))
    }} elseif ($act -eq 'toggle') {{
        if ($cur -gt 50) {{ 40 }} else {{ 80 }}
    }} else {{
        $cur
    }}
    $methods = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | Select-Object -First 1
    $null = Invoke-CimMethod -InputObject $methods -MethodName WmiSetBrightness -Arguments @{{ Timeout = 1; Brightness = [byte]$newVal }}
    @{{ ok = $true; brightness = [int]$newVal }} | ConvertTo-Json -Compress
}} catch {{
    @{{ ok = $false; error = $_.Exception.Message }} | ConvertTo-Json -Compress
}}
""".strip()

    res = _run_hidden_powershell(ps, run_fn=run_fn)
    if not res.get("ok"):
        return f"Error: {res.get('error', 'Brightness adjustment failed.')}"
    level = int(res.get("brightness", 0))
    if act == "status":
        return f"Screen Brightness: {level}%."
    return f"Screen brightness set to {level}%."


class _COMGUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, uuid_str: str) -> _COMGUID:
        g = cls()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(uuid_str).bytes_le, 16)
        return g


def _with_core_audio_endpoint(
    data_flow: int,
    op: Callable[[Any, Any], dict[str, Any]],
) -> dict[str, Any]:
    """Run `op(p_endpoint, vtable)` safely against Windows Core Audio `IAudioEndpointVolume`."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Core Audio requires Windows 11."}

    ole32 = ctypes.WinDLL("ole32")
    hr_init = int(ole32.CoInitializeEx(None, 0x0))
    did_init = hr_init in (0, 1)
    # 0x80010106 == RPC_E_CHANGED_MODE (thread already COM-initialized, e.g. Qt STA)
    if not did_init and (hr_init & 0xFFFFFFFF) != 0x80010106:
        return {"ok": False, "error": f"CoInitializeEx failed (hr=0x{hr_init & 0xFFFFFFFF:08X})"}

    p_enum = ctypes.c_void_p()
    p_dev = ctypes.c_void_p()
    p_ep = ctypes.c_void_p()

    def _release(ptr: ctypes.c_void_p) -> None:
        if ptr.value:
            try:
                vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                rel = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
                rel(ptr)
            except Exception:
                pass

    try:
        clsid_enum = _COMGUID.from_uuid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        iid_enum = _COMGUID.from_uuid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        iid_ep = _COMGUID.from_uuid("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        hr = int(
            ole32.CoCreateInstance(
                ctypes.byref(clsid_enum),
                None,
                1 | 4,
                ctypes.byref(iid_enum),
                ctypes.byref(p_enum),
            )
        )
        if hr != 0 or not p_enum.value:
            return {"ok": False, "error": f"MMDeviceEnumerator failed (hr=0x{hr & 0xFFFFFFFF:08X})"}

        enum_vtbl = ctypes.cast(p_enum, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_default = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(enum_vtbl[4])
        hr = int(get_default(p_enum, data_flow, 1, ctypes.byref(p_dev)))
        if hr != 0 or not p_dev.value:
            return {"ok": False, "error": "No default audio endpoint found."}

        dev_vtbl = ctypes.cast(p_dev, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        activate = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_COMGUID),
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(dev_vtbl[3])
        hr = int(activate(p_dev, ctypes.byref(iid_ep), 1 | 4, None, ctypes.byref(p_ep)))
        if hr != 0 or not p_ep.value:
            return {"ok": False, "error": "Failed to activate IAudioEndpointVolume."}

        ep_vtbl = ctypes.cast(p_ep, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return op(p_ep, ep_vtbl)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        _release(p_ep)
        _release(p_dev)
        _release(p_enum)
        if did_init:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _default_audio_com(data_flow: int, action: str, value: int | None) -> dict[str, Any]:
    def _run(p_ep: Any, ep_vtbl: Any) -> dict[str, Any]:
        get_scalar = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
        )(ep_vtbl[9])
        set_scalar = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
        )(ep_vtbl[7])
        get_mute = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )(ep_vtbl[15])
        set_mute = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p
        )(ep_vtbl[14])

        lvl = ctypes.c_float(0.0)
        muted = ctypes.c_int(0)
        get_scalar(p_ep, ctypes.byref(lvl))
        get_mute(p_ep, ctypes.byref(muted))
        cur_pct = int(round(max(0.0, min(1.0, float(lvl.value))) * 100))
        cur_mute = bool(muted.value)

        if action == "status":
            return {"ok": True, "level": cur_pct, "muted": cur_mute}
        if action in {"mute", "unmute", "toggle"} and data_flow == 1:
            new_mute = (not cur_mute) if action == "toggle" else (action == "mute")
            set_mute(p_ep, 1 if new_mute else 0, None)
            return {"ok": True, "level": cur_pct, "muted": new_mute}
        if action == "mute":
            set_mute(p_ep, 1, None)
            return {"ok": True, "level": cur_pct, "muted": True}
        if action == "unmute":
            set_mute(p_ep, 0, None)
            return {"ok": True, "level": cur_pct, "muted": False}
        if action == "toggle":
            new_mute = not cur_mute
            set_mute(p_ep, 1 if new_mute else 0, None)
            return {"ok": True, "level": cur_pct, "muted": new_mute}

        step = int(value) if (value is not None and value > 0) else 10
        if action == "up":
            new_pct = min(100, cur_pct + step)
        elif action == "down":
            new_pct = max(0, cur_pct - step)
        else:
            new_pct = max(0, min(100, int(value if value is not None else cur_pct)))

        set_scalar(p_ep, ctypes.c_float(new_pct / 100.0), None)
        if new_pct > 0 and cur_mute:
            set_mute(p_ep, 0, None)
            cur_mute = False
        return {"ok": True, "level": new_pct, "muted": cur_mute}

    return _with_core_audio_endpoint(data_flow, _run)


def _send_appcommand(cmd_flag: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        u32 = ctypes.windll.user32
        hwnd = int(u32.GetForegroundWindow() or u32.GetDesktopWindow() or _HWND_BROADCAST)
        u32.SendMessageW(wintypes.HWND(hwnd), _WM_APPCOMMAND, hwnd, cmd_flag)
        return True
    except Exception:
        return False


def _toggle_volume(
    action: str,
    value: int | None,
    *,
    audio_fn: Callable[[int, str, int | None], dict[str, Any]] | None = None,
    appcommand_fn: Callable[[int], bool] | None = None,
) -> str:
    act = action if action in {"set", "up", "down", "mute", "unmute", "toggle", "status"} else "status"
    if value is not None and act in {"toggle", "status"}:
        act = "set"

    fn = audio_fn or _default_audio_com
    res = fn(0, act, value)
    if res.get("ok"):
        lvl = int(res.get("level", 0))
        muted = bool(res.get("muted", False))
        if act == "status":
            return f"Volume Status: {lvl}% ({'Muted' if muted else 'Unmuted'})."
        if act in {"mute", "unmute", "toggle"}:
            return f"Audio is now {'MUTED' if muted else 'UNMUTED'} (Volume: {lvl}%)."
        return f"Master volume set to {lvl}%."

    cmd_sender = appcommand_fn or _send_appcommand
    fallback_cmd = {
        "mute": _APPCOMMAND_VOLUME_MUTE,
        "unmute": _APPCOMMAND_VOLUME_MUTE,
        "toggle": _APPCOMMAND_VOLUME_MUTE,
        "up": _APPCOMMAND_VOLUME_UP,
        "down": _APPCOMMAND_VOLUME_DOWN,
    }.get(act)
    if fallback_cmd is not None and cmd_sender(fallback_cmd):
        return f"Sent Windows volume {act} command."
    return f"Error: Volume control failed — {res.get('error', 'Audio endpoint unavailable.')}"


def _toggle_mic_mute(
    action: str,
    *,
    audio_fn: Callable[[int, str, int | None], dict[str, Any]] | None = None,
    appcommand_fn: Callable[[int], bool] | None = None,
) -> str:
    act = action if action in {"mute", "unmute", "toggle", "status"} else "toggle"
    if action in {"on"}:
        act = "mute"
    elif action in {"off"}:
        act = "unmute"

    fn = audio_fn or _default_audio_com
    res = fn(1, act, None)
    if res.get("ok"):
        muted = bool(res.get("muted", False))
        if act == "status":
            return f"Microphone Status: {'Muted' if muted else 'Active'}."
        return f"Microphone is now {'MUTED' if muted else 'UNMUTED'}."

    cmd_sender = appcommand_fn or _send_appcommand
    if act in {"mute", "unmute", "toggle"} and cmd_sender(_APPCOMMAND_MICROPHONE_VOLUME_MUTE):
        return f"Sent Windows microphone {act} command."
    return f"Error: Microphone mute failed — {res.get('error', 'Capture endpoint unavailable.')}"


def _toggle_dark_mode(
    action: str,
    *,
    read_theme_fn: Callable[[], int] | None = None,
    write_theme_fn: Callable[[int], None] | None = None,
) -> str:
    norm = (action or "toggle").strip().lower()
    if norm in {"on", "dark", "enable"}:
        act = "dark"
    elif norm in {"off", "light", "disable"}:
        act = "light"
    elif norm == "status":
        act = "status"
    else:
        act = "toggle"

    def _default_read() -> int:
        if sys.platform != "win32" or winreg is None:
            raise OSError("Dark Mode requires Windows 11 registry.")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_SUBKEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val)

    def _default_write(light_val: int) -> None:
        if sys.platform != "win32" or winreg is None:
            raise OSError("Dark Mode requires Windows 11 registry.")
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _PERSONALIZE_SUBKEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, light_val)
            winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, light_val)
        result_dw = ctypes.c_ulong(0)
        ctypes.windll.user32.SendMessageTimeoutW(
            wintypes.HWND(_HWND_BROADCAST),
            _WM_SETTINGCHANGE,
            0,
            ctypes.c_wchar_p("ImmersiveColorSet"),
            _SMTO_ABORTIFHUNG,
            2000,
            ctypes.byref(result_dw),
        )

    try:
        current_light = (read_theme_fn or _default_read)()
    except Exception as exc:
        return f"Error: Could not read Windows theme mode: {exc}"

    currently_dark = current_light == 0
    if act == "status":
        return f"Theme Mode: {'Dark' if currently_dark else 'Light'}."

    target_dark = (not currently_dark) if act == "toggle" else (act == "dark")
    try:
        (write_theme_fn or _default_write)(0 if target_dark else 1)
    except Exception as exc:
        return f"Error: Could not update Windows Dark Mode: {exc}"
    return f"Windows theme switched to {'Dark' if target_dark else 'Light'} mode."


def reset_keep_awake() -> None:
    """Reset `SetThreadExecutionState` cleanly back to default power management."""
    global _KEEP_AWAKE_ACTIVE
    with _KEEP_AWAKE_LOCK:
        _KEEP_AWAKE_ACTIVE = False
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
        except Exception:
            pass


atexit.register(reset_keep_awake)


def _toggle_keep_awake(
    action: str,
    *,
    exec_state_fn: Callable[[int], int] | None = None,
) -> str:
    global _KEEP_AWAKE_ACTIVE
    act = action if action in {"on", "off", "toggle", "status"} else "toggle"

    with _KEEP_AWAKE_LOCK:
        if act == "status":
            return f"Keep Awake Status: {'ON' if _KEEP_AWAKE_ACTIVE else 'OFF'}."
        enable = (not _KEEP_AWAKE_ACTIVE) if act == "toggle" else (act == "on")
        flags = (_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED) if enable else _ES_CONTINUOUS
        if exec_state_fn is not None:
            ok = bool(exec_state_fn(flags))
        elif sys.platform == "win32":
            ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
        else:
            ok = False
        if not ok:
            return "Error: SetThreadExecutionState failed to update Keep Awake mode."
        _KEEP_AWAKE_ACTIVE = enable
    return f"Keep Awake is now {'ON (screen & system will stay awake)' if enable else 'OFF'}."


def _default_desktop_icons_op(action: str) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"ok": False, "error": "Desktop icons require Windows 11."}
    u32 = ctypes.windll.user32
    defview = 0

    progman = int(u32.FindWindowW("Progman", None) or 0)
    if progman:
        defview = int(u32.FindWindowExW(wintypes.HWND(progman), 0, "SHELLDLL_DefView", None) or 0)

    if not defview:
        wnd_enum = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd: int, _lp: int) -> bool:
            nonlocal defview
            found = int(u32.FindWindowExW(wintypes.HWND(hwnd), 0, "SHELLDLL_DefView", None) or 0)
            if found:
                defview = found
                return False
            return True

        u32.EnumWindows(wnd_enum(_enum_cb), 0)

    if not defview:
        return {"ok": False, "error": "Desktop SHELLDLL_DefView window was not found."}

    listview = int(u32.FindWindowExW(wintypes.HWND(defview), 0, "SysListView32", None) or 0)
    visible_before = bool(u32.IsWindowVisible(wintypes.HWND(listview or defview)))

    if action == "status":
        return {"ok": True, "visible": visible_before}

    want_visible = (not visible_before) if action == "toggle" else (action == "show")
    if want_visible != visible_before:
        u32.SendMessageW(wintypes.HWND(defview), _WM_COMMAND, _SHELL_TOGGLE_DESKTOP_ICONS, 0)
        visible_after = bool(u32.IsWindowVisible(wintypes.HWND(listview or defview)))
        if visible_after != want_visible and listview:
            u32.ShowWindow(wintypes.HWND(listview), 5 if want_visible else 0)
            visible_after = want_visible
    else:
        visible_after = visible_before

    return {"ok": True, "visible": visible_after}


def _toggle_desktop_icons(
    action: str,
    *,
    icons_op_fn: Callable[[str], dict[str, Any]] | None = None,
) -> str:
    norm = (action or "toggle").strip().lower()
    if norm in {"off", "hide"}:
        act = "hide"
    elif norm in {"on", "show"}:
        act = "show"
    elif norm == "status":
        act = "status"
    else:
        act = "toggle"

    res = (icons_op_fn or _default_desktop_icons_op)(act)
    if not res.get("ok"):
        return f"Error: Desktop icons failed — {res.get('error', 'SHELLDLL_DefView missing.')}"
    visible = bool(res.get("visible", True))
    if act == "status":
        return f"Desktop Icons Status: {'Visible' if visible else 'Hidden'}."
    return f"Desktop icons are now {'VISIBLE' if visible else 'HIDDEN'}."


def _toggle_pin_window(
    action: str,
    *,
    target_window_fn: Callable[[], tuple[int, str]] | None = None,
    pin_hwnd_fn: Callable[[int, str], dict[str, Any]] | None = None,
) -> str:
    norm = (action or "toggle").strip().lower()
    act = norm if norm in {"on", "off", "toggle", "status"} else "toggle"

    if target_window_fn is not None:
        hwnd, title = target_window_fn()
    else:
        hwnd, title = get_last_external_window()
        if hwnd <= 0:
            hwnd, title = capture_current_external_window()

    if hwnd <= 0:
        return "Error: No external window is tracked to pin on top."

    def _default_pin(target_hwnd: int, req_act: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Pin window requires Windows 11."}
        u32 = ctypes.windll.user32
        get_ptr = getattr(u32, "GetWindowLongPtrW", None) or getattr(u32, "GetWindowLongW")
        get_ptr.restype = ctypes.c_ssize_t
        exstyle = int(get_ptr(wintypes.HWND(target_hwnd), _GWL_EXSTYLE))
        is_top = bool(exstyle & _WS_EX_TOPMOST)
        if req_act == "status":
            return {"ok": True, "pinned": is_top}
        want_pin = (not is_top) if req_act == "toggle" else (req_act == "on")
        insert_after = _HWND_TOPMOST if want_pin else _HWND_NOTOPMOST
        ok = bool(
            u32.SetWindowPos(
                wintypes.HWND(target_hwnd),
                wintypes.HWND(insert_after),
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
        )
        return {"ok": ok, "pinned": want_pin, "error": "" if ok else "SetWindowPos failed."}

    res = (pin_hwnd_fn or _default_pin)(hwnd, act)
    if not res.get("ok"):
        return f"Error: Could not pin '{title}': {res.get('error', 'SetWindowPos failed.')}"
    pinned = bool(res.get("pinned", False))
    if act == "status":
        return f"Window '{title}' is {'pinned Always-On-Top' if pinned else 'not pinned'}."
    return f"Window '{title}' is now {'PINNED (Always on Top)' if pinned else 'UNPINNED'}."


def _trigger_power(
    action: str,
    *,
    lock_fn: Callable[[], bool] | None = None,
    screen_off_fn: Callable[[], bool] | None = None,
    sleep_fn: Callable[[], bool] | None = None,
) -> str:
    norm = (action or "lock").strip().lower().replace(" ", "_")
    if norm not in {"lock", "screen_off", "sleep"}:
        return "Error: Unsupported power action. Use 'lock', 'screen_off', or 'sleep'."

    if norm == "lock":
        ok = (
            lock_fn()
            if lock_fn is not None
            else (sys.platform == "win32" and bool(ctypes.windll.user32.LockWorkStation()))
        )
        return "Locked Windows workstation." if ok else "Error: LockWorkStation failed."

    if norm == "screen_off":
        def _default_screen_off() -> bool:
            if sys.platform != "win32":
                return False
            ctypes.windll.user32.SendMessageW(
                wintypes.HWND(_HWND_BROADCAST),
                _WM_SYSCOMMAND,
                _SC_MONITORPOWER,
                2,
            )
            return True

        ok = screen_off_fn() if screen_off_fn is not None else _default_screen_off()
        return "Turned off monitor display." if ok else "Error: Screen off command failed."

    def _default_sleep() -> bool:
        if sys.platform != "win32":
            return False
        return bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))

    ok = sleep_fn() if sleep_fn is not None else _default_sleep()
    return "Entered Windows Sleep mode." if ok else "Error: SetSuspendState failed."


def system_toggle(
    target: str,
    action: str = "toggle",
    value: int | None = None,
) -> str:
    """Unified 12-in-1 Windows 11 system quick toggle & telemetry tool."""
    raw_target = " ".join((target or "").strip().lower().split())
    canonical_target = _TARGET_ALIASES.get(raw_target)
    if canonical_target is None:
        supported = ", ".join(sorted(set(_TARGET_ALIASES.values())))
        return f"Error: Unknown system toggle target '{target}'. Supported: {supported}."

    act = " ".join((action or "toggle").strip().lower().split())

    if canonical_target == "hotspot":
        return _toggle_hotspot(act)
    if canonical_target == "wifi":
        return _toggle_radio("WiFi", act)
    if canonical_target == "bluetooth":
        return _toggle_radio("Bluetooth", act)
    if canonical_target == "night_light":
        return _toggle_night_light(act)
    if canonical_target == "brightness":
        return _toggle_brightness(act, value)
    if canonical_target == "volume":
        return _toggle_volume(act, value)
    if canonical_target == "mic_mute":
        return _toggle_mic_mute(act)
    if canonical_target == "dark_mode":
        return _toggle_dark_mode(act)
    if canonical_target == "keep_awake":
        return _toggle_keep_awake(act)
    if canonical_target == "desktop_icons":
        return _toggle_desktop_icons(act)
    if canonical_target == "pin_window":
        return _toggle_pin_window(act)

    # Power handles aliases where `target` itself was "lock" / "sleep" / "screen_off"
    if raw_target in {"lock", "sleep", "screen_off", "screen off", "display off"} and act == "toggle":
        act = "screen_off" if raw_target in {"screen off", "display off"} else raw_target
    return _trigger_power(act)
