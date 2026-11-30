"""Win32 ctypes window enumeration, focusing, and active browser tab closing."""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vayu.tools.browser_controller import BrowserController

_BROWSER_TITLE_MARKERS = ("chrome", "brave", "edge", "firefox", "opera")
_SW_RESTORE = 9
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_W = 0x57


def find_windows(title_substring: str = "") -> list[dict[str, Any]]:
    """Enumerate visible top-level Windows desktop windows matching `title_substring`."""
    if sys.platform != "win32":
        return []

    user32 = ctypes.windll.user32
    windows: list[dict[str, Any]] = []
    tokens = [t for t in title_substring.strip().lower().split() if t]

    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        lowered = title.lower()
        if not tokens or all(tok in lowered for tok in tokens):
            windows.append({"hwnd": int(hwnd), "title": title})
        return True

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return windows


def focus_hwnd(hwnd: int) -> bool:
    """Restore if minimized and bring `hwnd` to foreground."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def focus_window(title_substring: str) -> bool:
    """Focus the first visible top-level window matching `title_substring`."""
    matches = find_windows(title_substring)
    if not matches:
        return False
    return focus_hwnd(int(matches[0]["hwnd"]))


def send_ctrl_w() -> None:
    """Send Ctrl+W keychord via Win32 `SendInput` to close the focused browser tab."""
    if sys.platform != "win32":
        return

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_ulong),
            ("union", _INPUT_UNION),
        ]

    def _key_input(vk: int, flags: int = 0) -> _INPUT:
        return _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
        )

    events = (
        _key_input(_VK_CONTROL, 0),
        _key_input(_VK_W, 0),
        _key_input(_VK_W, _KEYEVENTF_KEYUP),
        _key_input(_VK_CONTROL, _KEYEVENTF_KEYUP),
    )
    arr = (_INPUT * len(events))(*events)
    ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))


def _is_browser_window_title(title: str) -> bool:
    lower = title.lower()
    return any(marker in lower for marker in _BROWSER_TITLE_MARKERS)


def close_browser_tab(
    target: str = "",
    *,
    controller: BrowserController | None = None,
    find_windows_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    focus_hwnd_fn: Callable[[int], bool] | None = None,
    send_ctrl_w_fn: Callable[[], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Close a matching Playwright tab or native Windows browser tab via Ctrl+W."""
    cleaned_target = target.strip()

    # 1. Check active Playwright tab first if Playwright is open
    if controller is not None and controller.is_running:
        closed_pw, pw_msg = controller.close_tab(cleaned_target)
        if closed_pw:
            return pw_msg

    finder = find_windows_fn or find_windows
    focuser = focus_hwnd_fn or focus_hwnd
    sender = send_ctrl_w_fn or send_ctrl_w
    sleeper = sleep_fn or time.sleep

    all_windows = finder("")
    browser_windows = [w for w in all_windows if _is_browser_window_title(str(w.get("title", "")))]

    matched_win: dict[str, Any] | None = None
    if cleaned_target:
        tokens = [t for t in cleaned_target.lower().split() if t]
        # Prefer browser windows matching all tokens
        for w in browser_windows:
            title_low = str(w.get("title", "")).lower()
            if all(tok in title_low for tok in tokens):
                matched_win = w
                break
        # Fallback to any visible window matching all tokens
        if matched_win is None:
            for w in all_windows:
                title_low = str(w.get("title", "")).lower()
                if all(tok in title_low for tok in tokens):
                    matched_win = w
                    break
    elif browser_windows:
        matched_win = browser_windows[0]

    if matched_win is None:
        if browser_windows:
            titles = ", ".join(f"'{w['title']}'" for w in browser_windows[:8])
            return (
                f"Error: No open browser window matched '{cleaned_target}'. "
                f"Open browser windows: {titles}."
            )
        return (
            f"Error: No open browser window found matching '{cleaned_target}'."
            if cleaned_target
            else "Error: No open browser windows found."
        )

    focuser(int(matched_win["hwnd"]))
    sleeper(0.12)
    sender()
    return f"Closed active tab in '{matched_win['title']}'."
