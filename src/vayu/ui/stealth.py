"""Maximum Safe User-Mode (Ring-3) Windows 11 stealth helpers using strictly `ctypes`.

Zero kernel drivers, zero admin rights, Secure Boot / HVCI completely untouched.
Includes the Windows 11 PySide6/Qt6 `Error 8` (`ERROR_NOT_ENOUGH_MEMORY`) fix when
combining `Qt.WA_TranslucentBackground` with `SetWindowDisplayAffinity(0x11)`.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
from dataclasses import dataclass
from typing import Any

# Display affinity constants
WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011
ERROR_NOT_ENOUGH_MEMORY = 8

# Extended window styles (`GWL_EXSTYLE`)
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002

# `SetWindowPos` / `ShowWindow` / `WM_MOUSEACTIVATE` constants
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SW_SHOWNOACTIVATE = 4
WM_MOUSEACTIVATE = 0x0021
MA_ACTIVATE = 1
MA_ACTIVATEANDEAT = 2
MA_NOACTIVATE = 3
MA_NOACTIVATEANDEAT = 4

# DWM rounded corner constants (Windows 11)
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

_CACHED_USER32: Any | None = None
_CACHED_DWMAPI: Any | None = None


@dataclass(frozen=True)
class StealthResult:
    """Outcome and Win32 verification status for capture-exclusion attempts."""

    applied: bool
    affinity: int = 0
    last_error: int = 0
    fallback_needed: bool = False


def is_stealth_supported(
    *,
    platform: str | None = None,
    qt_platform: str | None = None,
) -> bool:
    """Return True on real Windows desktop sessions (no-op cleanly on Linux/macOS/offscreen)."""
    plat = platform if platform is not None else sys.platform
    qpa = (
        qt_platform if qt_platform is not None else os.environ.get("QT_QPA_PLATFORM", "")
    ).strip().lower()
    return plat == "win32" and qpa != "offscreen"


def _get_user32(override: Any | None = None) -> Any | None:
    if override is not None:
        return override
    if sys.platform != "win32":
        return None
    global _CACHED_USER32
    if _CACHED_USER32 is None:
        lib = ctypes.WinDLL("user32", use_last_error=True)
        lib.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        lib.SetWindowDisplayAffinity.restype = wintypes.BOOL
        lib.GetWindowDisplayAffinity.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        lib.GetWindowDisplayAffinity.restype = wintypes.BOOL
        if hasattr(lib, "GetWindowLongPtrW"):
            lib.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            lib.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            lib.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            lib.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        lib.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        lib.GetWindowLongW.restype = ctypes.c_long
        lib.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        lib.SetWindowLongW.restype = ctypes.c_long
        lib.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.COLORREF,
            ctypes.c_ubyte,
            wintypes.DWORD,
        ]
        lib.SetLayeredWindowAttributes.restype = wintypes.BOOL
        lib.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        lib.SetWindowPos.restype = wintypes.BOOL
        lib.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        lib.ShowWindow.restype = wintypes.BOOL
        _CACHED_USER32 = lib
    return _CACHED_USER32


def _get_dwmapi(override: Any | None = None) -> Any | None:
    if override is not None:
        return override
    if sys.platform != "win32":
        return None
    global _CACHED_DWMAPI
    if _CACHED_DWMAPI is None:
        try:
            lib = ctypes.WinDLL("dwmapi", use_last_error=True)
            lib.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            lib.DwmSetWindowAttribute.restype = ctypes.c_long
            _CACHED_DWMAPI = lib
        except OSError:
            return None
    return _CACHED_DWMAPI


def _get_long_ptr(u32: Any, hwnd: int, index: int) -> int:
    fn = getattr(u32, "GetWindowLongPtrW", None) or getattr(u32, "GetWindowLongW")
    return int(fn(wintypes.HWND(hwnd), index))


def _set_long_ptr(u32: Any, hwnd: int, index: int, value: int) -> int:
    fn = getattr(u32, "SetWindowLongPtrW", None) or getattr(u32, "SetWindowLongW")
    return int(fn(wintypes.HWND(hwnd), index, value))


def apply_capture_exclusion(
    hwnd: int,
    exclude: bool = True,
    *,
    user32: Any | None = None,
    force_run: bool = False,
) -> StealthResult:
    """Apply and verify Win32 `WDA_EXCLUDEFROMCAPTURE` (`0x11`) on `hwnd`."""
    if not hwnd or (user32 is None and not force_run and not is_stealth_supported()):
        return StealthResult(applied=False, affinity=0, last_error=0, fallback_needed=False)

    u32 = _get_user32(user32)
    if u32 is None:
        return StealthResult(applied=False, affinity=0, last_error=0, fallback_needed=False)

    target_affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
    ctypes.set_last_error(0)
    ok = bool(u32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(target_affinity)))
    err = int(ctypes.get_last_error())
    if not ok:
        if err == 0:
            err = int(getattr(u32, "mock_last_error", 0))
        return StealthResult(
            applied=False,
            affinity=0,
            last_error=err,
            fallback_needed=(exclude and err == ERROR_NOT_ENOUGH_MEMORY),
        )

    actual = wintypes.DWORD(0)
    ctypes.set_last_error(0)
    get_ok = bool(u32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(actual)))
    verified_affinity = int(actual.value) if get_ok else 0
    if exclude:
        applied = verified_affinity == WDA_EXCLUDEFROMCAPTURE
    else:
        applied = get_ok and verified_affinity == WDA_NONE

    verify_err = 0 if applied else int(ctypes.get_last_error())
    return StealthResult(
        applied=applied,
        affinity=verified_affinity,
        last_error=verify_err,
        fallback_needed=False,
    )


def apply_stealth_window_styles(
    hwnd: int,
    *,
    click_through: bool = False,
    no_activate: bool = False,
    owner_hwnd: int = 0,
    user32: Any | None = None,
    force_run: bool = False,
) -> int:
    """Apply 64-bit safe `WS_EX_TOOLWINDOW` + optional click-through & no-activate styles."""
    if not hwnd or (user32 is None and not force_run and not is_stealth_supported()):
        return 0

    u32 = _get_user32(user32)
    if u32 is None:
        return 0

    current_style = _get_long_ptr(u32, hwnd, GWL_EXSTYLE)
    new_style = (current_style | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED) & ~WS_EX_APPWINDOW
    if click_through:
        new_style |= WS_EX_TRANSPARENT
    else:
        new_style &= ~WS_EX_TRANSPARENT

    if no_activate:
        new_style |= WS_EX_NOACTIVATE
    else:
        new_style &= ~WS_EX_NOACTIVATE

    _set_long_ptr(u32, hwnd, GWL_EXSTYLE, new_style)
    if owner_hwnd:
        _set_long_ptr(u32, hwnd, GWLP_HWNDPARENT, int(owner_hwnd))

    u32.SetWindowPos(
        wintypes.HWND(hwnd),
        wintypes.HWND(HWND_TOPMOST),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    return new_style


def enforce_topmost(
    hwnd: int,
    no_activate: bool = True,
    *,
    user32: Any | None = None,
    force_run: bool = False,
) -> bool:
    """Reinforce `HWND_TOPMOST` Z-order above maximized windows without stealing focus."""
    if not hwnd or (user32 is None and not force_run and not is_stealth_supported()):
        return False

    u32 = _get_user32(user32)
    if u32 is None:
        return False

    flags = SWP_NOMOVE | SWP_NOSIZE | (SWP_NOACTIVATE if no_activate else 0)
    return bool(
        u32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            flags,
        )
    )


def show_window_no_activate(
    hwnd: int,
    *,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    user32: Any | None = None,
    force_run: bool = False,
) -> bool:
    """Show `hwnd` cleanly with `SW_SHOWNOACTIVATE` + `HWND_TOPMOST` and zero focus transfer."""
    if not hwnd or (user32 is None and not force_run and not is_stealth_supported()):
        return False

    u32 = _get_user32(user32)
    if u32 is None:
        return False

    if hasattr(u32, "ShowWindow"):
        u32.ShowWindow(wintypes.HWND(hwnd), SW_SHOWNOACTIVATE)

    if None not in (x, y, width, height):
        return bool(
            u32.SetWindowPos(
                wintypes.HWND(hwnd),
                wintypes.HWND(HWND_TOPMOST),
                int(x),  # type: ignore[arg-type]
                int(y),  # type: ignore[arg-type]
                int(width),  # type: ignore[arg-type]
                int(height),  # type: ignore[arg-type]
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        )

    return bool(
        u32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
    )


def enable_compatible_rounded_layered_style(
    widget: Any,
    opacity: float = 0.96,
    *,
    user32: Any | None = None,
    dwmapi: Any | None = None,
    force_run: bool = False,
) -> StealthResult:
    """Fix PySide6 `Error 8`: swap `WA_TranslucentBackground` for DWM rounded + layered alpha."""
    if widget is None:
        return StealthResult(applied=False)

    if hasattr(widget, "setAttribute"):
        try:
            from PySide6.QtCore import Qt

            widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        except Exception:
            pass
    if hasattr(widget, "setProperty"):
        try:
            widget.setProperty("opaque_fallback", "true")
            style_fn = getattr(widget, "style", None)
            if callable(style_fn):
                st = style_fn()
                st.unpolish(widget)
                st.polish(widget)
        except Exception:
            pass

    clamped_opacity = max(0.25, min(1.0, float(opacity)))
    if hasattr(widget, "setWindowOpacity"):
        try:
            widget.setWindowOpacity(clamped_opacity)
        except Exception:
            pass

    hwnd = int(widget.winId()) if hasattr(widget, "winId") else 0
    if not hwnd or (user32 is None and dwmapi is None and not force_run and not is_stealth_supported()):
        return StealthResult(applied=False, affinity=0, last_error=0, fallback_needed=False)

    u32 = _get_user32(user32)
    dwm = _get_dwmapi(dwmapi)
    if u32 is not None:
        cur = _get_long_ptr(u32, hwnd, GWL_EXSTYLE)
        _set_long_ptr(u32, hwnd, GWL_EXSTYLE, (cur | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST) & ~WS_EX_APPWINDOW)
        alpha = max(0, min(255, int(round(clamped_opacity * 255))))
        u32.SetLayeredWindowAttributes(wintypes.HWND(hwnd), 0, ctypes.c_ubyte(alpha), wintypes.DWORD(LWA_ALPHA))

    if dwm is not None:
        pref = ctypes.c_int(DWMWCP_ROUND)
        dwm.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(pref),
            wintypes.DWORD(ctypes.sizeof(pref)),
        )

    return apply_capture_exclusion(hwnd, exclude=True, user32=u32, force_run=force_run)


def apply_stealth_to_widget(
    widget: Any,
    *,
    exclude_capture: bool = True,
    click_through: bool = False,
    no_activate: bool = False,
    opacity: float = 0.96,
    user32: Any | None = None,
    dwmapi: Any | None = None,
    force_run: bool = False,
) -> StealthResult:
    """Apply full Ring-3 stealth styles and verified capture exclusion (with Error-8 recovery)."""
    hwnd = int(widget.winId()) if hasattr(widget, "winId") else 0
    if not hwnd:
        return StealthResult(applied=False)

    apply_stealth_window_styles(
        hwnd,
        click_through=click_through,
        no_activate=no_activate,
        user32=user32,
        force_run=force_run,
    )
    enforce_topmost(hwnd, no_activate=True, user32=user32, force_run=force_run)

    if not exclude_capture:
        apply_capture_exclusion(hwnd, exclude=False, user32=user32, force_run=force_run)
        return StealthResult(applied=False, affinity=WDA_NONE)

    res = apply_capture_exclusion(hwnd, exclude=True, user32=user32, force_run=force_run)
    if res.fallback_needed:
        res = enable_compatible_rounded_layered_style(
            widget,
            opacity=opacity,
            user32=user32,
            dwmapi=dwmapi,
            force_run=force_run,
        )
        # Re-apply extended styles after potential HWND attribute change
        hwnd = int(widget.winId()) if hasattr(widget, "winId") else hwnd
        apply_stealth_window_styles(
            hwnd,
            click_through=click_through,
            no_activate=no_activate,
            user32=user32,
            force_run=force_run,
        )
    return res
