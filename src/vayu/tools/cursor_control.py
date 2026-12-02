"""Dual-mode Stealth Cursor Engine (virtual overlay + instant restore vs guarded real control)."""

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

_INPUT_MOUSE = 0
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_WHEEL_DELTA = 120

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_VK_ESCAPE = 0x1B
_STEP_INTERVAL_SEC = 0.012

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
    u32 = ctypes.windll.user32
    vx = int(u32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
    vy = int(u32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
    vw = max(1, int(u32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)) or 1920)
    vh = max(1, int(u32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)) or 1080)
    return (vx, vy, vw, vh)


def _default_get_cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def _default_set_cursor_pos(x: int, y: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.SetCursorPos(int(x), int(y)))


def _default_is_escape_pressed() -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000)


def _default_send_mouse_input(kind: str, *, button: str = "left", delta: int = 0) -> None:
    if sys.platform != "win32":
        return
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

    u32 = ctypes.windll.user32
    events: list[_INPUT] = []

    def _append(flags: int, mouse_data: int = 0) -> None:
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.union.mi = _MOUSEINPUT(0, 0, mouse_data & 0xFFFFFFFF, flags, 0, None)
        events.append(inp)

    if kind == "down":
        _append(down_flag)
    elif kind == "up":
        _append(up_flag)
    elif kind == "wheel":
        _append(_MOUSEEVENTF_WHEEL, int(delta) * _WHEEL_DELTA)
    elif kind == "double_click":
        _append(down_flag)
        _append(up_flag)
        _append(down_flag)
        _append(up_flag)
    else:
        _append(down_flag)
        _append(up_flag)

    if events:
        arr = (_INPUT * len(events))(*events)
        u32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))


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

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        vx, vy, vw, vh = self._get_bounds()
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

        with self._lock:
            mode = self._mode
            cur_hw = self._get_pos()
            if act == "position":
                v_note = f" | Virtual cursor: {self._virtual_pos}" if (mode == "virtual" and self._virtual_pos) else ""
                return f"Cursor position: ({cur_hw[0]}, {cur_hw[1]}) [mode={mode}]{v_note}"

            self._cancel_event.clear()
            base_pos = self._virtual_pos if (mode == "virtual" and self._virtual_pos is not None) else cur_hw

            if x is not None and y is not None:
                tx, ty = self._clamp(x, y)
            elif act == "drag":
                tx, ty = self._clamp(base_pos[0], base_pos[1])
            elif dx != 0 or dy != 0:
                tx, ty = self._clamp(base_pos[0] + int(dx), base_pos[1] + int(dy))
            else:
                tx, ty = self._clamp(base_pos[0], base_pos[1])

            if mode == "virtual":
                if act == "move":
                    if not self._glide_virtual(base_pos, (tx, ty)):
                        return "Virtual cursor move cancelled."
                    return f"Moved Vayu virtual cursor to ({tx}, {ty})."

                if not self._glide_virtual(base_pos, (tx, ty)):
                    return "Virtual cursor action cancelled."

                orig_x, orig_y = self._get_pos()
                try:
                    if act == "drag":
                        end_x, end_y = self._clamp(tx + int(dx), ty + int(dy))
                        self._set_pos(tx, ty)
                        self._send_mouse("down", button=btn)
                        try:
                            if not self._glide_virtual((tx, ty), (end_x, end_y)):
                                return "Virtual drag cancelled."
                            self._set_pos(end_x, end_y)
                        finally:
                            self._send_mouse("up", button=btn)
                        self._notify_overlay("click", end_x, end_y, True)
                        return f"Virtual drag from ({tx}, {ty}) to ({end_x}, {end_y}) completed."

                    self._set_pos(tx, ty)
                    if act == "scroll":
                        delta = int(scroll_amount) if scroll_amount != 0 else -3
                        self._send_mouse("wheel", delta=delta)
                        self._notify_overlay("click", tx, ty, True)
                        return f"Scrolled {delta} ticks at ({tx}, {ty}) via virtual cursor."

                    kind = "double_click" if act == "double_click" else "click"
                    self._send_mouse(kind, button=btn)
                    self._notify_overlay("click", tx, ty, True)
                    return f"Executed virtual {btn} {act.replace('_', ' ')} at ({tx}, {ty})."
                finally:
                    self._set_pos(orig_x, orig_y)

            # Real hardware cursor mode with instant human override detection
            if not self._glide_real(cur_hw, (tx, ty)):
                return "Cursor control yielded to user."

            if act == "move":
                return f"Moved cursor to ({tx}, {ty})."

            if act == "drag":
                end_x, end_y = self._clamp(tx + int(dx), ty + int(dy))
                self._send_mouse("down", button=btn)
                try:
                    if not self._glide_real((tx, ty), (end_x, end_y)):
                        return "Cursor control yielded to user."
                finally:
                    self._send_mouse("up", button=btn)
                return f"Dragged {btn} button from ({tx}, {ty}) to ({end_x}, {end_y})."

            if act == "scroll":
                delta = int(scroll_amount) if scroll_amount != 0 else -3
                self._send_mouse("wheel", delta=delta)
                return f"Scrolled {delta} ticks at ({tx}, {ty})."

            kind = "double_click" if act == "double_click" else "click"
            self._send_mouse(kind, button=btn)
            return f"Clicked ({btn}, {act.replace('_', ' ')}) at ({tx}, {ty})."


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
    )


def cancel_cursor_actions() -> None:
    """Cancel any active cursor animation and hide the stealth virtual cursor overlay."""
    get_default_cursor_controller().cancel()
