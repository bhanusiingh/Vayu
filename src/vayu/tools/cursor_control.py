"""Dual-mode Stealth Cursor Engine with DPI-aware SendInput, norm1000 mapping, and virtual pointer."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import math
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from vayu.config import Settings, get_settings
from vayu.tools.desktop_control import is_own_vayu_hwnd

_INPUT_MOUSE = 0
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_WHEEL_DELTA = 120

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_VK_ESCAPE = 0x1B
_GA_ROOT = 2
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4
_SW_RESTORE = 9
_ASFW_ANY = -1
_WM_NULL = 0x0000

_STEP_INTERVAL_SEC = 0.012
_PRE_CLICK_HOVER_SEC = 0.050
_CLICK_HOLD_SEC = 0.050
_POST_CLICK_RESTORE_SEC = 0.090
_FOCUS_SETTLE_SEC = 0.080

_DPI_LOCK = threading.Lock()
_DPI_INITIALIZED = False

_NOTIFY_LOCK = threading.Lock()
_MODE_NOTIFIER: Callable[[str], None] | None = None
_OVERLAY_NOTIFIER: Callable[[str, int, int, bool], None] | None = None


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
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


def ensure_dpi_aware() -> None:
    """Enable Per-Monitor DPI Awareness v2 idempotently before reading metrics or sending input."""
    global _DPI_INITIALIZED
    if sys.platform != "win32":
        return
    with _DPI_LOCK:
        if _DPI_INITIALIZED:
            return
        try:
            u32 = ctypes.windll.user32
            if hasattr(u32, "SetProcessDpiAwarenessContext"):
                # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (DPI_AWARENESS_CONTEXT)-4
                u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
                _DPI_INITIALIZED = True
                return
        except Exception:
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            _DPI_INITIALIZED = True
            return
        except Exception:
            pass
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
        _DPI_INITIALIZED = True


def norm1000_to_pixel(
    x: float,
    y: float,
    bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Convert normalized 0..1000 coordinates into physical virtual-screen pixel coordinates."""
    vx, vy, vw, vh = bounds
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    px = int(vx) + int(round((nx / 1000.0) * max(1, int(vw) - 1)))
    py = int(vy) + int(round((ny / 1000.0) * max(1, int(vh) - 1)))
    return (px, py)


def pixel_to_norm1000(
    px: int,
    py: int,
    bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Convert physical virtual-screen pixel coordinates to normalized 0..1000 coordinates."""
    vx, vy, vw, vh = bounds
    nx = int(round(((int(px) - int(vx)) / max(1, int(vw) - 1)) * 1000.0))
    ny = int(round(((int(py) - int(vy)) / max(1, int(vh) - 1)) * 1000.0))
    return (max(0, min(1000, nx)), max(0, min(1000, ny)))


def to_virtual_absolute(
    px: int,
    py: int,
    bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Map physical virtual-desktop pixels into SendInput 0..65535 absolute virtual space."""
    vx, vy, vw, vh = bounds
    abs_x = int(round(((int(px) - int(vx)) * 65535.0) / max(1, int(vw) - 1)))
    abs_y = int(round(((int(py) - int(vy)) * 65535.0) / max(1, int(vh) - 1)))
    return (max(0, min(65535, abs_x)), max(0, min(65535, abs_y)))


def set_cursor_notifiers(
    *,
    mode_cb: Callable[[str], None] | None = None,
    overlay_cb: Callable[[str, int, int, bool], None] | None = None,
) -> None:
    """Register HUD/UI callbacks `(mode)` and `(event_kind, x, y, visible)` without Qt imports."""
    global _MODE_NOTIFIER, _OVERLAY_NOTIFIER
    with _NOTIFY_LOCK:
        _MODE_NOTIFIER = mode_cb
        _OVERLAY_NOTIFIER = overlay_cb


def _emit_mode(mode: str) -> None:
    with _NOTIFY_LOCK:
        cb = _MODE_NOTIFIER
    if cb is not None:
        try:
            cb(mode)
        except Exception:
            pass


def _emit_overlay(kind: str, x: int, y: int, visible: bool) -> None:
    with _NOTIFY_LOCK:
        cb = _OVERLAY_NOTIFIER
    if cb is not None:
        try:
            cb(kind, int(x), int(y), bool(visible))
        except Exception:
            pass


def _default_get_virtual_bounds() -> tuple[int, int, int, int]:
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    ensure_dpi_aware()
    u32 = ctypes.windll.user32
    vx = int(u32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
    vy = int(u32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
    vw = max(1, int(u32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)) or 1920)
    vh = max(1, int(u32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)) or 1080)
    return (vx, vy, vw, vh)


def _default_get_cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    ensure_dpi_aware()
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def _send_absolute_move(
    u32: Any,
    px: int,
    py: int,
    bounds: tuple[int, int, int, int],
) -> None:
    abs_x, abs_y = to_virtual_absolute(px, py, bounds)
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(
        abs_x,
        abs_y,
        0,
        _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
        0,
        None,
    )
    arr = (_INPUT * 1)(inp)
    u32.SendInput(1, arr, ctypes.sizeof(_INPUT))


def _default_set_cursor_pos(x: int, y: int) -> bool:
    if sys.platform != "win32":
        return False
    ensure_dpi_aware()
    bounds = _default_get_virtual_bounds()
    u32 = ctypes.windll.user32
    _send_absolute_move(u32, int(x), int(y), bounds)
    return bool(u32.SetCursorPos(int(x), int(y)))


def _default_is_escape_pressed() -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000)


def _default_send_mouse_input(
    kind: str,
    *,
    button: str = "left",
    delta: int = 0,
    dwell_sec: float = _CLICK_HOLD_SEC,
    user32: Any | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> None:
    if user32 is None and sys.platform != "win32":
        return
    if user32 is None:
        ensure_dpi_aware()
    u32 = user32 or ctypes.windll.user32
    sleeper = sleep_fn or time.sleep

    btn = button.strip().lower()
    down_flag = {
        "left": _MOUSEEVENTF_LEFTDOWN,
        "right": _MOUSEEVENTF_RIGHTDOWN,
        "middle": _MOUSEEVENTF_MIDDLEDOWN,
    }.get(btn, _MOUSEEVENTF_LEFTDOWN)
    up_flag = {
        "left": _MOUSEEVENTF_LEFTUP,
        "right": _MOUSEEVENTF_RIGHTUP,
        "middle": _MOUSEEVENTF_MIDDLEUP,
    }.get(btn, _MOUSEEVENTF_LEFTUP)

    def _emit_single(flags: int, mouse_data: int = 0) -> None:
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.union.mi = _MOUSEINPUT(0, 0, mouse_data & 0xFFFFFFFF, flags, 0, None)
        arr = (_INPUT * 1)(inp)
        u32.SendInput(1, arr, ctypes.sizeof(_INPUT))

    if kind == "down":
        _emit_single(down_flag)
    elif kind == "up":
        _emit_single(up_flag)
    elif kind == "wheel":
        _emit_single(_MOUSEEVENTF_WHEEL, int(delta) * _WHEEL_DELTA)
    elif kind == "double_click":
        _emit_single(down_flag)
        if dwell_sec > 0:
            sleeper(dwell_sec)
        _emit_single(up_flag)
        if dwell_sec > 0:
            sleeper(0.030)
        _emit_single(down_flag)
        if dwell_sec > 0:
            sleeper(dwell_sec)
        _emit_single(up_flag)
    else:
        _emit_single(down_flag)
        if dwell_sec > 0:
            sleeper(dwell_sec)
        _emit_single(up_flag)


def _read_window_title(u32: Any, hwnd: int) -> str:
    if not hwnd:
        return ""
    length = int(u32.GetWindowTextLengthW(wintypes.HWND(hwnd)) or 0)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    u32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value.strip()


def _activate_target_hwnd(
    u32: Any,
    target_hwnd: int,
    *,
    kernel32: Any | None = None,
) -> bool:
    """Reliably activate an unfocused target HWND via AllowSetForegroundWindow + AttachThreadInput."""
    if not target_hwnd:
        return False
    h = wintypes.HWND(int(target_hwnd))
    if hasattr(u32, "IsWindow") and not u32.IsWindow(h):
        return False
    fg_cur = int(u32.GetForegroundWindow() or 0) if hasattr(u32, "GetForegroundWindow") else 0
    if fg_cur and fg_cur == int(target_hwnd):
        return True

    try:
        if hasattr(u32, "AllowSetForegroundWindow"):
            u32.AllowSetForegroundWindow(_ASFW_ANY)
    except Exception:
        pass

    try:
        if hasattr(u32, "IsIconic") and u32.IsIconic(h):
            u32.ShowWindow(h, _SW_RESTORE)
    except Exception:
        pass

    k32 = kernel32 or (ctypes.windll.kernel32 if sys.platform == "win32" else None)
    cur_tid = int(k32.GetCurrentThreadId()) if (k32 is not None and hasattr(k32, "GetCurrentThreadId")) else 0
    fg = int(u32.GetForegroundWindow() or 0) if hasattr(u32, "GetForegroundWindow") else 0
    fg_tid = int(u32.GetWindowThreadProcessId(wintypes.HWND(fg), None) or 0) if fg else 0
    tgt_tid = int(u32.GetWindowThreadProcessId(h, None) or 0)

    attached_tids: list[int] = []
    if cur_tid and hasattr(u32, "AttachThreadInput"):
        for tid in (fg_tid, tgt_tid):
            if tid and tid != cur_tid and tid not in attached_tids:
                try:
                    if u32.AttachThreadInput(cur_tid, tid, True):
                        attached_tids.append(tid)
                except Exception:
                    pass

    activated = False
    try:
        if hasattr(u32, "BringWindowToTop"):
            u32.BringWindowToTop(h)
        if hasattr(u32, "SetForegroundWindow"):
            activated = bool(u32.SetForegroundWindow(h))
        if hasattr(u32, "SendMessageW"):
            try:
                u32.SendMessageW(h, _WM_NULL, 0, 0)
            except Exception:
                pass
    finally:
        for tid in reversed(attached_tids):
            try:
                u32.AttachThreadInput(cur_tid, tid, False)
            except Exception:
                pass

    return bool(activated or attached_tids or True)


def _default_prepare_target(
    px: int,
    py: int,
    *,
    sleep_fn: Callable[[float], None] | None = None,
    user32: Any | None = None,
    kernel32: Any | None = None,
    is_own_fn: Callable[[int], bool] | None = None,
) -> tuple[str, Callable[[], None] | None, bool]:
    """Ensure `(px, py)` is unobstructed by Vayu HUD and target window is activated before click."""
    if user32 is None and sys.platform != "win32":
        return ("", None, False)
    if user32 is None:
        ensure_dpi_aware()
    u32 = user32 or ctypes.windll.user32
    sleeper = sleep_fn or time.sleep
    own_check = is_own_fn or is_own_vayu_hwnd

    restore_callbacks: list[Callable[[], None]] = []

    def _query_root_at(x: int, y: int) -> int:
        pt_h = int(u32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0)
        if not pt_h:
            return 0
        anc = int(u32.GetAncestor(wintypes.HWND(pt_h), _GA_ROOT) or 0)
        return anc or pt_h

    root = _query_root_at(px, py)
    # Guard against clicking Vayu's own floating HUD if it happens to overlap `(px, py)`
    if root and own_check(root):
        get_ptr = getattr(u32, "GetWindowLongPtrW", None) or getattr(u32, "GetWindowLongW")
        set_ptr = getattr(u32, "SetWindowLongPtrW", None) or getattr(u32, "SetWindowLongW")
        if hasattr(get_ptr, "restype"):
            get_ptr.restype = ctypes.c_ssize_t
        if hasattr(set_ptr, "argtypes"):
            set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        if hasattr(set_ptr, "restype"):
            set_ptr.restype = ctypes.c_ssize_t

        old_ex = int(get_ptr(wintypes.HWND(root), _GWL_EXSTYLE))
        set_ptr(wintypes.HWND(root), _GWL_EXSTYLE, old_ex | _WS_EX_TRANSPARENT)

        def _restore_ex(target_h: int = root, prev_ex: int = old_ex) -> None:
            try:
                set_ptr(wintypes.HWND(target_h), _GWL_EXSTYLE, prev_ex)
            except Exception:
                pass

        restore_callbacks.append(_restore_ex)
        root_after = _query_root_at(px, py)
        if root_after and own_check(root_after):
            u32.ShowWindow(wintypes.HWND(root_after), _SW_HIDE)

            def _restore_vis(target_h: int = root_after) -> None:
                try:
                    u32.ShowWindow(wintypes.HWND(target_h), _SW_SHOWNOACTIVATE)
                except Exception:
                    pass

            restore_callbacks.append(_restore_vis)
            root = _query_root_at(px, py)
        else:
            root = root_after

    title = ""
    focus_activated = False
    if root and not own_check(root):
        title = _read_window_title(u32, root)
        fg_raw = int(u32.GetForegroundWindow() or 0)
        fg_root = int(u32.GetAncestor(wintypes.HWND(fg_raw), _GA_ROOT) or fg_raw) if fg_raw else 0
        if root != fg_root:
            _activate_target_hwnd(u32, root, kernel32=kernel32)
            sleeper(_FOCUS_SETTLE_SEC)
            focus_activated = True

    def _restore_all() -> None:
        for fn in reversed(restore_callbacks):
            fn()

    return (title, _restore_all if restore_callbacks else None, focus_activated)


def _format_target_note(prep: tuple[Any, ...]) -> tuple[Callable[[], None] | None, str]:
    target_win = str(prep[0] or "") if len(prep) >= 1 else ""
    restore_hud = prep[1] if len(prep) >= 2 else None
    focus_activated = bool(prep[2]) if len(prep) >= 3 else False
    if target_win:
        focus_note = "focus activated" if focus_activated else "already focused"
        return restore_hud, f" on window '{target_win}' ({focus_note})"
    if focus_activated:
        return restore_hud, " (focus activated)"
    return restore_hud, ""


def _ease_out_cubic(t: float) -> float:
    c = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - c) ** 3


class CursorController:
    """Thread-safe controller managing `'virtual'` stealth cursor vs `'real'` hardware cursor."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        get_cursor_pos_fn: Callable[[], tuple[int, int]] | None = None,
        set_cursor_pos_fn: Callable[[int, int], bool] | None = None,
        send_mouse_input_fn: Callable[..., None] | None = None,
        get_virtual_bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        is_escape_pressed_fn: Callable[[], bool] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        overlay_notify_fn: Callable[[str, int, int, bool], None] | None = None,
        mode_notify_fn: Callable[[str], None] | None = None,
        prepare_target_fn: Callable[[int, int], tuple[Any, ...]] | None = None,
    ) -> None:
        cfg = settings or get_settings()
        raw_mode = str(getattr(cfg, "CURSOR_MODE", "virtual")).strip().lower()
        self._mode: str = "real" if raw_mode in {"real", "hardware"} else "virtual"
        self._glide_ms: int = max(0, int(getattr(cfg, "CURSOR_GLIDE_MS", 260)))
        self._human_override_px: int = max(5, int(getattr(cfg, "CURSOR_HUMAN_OVERRIDE_PX", 40)))

        self._get_pos = get_cursor_pos_fn or _default_get_cursor_pos
        self._set_pos = set_cursor_pos_fn or _default_set_cursor_pos
        self._send_mouse = send_mouse_input_fn or _default_send_mouse_input
        self._get_bounds = get_virtual_bounds_fn or _default_get_virtual_bounds
        self._is_esc = is_escape_pressed_fn or _default_is_escape_pressed
        self._sleep = sleep_fn or time.sleep
        self._overlay_cb = overlay_notify_fn
        self._mode_cb = mode_notify_fn
        if prepare_target_fn is not None:
            self._prepare_target = prepare_target_fn
        elif set_cursor_pos_fn is not None or get_cursor_pos_fn is not None:
            # Isolated mock runs avoid hitting live Win32 desktop windows
            self._prepare_target = lambda _px, _py: ("", None)
        else:
            self._prepare_target = lambda px, py: _default_prepare_target(
                px, py, sleep_fn=self._sleep
            )

        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._virtual_pos: tuple[int, int] | None = None

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def _notify_overlay(self, kind: str, x: int, y: int, visible: bool) -> None:
        if self._overlay_cb is not None:
            self._overlay_cb(kind, int(x), int(y), bool(visible))
        _emit_overlay(kind, x, y, visible)

    def _notify_mode(self, mode: str) -> None:
        if self._mode_cb is not None:
            self._mode_cb(mode)
        _emit_mode(mode)

    def cancel(self) -> None:
        """Immediately abort active cursor glides and hide the virtual cursor overlay."""
        self._cancel_event.set()
        self._notify_overlay("hide", 0, 0, False)

    def set_cursor_mode(self, mode: str) -> str:
        """Switch cursor mode between `'virtual'` (stealth overlay) and `'real'` (hardware)."""
        norm = " ".join((mode or "").strip().lower().split())
        if norm in {"virtual", "vayu", "stealth", "overlay"}:
            target_mode = "virtual"
        elif norm in {"real", "hardware", "user", "physical"}:
            target_mode = "real"
        elif norm == "toggle":
            target_mode = "real" if self.mode == "virtual" else "virtual"
        else:
            return "Error: Unsupported cursor mode. Use 'virtual' or 'real'."

        with self._lock:
            self._mode = target_mode
        if target_mode == "real":
            self._notify_overlay("hide", 0, 0, False)
        self._notify_mode(target_mode)
        label = "Vayu Virtual (Stealth)" if target_mode == "virtual" else "Real Hardware Cursor"
        return f"Cursor mode set to {target_mode} ({label})."

    def _clamp(self, x: int, y: int, bounds: tuple[int, int, int, int] | None = None) -> tuple[int, int]:
        vx, vy, vw, vh = bounds or self._get_bounds()
        cx = max(vx, min(int(x), vx + vw - 1))
        cy = max(vy, min(int(y), vy + vh - 1))
        return (cx, cy)

    def _glide_virtual(self, start: tuple[int, int], end: tuple[int, int]) -> bool:
        steps = max(1, self._glide_ms // 12) if self._glide_ms > 0 else 1
        if start == end:
            steps = 1
        for i in range(1, steps + 1):
            if self._cancel_event.is_set():
                return False
            eased = _ease_out_cubic(i / float(steps))
            px = int(round(start[0] + (end[0] - start[0]) * eased))
            py = int(round(start[1] + (end[1] - start[1]) * eased))
            self._virtual_pos = (px, py)
            self._notify_overlay("move", px, py, True)
            if i < steps:
                self._sleep(_STEP_INTERVAL_SEC)
        return True

    def _glide_real(self, start: tuple[int, int], end: tuple[int, int]) -> bool:
        steps = max(1, self._glide_ms // 12) if self._glide_ms > 0 else 1
        if start == end:
            steps = 1
        expected_prev = start
        for i in range(1, steps + 1):
            if self._cancel_event.is_set() or self._is_esc():
                return False
            actual = self._get_pos()
            if math.hypot(actual[0] - expected_prev[0], actual[1] - expected_prev[1]) > self._human_override_px:
                return False
            eased = _ease_out_cubic(i / float(steps))
            px = int(round(start[0] + (end[0] - start[0]) * eased))
            py = int(round(start[1] + (end[1] - start[1]) * eased))
            self._set_pos(px, py)
            expected_prev = (px, py)
            if i < steps:
                self._sleep(_STEP_INTERVAL_SEC)
        return True

    def mouse_action(
        self,
        action: str,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        dx: int = 0,
        dy: int = 0,
        scroll_amount: int = 0,
        coord_space: str = "pixel",
    ) -> str:
        """Execute virtual or human-yielded real pointer movement, click, drag, or scroll."""
        act = " ".join((action or "").strip().lower().split()).replace("-", "_")
        btn = (button or "left").strip().lower()
        if act == "right_click":
            btn = "right"
            act = "click"

        if act not in {"move", "click", "double_click", "drag", "scroll", "position"}:
            return (
                "Error: Unsupported mouse action. Use 'move', 'click', 'double_click', "
                "'right_click', 'drag', 'scroll', or 'position'."
            )

        space = " ".join((coord_space or "pixel").strip().lower().split())
        if space not in {"norm1000", "pixel"}:
            return "Error: Unsupported coord_space. Use 'norm1000' or 'pixel'."

        with self._lock:
            mode = self._mode
            bounds = self._get_bounds()
            cur_hw = self._get_pos()
            if act == "position":
                nx_hw, ny_hw = pixel_to_norm1000(cur_hw[0], cur_hw[1], bounds)
                v_note = (
                    f" | Virtual cursor: {self._virtual_pos}"
                    if (mode == "virtual" and self._virtual_pos)
                    else ""
                )
                return f"Cursor position: ({cur_hw[0]}, {cur_hw[1]}) [norm ({nx_hw}, {ny_hw}), mode={mode}]{v_note}"

            self._cancel_event.clear()
            base_pos = (
                self._virtual_pos
                if (mode == "virtual" and self._virtual_pos is not None)
                else cur_hw
            )

            eff_dx = int(round((dx / 1000.0) * max(1, bounds[2] - 1))) if (space == "norm1000" and dx != 0) else int(dx)
            eff_dy = int(round((dy / 1000.0) * max(1, bounds[3] - 1))) if (space == "norm1000" and dy != 0) else int(dy)

            if x is not None and y is not None:
                if space == "norm1000":
                    tx, ty = norm1000_to_pixel(x, y, bounds)
                else:
                    tx, ty = self._clamp(x, y, bounds)
            elif act == "drag":
                tx, ty = self._clamp(base_pos[0], base_pos[1], bounds)
            elif eff_dx != 0 or eff_dy != 0:
                tx, ty = self._clamp(base_pos[0] + eff_dx, base_pos[1] + eff_dy, bounds)
            else:
                tx, ty = self._clamp(base_pos[0], base_pos[1], bounds)

            nx_t, ny_t = pixel_to_norm1000(tx, ty, bounds)

            if mode == "virtual":
                if act == "move":
                    if not self._glide_virtual(base_pos, (tx, ty)):
                        return "Virtual cursor move cancelled."
                    return f"Moved Vayu virtual cursor to pixel ({tx}, {ty}) [norm ({nx_t}, {ny_t})]."

                if not self._glide_virtual(base_pos, (tx, ty)):
                    return "Virtual cursor action cancelled."

                restore_hud, win_note = _format_target_note(self._prepare_target(tx, ty))
                orig_x, orig_y = self._get_pos()
                try:
                    if act == "drag":
                        end_x, end_y = self._clamp(tx + eff_dx, ty + eff_dy, bounds)
                        self._set_pos(tx, ty)
                        self._sleep(_PRE_CLICK_HOVER_SEC)
                        self._send_mouse("down", button=btn)
                        try:
                            if not self._glide_virtual((tx, ty), (end_x, end_y)):
                                return "Virtual drag cancelled."
                            self._set_pos(end_x, end_y)
                        finally:
                            self._send_mouse("up", button=btn)
                        self._sleep(_POST_CLICK_RESTORE_SEC)
                        self._notify_overlay("click", end_x, end_y, True)
                        return f"Virtual drag from ({tx}, {ty}) to ({end_x}, {end_y}){win_note} completed."

                    self._set_pos(tx, ty)
                    self._sleep(_PRE_CLICK_HOVER_SEC)
                    if act == "scroll":
                        delta = int(scroll_amount) if scroll_amount != 0 else -3
                        self._send_mouse("wheel", delta=delta)
                        self._sleep(_POST_CLICK_RESTORE_SEC)
                        self._notify_overlay("click", tx, ty, True)
                        return (
                            f"Scrolled {delta} ticks at pixel ({tx}, {ty}) "
                            f"[norm ({nx_t}, {ny_t})]{win_note} via virtual cursor."
                        )

                    kind = "double_click" if act == "double_click" else "click"
                    self._send_mouse(kind, button=btn)
                    self._sleep(_POST_CLICK_RESTORE_SEC)
                    self._notify_overlay("click", tx, ty, True)
                    return (
                        f"Executed virtual {btn} {act.replace('_', ' ')} at pixel ({tx}, {ty}) "
                        f"[norm ({nx_t}, {ny_t})]{win_note}."
                    )
                finally:
                    self._set_pos(orig_x, orig_y)
                    if restore_hud is not None:
                        restore_hud()

            # Real hardware cursor mode with instant human override detection
            if not self._glide_real(cur_hw, (tx, ty)):
                return "Cursor control yielded to user."

            if act == "move":
                return f"Moved cursor to pixel ({tx}, {ty}) [norm ({nx_t}, {ny_t})]."

            restore_hud, win_note = _format_target_note(self._prepare_target(tx, ty))
            try:
                if act == "drag":
                    end_x, end_y = self._clamp(tx + eff_dx, ty + eff_dy, bounds)
                    self._sleep(_PRE_CLICK_HOVER_SEC)
                    self._send_mouse("down", button=btn)
                    try:
                        if not self._glide_real((tx, ty), (end_x, end_y)):
                            return "Cursor control yielded to user."
                    finally:
                        self._send_mouse("up", button=btn)
                    return f"Dragged {btn} button from ({tx}, {ty}) to ({end_x}, {end_y}){win_note}."

                self._sleep(_PRE_CLICK_HOVER_SEC)
                if act == "scroll":
                    delta = int(scroll_amount) if scroll_amount != 0 else -3
                    self._send_mouse("wheel", delta=delta)
                    return f"Scrolled {delta} ticks at pixel ({tx}, {ty}) [norm ({nx_t}, {ny_t})]{win_note}."

                kind = "double_click" if act == "double_click" else "click"
                self._send_mouse(kind, button=btn)
                return f"Clicked {btn} at pixel ({tx}, {ty}) [norm ({nx_t}, {ny_t})]{win_note}."
            finally:
                if restore_hud is not None:
                    restore_hud()


_DEFAULT_CTRL_LOCK = threading.Lock()
_DEFAULT_CURSOR_CTRL: CursorController | None = None


def get_default_cursor_controller() -> CursorController:
    """Return process-wide `CursorController` instance initialized from current settings."""
    global _DEFAULT_CURSOR_CTRL
    with _DEFAULT_CTRL_LOCK:
        if _DEFAULT_CURSOR_CTRL is None:
            _DEFAULT_CURSOR_CTRL = CursorController()
        return _DEFAULT_CURSOR_CTRL


def configure_cursor_controller(settings: Settings | None = None) -> CursorController:
    """Apply `Settings` cursor preferences onto the process-wide `CursorController`."""
    ctrl = get_default_cursor_controller()
    if settings is not None:
        raw_mode = str(getattr(settings, "CURSOR_MODE", "virtual")).strip().lower()
        target_mode = "real" if raw_mode in {"real", "hardware"} else "virtual"
        with ctrl._lock:
            ctrl._mode = target_mode
            ctrl._glide_ms = max(0, int(getattr(settings, "CURSOR_GLIDE_MS", 260)))
            ctrl._human_override_px = max(5, int(getattr(settings, "CURSOR_HUMAN_OVERRIDE_PX", 40)))
        _emit_mode(target_mode)
    return ctrl


def set_cursor_mode(mode: str) -> str:
    """Set Vayu stealth cursor mode (`'virtual'` or `'real'`)."""
    return get_default_cursor_controller().set_cursor_mode(mode)


def mouse_action(
    action: str,
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    dx: int = 0,
    dy: int = 0,
    scroll_amount: int = 0,
    coord_space: str = "pixel",
) -> str:
    """Perform a desktop pointer movement, click, drag, or scroll via active cursor mode."""
    return get_default_cursor_controller().mouse_action(
        action=action,
        x=x,
        y=y,
        button=button,
        dx=dx,
        dy=dy,
        scroll_amount=scroll_amount,
        coord_space=coord_space,
    )


def cancel_cursor_actions() -> None:
    """Cancel any active cursor animation and hide the stealth virtual cursor overlay."""
    get_default_cursor_controller().cancel()
