"""Win32 ctypes window enumeration, foreground tracking, SendInput keystrokes, and browser window reuse."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import psutil
import pyperclip

if TYPE_CHECKING:
    from vayu.tools.browser_controller import BrowserController

_BROWSER_TITLE_MARKERS = ("chrome", "brave", "edge", "firefox", "opera")
_BROWSER_PROCESS_MAP: dict[str, str] = {
    "brave": "brave.exe",
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
}
_EXE_TO_BROWSER: dict[str, str] = {exe: name for name, exe in _BROWSER_PROCESS_MAP.items()}
_BROWSER_ALIASES: dict[str, str] = {
    "brave": "brave",
    "brave browser": "brave",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "msedge": "edge",
    "microsoft edge": "edge",
}
_IGNORED_SHELL_CLASSES = frozenset(
    {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
    }
)

_SW_RESTORE = 9
_WM_NULL = 0x0000
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_MAPVK_VK_TO_VSC = 0

VK_LBUTTON = 0x01
VK_BACK = 0x08
VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_ESCAPE = 0x1B
VK_A = 0x41
VK_C = 0x43
VK_L = 0x4C
VK_T = 0x54
VK_V = 0x56
VK_W = 0x57

_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E})

_CACHED_USER32: Any | None = None
_CACHED_KERNEL32: Any | None = None
_EXTERNAL_WIN_LOCK = threading.Lock()
_LAST_EXTERNAL_WINDOW: tuple[int, str] = (0, "")
_OWN_VAYU_HWNDS: set[int] = set()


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


def _get_user32() -> Any | None:
    if sys.platform != "win32":
        return None
    global _CACHED_USER32
    if _CACHED_USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetDesktopWindow.argtypes = []
        u32.GetDesktopWindow.restype = wintypes.HWND
        u32.GetShellWindow.argtypes = []
        u32.GetShellWindow.restype = wintypes.HWND
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetClassNameW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u32.AttachThreadInput.restype = wintypes.BOOL
        u32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
        u32.GetKeyboardLayout.restype = wintypes.HKL
        u32.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.HKL]
        u32.MapVirtualKeyExW.restype = wintypes.UINT
        u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.SendMessageW.restype = ctypes.c_ssize_t
        u32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        u32.SendInput.restype = wintypes.UINT
        u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u32.GetAsyncKeyState.restype = ctypes.c_short
        _CACHED_USER32 = u32
    return _CACHED_USER32


def _get_kernel32() -> Any | None:
    if sys.platform != "win32":
        return None
    global _CACHED_KERNEL32
    if _CACHED_KERNEL32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = wintypes.DWORD
        _CACHED_KERNEL32 = k32
    return _CACHED_KERNEL32


def _read_window_text(u32: Any, hwnd: int) -> str:
    length = int(u32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    u32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value.strip()


def _read_window_class(u32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    copied = int(u32.GetClassNameW(wintypes.HWND(hwnd), buf, 128))
    return buf.value[:copied] if copied > 0 else ""


def register_own_hwnd(hwnd: int) -> None:
    """Register Vayu's own HWND so it is never stored as an external target window."""
    if hwnd and int(hwnd) > 0:
        with _EXTERNAL_WIN_LOCK:
            _OWN_VAYU_HWNDS.add(int(hwnd))


def get_own_vayu_hwnds() -> set[int]:
    """Return a snapshot copy of registered Vayu HWNDs."""
    with _EXTERNAL_WIN_LOCK:
        return set(_OWN_VAYU_HWNDS)


def is_own_vayu_hwnd(hwnd: int) -> bool:
    """Return True if `hwnd` belongs to Vayu (registered HWND or current PID)."""
    clean = int(hwnd or 0)
    if clean <= 0:
        return False
    with _EXTERNAL_WIN_LOCK:
        if clean in _OWN_VAYU_HWNDS:
            return True
    u32 = _get_user32()
    if u32 is not None and u32.IsWindow(wintypes.HWND(clean)):
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(clean), ctypes.byref(pid))
        if pid.value and int(pid.value) == os.getpid():
            return True
    return False


def clear_last_external_window() -> None:
    """Reset the tracked external foreground window (primarily for isolated tests)."""
    global _LAST_EXTERNAL_WINDOW
    with _EXTERNAL_WIN_LOCK:
        _LAST_EXTERNAL_WINDOW = (0, "")


def get_foreground_window_info(
    *,
    get_fg_fn: Callable[[], int] | None = None,
    get_text_fn: Callable[[int], str] | None = None,
) -> tuple[int, str]:
    """Return `(hwnd, title)` for the active Windows foreground window, or `(0, '')`."""
    if get_fg_fn is not None:
        hwnd = int(get_fg_fn() or 0)
        if hwnd <= 0:
            return (0, "")
        title = (get_text_fn(hwnd) if get_text_fn is not None else "").strip()
        return (hwnd, title)

    u32 = _get_user32()
    if u32 is None:
        return (0, "")
    hwnd = int(u32.GetForegroundWindow() or 0)
    if hwnd <= 0:
        return (0, "")
    title = _read_window_text(u32, hwnd)
    return (hwnd, title)


def record_last_external_window(
    hwnd: int,
    title: str,
    *,
    own_hwnd: int = 0,
) -> bool:
    """Store `(hwnd, title)` if it represents a non-Vayu, non-desktop top-level window."""
    global _LAST_EXTERNAL_WINDOW
    clean_hwnd = int(hwnd or 0)
    clean_title = (title or "").strip()
    if clean_hwnd <= 0 or not clean_title:
        return False

    with _EXTERNAL_WIN_LOCK:
        if clean_hwnd == own_hwnd or clean_hwnd in _OWN_VAYU_HWNDS:
            return False

    u32 = _get_user32()
    if u32 is not None and u32.IsWindow(wintypes.HWND(clean_hwnd)):
        desktop = int(u32.GetDesktopWindow() or 0)
        shell = int(u32.GetShellWindow() or 0)
        if clean_hwnd in (desktop, shell):
            return False
        if _read_window_class(u32, clean_hwnd) in _IGNORED_SHELL_CLASSES:
            return False
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(clean_hwnd), ctypes.byref(pid))
        if pid.value and int(pid.value) == os.getpid():
            return False

    with _EXTERNAL_WIN_LOCK:
        _LAST_EXTERNAL_WINDOW = (clean_hwnd, clean_title)
    return True


def get_last_external_window() -> tuple[int, str]:
    """Return the most recently tracked non-Vayu foreground `(hwnd, title)`."""
    with _EXTERNAL_WIN_LOCK:
        return _LAST_EXTERNAL_WINDOW


def capture_current_external_window(*, own_hwnd: int = 0) -> tuple[int, str]:
    """Read current Win32 foreground window and update last external tracker if valid."""
    hwnd, title = get_foreground_window_info()
    if record_last_external_window(hwnd, title, own_hwnd=own_hwnd):
        return (hwnd, title)
    return get_last_external_window()


def find_windows(title_substring: str = "") -> list[dict[str, Any]]:
    """Enumerate visible top-level Windows desktop windows matching `title_substring`."""
    u32 = _get_user32()
    if u32 is None:
        return []

    windows: list[dict[str, Any]] = []
    tokens = [t for t in title_substring.strip().lower().split() if t]
    wnd_enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        h = wintypes.HWND(hwnd)
        if not u32.IsWindowVisible(h):
            return True
        title = _read_window_text(u32, int(hwnd or 0))
        if not title:
            return True
        lowered = title.lower()
        if not tokens or all(tok in lowered for tok in tokens):
            windows.append({"hwnd": int(hwnd), "title": title})
        return True

    ctypes.windll.user32.EnumWindows(wnd_enum_proc(_callback), 0)
    return windows


def focus_hwnd(hwnd: int) -> bool:
    """Restore if minimized and bring `hwnd` to foreground (with thread-attach fallback)."""
    u32 = _get_user32()
    if u32 is None or not hwnd:
        return False
    h = wintypes.HWND(int(hwnd))
    try:
        if u32.IsIconic(h):
            u32.ShowWindow(h, _SW_RESTORE)
        if bool(u32.SetForegroundWindow(h)):
            return True

        # Fallback if Windows foreground lock blocked background thread focus handoff
        fg = u32.GetForegroundWindow()
        k32 = _get_kernel32()
        if fg and k32 is not None and u32.IsWindow(h):
            cur_tid = int(k32.GetCurrentThreadId())
            fg_tid = int(u32.GetWindowThreadProcessId(fg, None))
            if fg_tid and cur_tid and fg_tid != cur_tid:
                attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                try:
                    u32.BringWindowToTop(h)
                    return bool(u32.SetForegroundWindow(h))
                finally:
                    if attached:
                        u32.AttachThreadInput(cur_tid, fg_tid, False)
        return False
    except Exception:
        return False


def focus_hwnd_and_settle(
    hwnd: int,
    *,
    settle_sec: float = 0.10,
    focus_fn: Callable[[int], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> bool:
    """Focus `hwnd`, pump `WM_NULL` so Chrome/Brave/Electron accept input, and settle."""
    focuser = focus_fn or focus_hwnd
    sleeper = sleep_fn or time.sleep
    ok = bool(focuser(int(hwnd)))
    u32 = _get_user32()
    if u32 is not None and hwnd and u32.IsWindow(wintypes.HWND(int(hwnd))):
        try:
            u32.SendMessageW(wintypes.HWND(int(hwnd)), _WM_NULL, 0, 0)
        except Exception:
            pass
    if settle_sec > 0:
        sleeper(settle_sec)
    return ok


def focus_window(title_substring: str) -> bool:
    """Focus the first visible top-level window matching `title_substring`."""
    matches = find_windows(title_substring)
    if not matches:
        return False
    return focus_hwnd(int(matches[0]["hwnd"]))


def send_key_combo(*vks: int) -> None:
    """Send simultaneous keychord (hardware scan codes populated) via Win32 `SendInput`."""
    u32 = _get_user32()
    if u32 is None or not vks:
        return

    layout = u32.GetKeyboardLayout(0)

    def _build_event(vk: int, *, keyup: bool) -> _INPUT:
        scan = int(u32.MapVirtualKeyExW(int(vk), _MAPVK_VK_TO_VSC, layout)) & 0xFFFF
        flags = _KEYEVENTF_KEYUP if keyup else 0
        if int(vk) in _EXTENDED_VKS:
            flags |= _KEYEVENTF_EXTENDEDKEY
        return _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(
                ki=_KEYBDINPUT(wVk=int(vk), wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )

    events = [_build_event(vk, keyup=False) for vk in vks]
    events.extend(_build_event(vk, keyup=True) for vk in reversed(vks))
    arr = (_INPUT * len(events))(*events)
    u32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(_INPUT))


def send_ctrl_w() -> None:
    """Send Ctrl+W keychord via Win32 `SendInput` to close the focused browser tab."""
    send_key_combo(VK_CONTROL, VK_W)


def safe_clipboard_get(get_fn: Callable[[], str] | None = None) -> str:
    """Safely read current Unicode text from the clipboard (empty string if unavailable)."""
    getter = get_fn or pyperclip.paste
    try:
        value = getter()
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def safe_clipboard_set(text: str, set_fn: Callable[[str], None] | None = None) -> bool:
    """Safely write text to the clipboard."""
    setter = set_fn or pyperclip.copy
    try:
        setter(text)
        return True
    except Exception:
        return False


def _normalize_browser_filter(preferred_browser: str) -> str:
    cleaned = " ".join((preferred_browser or "").strip().lower().split())
    if not cleaned:
        return ""
    return _BROWSER_ALIASES.get(cleaned, "")


def get_window_process_name(hwnd: int) -> str:
    """Return lowercased process image name (e.g. `'brave.exe'`) owning `hwnd`."""
    u32 = _get_user32()
    if u32 is None or not hwnd:
        return ""
    try:
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        if not pid.value:
            return ""
        return psutil.Process(int(pid.value)).name().lower()
    except (psutil.Error, OSError, ValueError):
        return ""


def find_active_browser_window(
    preferred_browser: str = "",
    *,
    get_last_fn: Callable[[], tuple[int, str]] | None = None,
    find_windows_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    get_proc_name_fn: Callable[[int], str] | None = None,
) -> tuple[int, str, str] | None:
    """Find already-running visible browser window `(hwnd, title, canonical_browser)`."""
    if preferred_browser.strip() and not _normalize_browser_filter(preferred_browser):
        return None
    canonical_pref = _normalize_browser_filter(preferred_browser)
    if canonical_pref:
        target_exes = {_BROWSER_PROCESS_MAP[canonical_pref]}
    else:
        target_exes = set(_EXE_TO_BROWSER)

    last_getter = get_last_fn or get_last_external_window
    finder = find_windows_fn or find_windows
    proc_getter = get_proc_name_fn or get_window_process_name
    u32 = _get_user32()

    # 1. Prefer last non-Vayu foreground window if it is the target browser and still visible
    last_hwnd, last_title = last_getter()
    if last_hwnd and last_hwnd > 0:
        is_alive_visible = True
        if get_last_fn is None and u32 is not None:
            h = wintypes.HWND(last_hwnd)
            is_alive_visible = bool(u32.IsWindow(h) and u32.IsWindowVisible(h))
        if is_alive_visible:
            proc_name = proc_getter(last_hwnd).strip().lower()
            if proc_name in target_exes:
                return (int(last_hwnd), last_title or proc_name, _EXE_TO_BROWSER[proc_name])

    # 2. Fall back to Z-ordered EnumWindows scan for any visible matching browser window
    for win in finder(""):
        hwnd = int(win.get("hwnd", 0) or 0)
        if hwnd <= 0:
            continue
        with _EXTERNAL_WIN_LOCK:
            if hwnd in _OWN_VAYU_HWNDS:
                continue
        proc_name = proc_getter(hwnd).strip().lower()
        if proc_name in target_exes:
            title = str(win.get("title") or proc_name)
            return (hwnd, title, _EXE_TO_BROWSER[proc_name])

    return None


def wait_for_external_click(
    timeout_sec: float = 15.0,
    ignore_hwnds: set[int] | None = None,
    *,
    get_key_state_fn: Callable[[int], int] | None = None,
    get_fg_fn: Callable[[], tuple[int, str]] | None = None,
    record_fn: Callable[[int, str], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[int, str] | None:
    """Poll `VK_LBUTTON` & `VK_ESCAPE` every 15ms (zero hooks/admin) until external click."""
    u32 = _get_user32()
    if get_key_state_fn is None and u32 is None:
        return None

    key_state = get_key_state_fn or (lambda vk: int(u32.GetAsyncKeyState(int(vk))))  # type: ignore[union-attr]
    fg_getter = get_fg_fn or get_foreground_window_info
    sleeper = sleep_fn or time.sleep

    with _EXTERNAL_WIN_LOCK:
        ignored = set(_OWN_VAYU_HWNDS)
    if ignore_hwnds:
        ignored.update(int(h) for h in ignore_hwnds if h)

    def _record(hwnd: int, title: str) -> bool:
        if record_fn is not None:
            return record_fn(hwnd, title)
        return record_last_external_window(hwnd, title)

    def _is_down(vk: int) -> bool:
        return bool(int(key_state(vk)) & 0x8000)

    max_wait = max(0.1, float(timeout_sec))
    poll_step = 0.015
    deadline = time.monotonic() + max_wait
    virtual_elapsed = 0.0

    def _tick(step: float = poll_step) -> bool:
        nonlocal virtual_elapsed
        if time.monotonic() >= deadline or virtual_elapsed >= max_wait:
            return False
        sleeper(step)
        virtual_elapsed += step
        return True

    # Wait until any initiating mouse click is released first
    while _is_down(VK_LBUTTON):
        if _is_down(VK_ESCAPE):
            return None
        if not _tick():
            return None

    was_down = False
    while True:
        if _is_down(VK_ESCAPE):
            return None

        down_now = _is_down(VK_LBUTTON)
        if down_now and not was_down:
            while _is_down(VK_LBUTTON):
                if _is_down(VK_ESCAPE):
                    return None
                if not _tick():
                    return None

            sleeper(0.10)
            virtual_elapsed += 0.10
            fg_hwnd, fg_title = fg_getter()
            if fg_hwnd > 0 and fg_hwnd not in ignored and _record(fg_hwnd, fg_title):
                return (int(fg_hwnd), fg_title)
            was_down = False
            if time.monotonic() >= deadline or virtual_elapsed >= max_wait:
                return None
            continue

        was_down = down_now
        if not _tick():
            return None


def _open_url_with_browser_shortcut(
    hwnd: int,
    url: str,
    *,
    shortcut_vk: int,
    after_shortcut_sleep: float,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> bool:
    """Focus `hwnd`, copy `url`, press `Ctrl+<shortcut_vk>`, paste, and press `Enter`."""
    if not hwnd or not url.strip():
        return False

    sender = send_combo_fn or send_key_combo
    sleeper = sleep_fn or time.sleep
    focuser = focus_fn or (lambda h: focus_hwnd_and_settle(h, settle_sec=0.05, sleep_fn=sleeper))

    focuser(int(hwnd))
    prev_clipboard = safe_clipboard_get(clipboard_get_fn)
    try:
        if not safe_clipboard_set(url, clipboard_set_fn):
            return False
        sender(VK_CONTROL, shortcut_vk)
        sleeper(after_shortcut_sleep)
        sender(VK_CONTROL, VK_V)
        sleeper(0.05)
        sender(VK_RETURN)
        sleeper(0.06)
        return True
    finally:
        safe_clipboard_set(prev_clipboard, clipboard_set_fn)


def open_url_in_existing_browser_tab(
    hwnd: int,
    url: str,
    *,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> bool:
    """Focus `hwnd` and open `url` inside a new tab (`Ctrl+T` -> `Ctrl+V` -> `Enter`)."""
    return _open_url_with_browser_shortcut(
        hwnd,
        url,
        shortcut_vk=VK_T,
        after_shortcut_sleep=0.10,
        focus_fn=focus_fn,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )


def open_url_in_same_browser_tab(
    hwnd: int,
    url: str,
    *,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> bool:
    """Focus `hwnd` and navigate the current tab via `Ctrl+L` -> `Ctrl+V` -> `Enter`."""
    return _open_url_with_browser_shortcut(
        hwnd,
        url,
        shortcut_vk=VK_L,
        after_shortcut_sleep=0.08,
        focus_fn=focus_fn,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )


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
        for w in browser_windows:
            title_low = str(w.get("title", "")).lower()
            if all(tok in title_low for tok in tokens):
                matched_win = w
                break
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
