"""Zero-admin global Windows hotkeys via `WH_KEYBOARD_LL` (swallowing single-key) & `RegisterHotKey` fallback."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Qt, Signal

_LOGGER = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012

WH_KEYBOARD_LL = 13
HC_ACTION = 0
LLKHF_INJECTED = 0x00000010
LLKHF_LOWER_IL_INJECTED = 0x00000002
LLKHF_ALTDOWN = 0x00000020

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_BACK = 0x08
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_LWIN = 0x5B
VK_RWIN = 0x5C

_MODIFIER_ONLY_VKS = frozenset(
    {VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL, VK_LWIN, VK_RWIN, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
)

MOD_NONE = 0x0000
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIER_MAP: dict[str, int] = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

_SPECIAL_VK_MAP: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "pause": 0x13,
    "break": 0x13,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "scroll_lock": 0x91,
    "scroll": 0x91,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "slash": 0xBF,
    "`": 0xC0,
    "grave": 0xC0,
}

_SINGLE_KEY_ALLOWED_SPECIAL = frozenset(
    {
        "pause",
        "break",
        "scrolllock",
        "scroll_lock",
        "scroll",
        "insert",
        "home",
        "end",
        "pageup",
        "pagedown",
        "printscreen",
        "prtsc",
    }
)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    """64-bit safe Win32 `KBDLLHOOKSTRUCT` payload passed via `WH_KEYBOARD_LL` `lParam`."""

    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def _resolve_vk(token: str) -> int | None:
    low = token.strip().lower()
    if low in _SPECIAL_VK_MAP:
        return _SPECIAL_VK_MAP[low]
    if len(low) == 1 and ("a" <= low <= "z" or "0" <= low <= "9"):
        return ord(low.upper())
    if low.startswith("f") and low[1:].isdigit():
        fn_num = int(low[1:])
        if 1 <= fn_num <= 24:
            return 0x6F + fn_num
    return None


def parse_hotkey(
    hotkey_str: str,
    *,
    no_repeat: bool = True,
    allow_unmodified: bool = False,
) -> tuple[int, int]:
    """Parse a human-readable hotkey like `'ctrl+alt+v'` or `'F8'` into `(win32_modifiers, vk_code)`.

    Modifier-free keys are permitted for function keys `F1`-`F24`, dedicated control keys
    (`Pause`, `ScrollLock`, `Insert`, `Home`, `End`, `PageUp`, `PageDown`, `PrintScreen`),
    or when `allow_unmodified=True`.
    """
    cleaned = hotkey_str.strip()
    if not cleaned:
        raise ValueError("Hotkey string cannot be empty.")

    tokens = [tok.strip().lower() for tok in cleaned.split("+") if tok.strip()]
    if not tokens:
        raise ValueError(f"Invalid hotkey string: {hotkey_str!r}")

    modifiers = 0
    vk_code: int | None = None
    is_single_key_allowed = False

    for tok in tokens:
        if tok in _MODIFIER_MAP:
            flag = _MODIFIER_MAP[tok]
            if modifiers & flag:
                raise ValueError(f"Duplicate modifier {tok!r} in hotkey {hotkey_str!r}.")
            modifiers |= flag
            continue

        resolved = _resolve_vk(tok)
        if resolved is None:
            raise ValueError(f"Unsupported key token {tok!r} in hotkey {hotkey_str!r}.")
        if vk_code is not None:
            raise ValueError(f"Multiple main keys specified in hotkey {hotkey_str!r}.")
        vk_code = resolved
        is_single_key_allowed = (tok.startswith("f") and tok[1:].isdigit()) or (
            tok in _SINGLE_KEY_ALLOWED_SPECIAL
        )

    if vk_code is None:
        raise ValueError(f"Missing trigger key in hotkey {hotkey_str!r}.")
    if modifiers == 0 and not is_single_key_allowed and not allow_unmodified:
        raise ValueError(
            f"Hotkey {hotkey_str!r} must include at least one modifier (ctrl, alt, shift, win)."
        )

    if no_repeat:
        modifiers |= MOD_NOREPEAT
    return modifiers, vk_code


def format_hotkey_label(hotkey_str: str) -> str:
    """Format `'ctrl+alt+space'` or `'scrolllock'` cleanly."""
    display_map = {
        "ctrl": "Ctrl",
        "control": "Ctrl",
        "alt": "Alt",
        "shift": "Shift",
        "win": "Win",
        "scrolllock": "ScrollLock",
        "scroll_lock": "ScrollLock",
        "printscreen": "PrtSc",
        "pageup": "PgUp",
        "pagedown": "PgDn",
    }
    parts: list[str] = []
    for tok in hotkey_str.split("+"):
        low = tok.strip().lower()
        if not low:
            continue
        parts.append(
            display_map.get(
                low,
                low.upper()
                if len(low) == 1 or (low.startswith("f") and low[1:].isdigit())
                else low.title(),
            )
        )
    return "+".join(parts)


def translate_vk_to_unicode(
    vk_code: int,
    scan_code: int = 0,
    *,
    shift_down: bool = False,
    caps_on: bool = False,
    user32: Any | None = None,
) -> str:
    """Translate a printable virtual key into Unicode text using `ToUnicodeEx` (no focus needed)."""
    vk = int(vk_code)
    if vk == VK_SPACE:
        return " "

    u32 = user32 or (ctypes.windll.user32 if sys.platform == "win32" else None)
    if u32 is not None and hasattr(u32, "ToUnicodeEx"):
        try:
            key_state = (ctypes.c_ubyte * 256)()
            if shift_down:
                key_state[VK_SHIFT] = 0x80
            if caps_on:
                key_state[VK_CAPITAL] = 0x01
            hkl = 0
            if hasattr(u32, "GetKeyboardLayout"):
                fg_tid = 0
                if hasattr(u32, "GetForegroundWindow") and hasattr(u32, "GetWindowThreadProcessId"):
                    fg_hwnd = u32.GetForegroundWindow()
                    if fg_hwnd:
                        fg_tid = int(u32.GetWindowThreadProcessId(fg_hwnd, None) or 0)
                hkl = u32.GetKeyboardLayout(fg_tid)
            buf = (ctypes.c_wchar * 8)()
            # Flag 0x4 avoids disturbing active OS dead-key state on Windows 10/11
            rc = int(u32.ToUnicodeEx(vk, int(scan_code), key_state, buf, 8, 4, hkl))
            if rc <= 0:
                rc = int(u32.ToUnicodeEx(vk, int(scan_code), key_state, buf, 8, 0, hkl))
            if rc > 0:
                text = "".join(buf[:rc])
                printable = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
                if printable:
                    return printable
        except Exception:
            pass

    # Portable fallback for unit tests / offscreen / simple ASCII keys
    if 0x41 <= vk <= 0x5A:
        ch = chr(vk)
        return ch if (shift_down ^ caps_on) else ch.lower()
    if 0x30 <= vk <= 0x39 and not shift_down:
        return chr(vk)
    return ""


class _WinHotkeyNativeFilter(QAbstractNativeEventFilter):
    """Receives Windows `WM_HOTKEY` native messages cleanly on the Qt GUI thread."""

    def __init__(self, on_hotkey_id: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        if sys.platform != "win32":
            return False, 0
        try:
            ev_bytes = bytes(eventType)
        except Exception:
            return False, 0
        if ev_bytes not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0

        try:
            msg_ptr = int(message)
            msg = wintypes.MSG.from_address(msg_ptr)
            if msg.message == WM_HOTKEY:
                self._on_hotkey_id(int(msg.wParam))
                return True, 0
        except Exception:
            return False, 0
        return False, 0


class _LowLevelKeyboardHook(QObject):
    """Dedicated Win32 `WH_KEYBOARD_LL` thread hook with `<1ms` async queued dispatch."""

    hotkey_id_triggered = Signal(int)
    ghost_key_received = Signal(str, str)  # (kind, text) -> char | backspace | enter | esc

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bindings: dict[tuple[int, int], int] = {}
        self._pressed_hotkey_vks: set[int] = set()
        self._swallowed_vks: set[int] = set()
        self._ghost_active_fn: Callable[[], bool] | None = None
        self._user32: Any | None = None
        self._hook_handle: int = 0
        self._hook_proc_ref: Any | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready_ev = threading.Event()
        self._install_ok = False
        self._active = False

    @property
    def is_active(self) -> bool:
        return self._active and self._install_ok

    def set_ghost_typing_check(self, fn: Callable[[], bool] | None) -> None:
        self._ghost_active_fn = fn

    def add_binding(self, modifiers: int, vk_code: int, hotkey_id: int) -> None:
        mods_clean = int(modifiers) & ~MOD_NOREPEAT
        self._bindings[(mods_clean, int(vk_code))] = int(hotkey_id)

    def clear_bindings(self) -> None:
        self._bindings.clear()
        self._pressed_hotkey_vks.clear()
        self._swallowed_vks.clear()

    def _query_modifiers(
        self,
        flags: int,
        u32: Any | None,
    ) -> tuple[int, bool, bool]:
        shift = False
        caps = False
        mods = 0
        if u32 is not None and hasattr(u32, "GetAsyncKeyState"):
            try:
                if int(u32.GetAsyncKeyState(VK_CONTROL)) & 0x8000:
                    mods |= MOD_CONTROL
                if (int(u32.GetAsyncKeyState(VK_MENU)) & 0x8000) or (flags & LLKHF_ALTDOWN):
                    mods |= MOD_ALT
                if int(u32.GetAsyncKeyState(VK_SHIFT)) & 0x8000:
                    mods |= MOD_SHIFT
                    shift = True
                if (int(u32.GetAsyncKeyState(VK_LWIN)) & 0x8000) or (
                    int(u32.GetAsyncKeyState(VK_RWIN)) & 0x8000
                ):
                    mods |= MOD_WIN
                if hasattr(u32, "GetKeyState"):
                    caps = bool(int(u32.GetKeyState(VK_CAPITAL)) & 0x0001)
            except Exception:
                pass
        elif flags & LLKHF_ALTDOWN:
            mods |= MOD_ALT
        return mods, shift, caps

    def handle_ll_event(
        self,
        n_code: int,
        w_param: int,
        vk_code: int,
        scan_code: int = 0,
        flags: int = 0,
        *,
        ctrl_down: bool | None = None,
        alt_down: bool | None = None,
        shift_down: bool | None = None,
        win_down: bool | None = None,
        caps_on: bool | None = None,
        user32: Any | None = None,
    ) -> int | None:
        """Process one low-level keyboard event in `<1ms`; return `1` to swallow or `None` to pass."""
        if int(n_code) != HC_ACTION:
            return None
        if (int(flags) & LLKHF_INJECTED) or (int(flags) & LLKHF_LOWER_IL_INJECTED):
            return None

        vk = int(vk_code)
        msg = int(w_param)
        if msg in (WM_KEYUP, WM_SYSKEYUP):
            self._pressed_hotkey_vks.discard(vk)
            if vk in self._swallowed_vks:
                self._swallowed_vks.discard(vk)
                return 1
            return None

        if msg not in (WM_KEYDOWN, WM_SYSKEYDOWN):
            return None

        u32 = user32 or self._user32
        if None not in (ctrl_down, alt_down, shift_down, win_down):
            cur_mods = (
                (MOD_CONTROL if ctrl_down else 0)
                | (MOD_ALT if alt_down else 0)
                | (MOD_SHIFT if shift_down else 0)
                | (MOD_WIN if win_down else 0)
            )
            eff_shift = bool(shift_down)
            eff_caps = bool(caps_on)
        else:
            cur_mods, eff_shift, det_caps = self._query_modifiers(int(flags), u32)
            eff_caps = det_caps if caps_on is None else bool(caps_on)

        hotkey_id = self._bindings.get((cur_mods, vk))
        if hotkey_id is not None:
            self._swallowed_vks.add(vk)
            if vk not in self._pressed_hotkey_vks:
                self._pressed_hotkey_vks.add(vk)
                self.hotkey_id_triggered.emit(hotkey_id)
            return 1

        ghost_active = bool(self._ghost_active_fn and self._ghost_active_fn())
        if ghost_active and vk not in _MODIFIER_ONLY_VKS:
            if vk == VK_ESCAPE:
                self._swallowed_vks.add(vk)
                self.ghost_key_received.emit("esc", "")
                return 1
            if vk == VK_BACK:
                self._swallowed_vks.add(vk)
                self.ghost_key_received.emit("backspace", "")
                return 1
            if vk == VK_RETURN:
                self._swallowed_vks.add(vk)
                self.ghost_key_received.emit("enter", "")
                return 1
            if not (cur_mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)):
                text = translate_vk_to_unicode(
                    vk,
                    int(scan_code),
                    shift_down=eff_shift,
                    caps_on=eff_caps,
                    user32=u32,
                )
                if text:
                    self._swallowed_vks.add(vk)
                    self.ghost_key_received.emit("char", text)
                    return 1
        return None

    def _make_raw_proc(self, u32: Any) -> Any:
        lresult_t = ctypes.c_ssize_t
        hook_cb_t = ctypes.WINFUNCTYPE(lresult_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        def _proc(n_code: int, w_param: int, l_param: int) -> int:
            try:
                if int(n_code) == HC_ACTION and l_param:
                    kb = KBDLLHOOKSTRUCT.from_address(int(l_param))
                    swallow = self.handle_ll_event(
                        int(n_code),
                        int(w_param),
                        int(kb.vkCode),
                        int(kb.scanCode),
                        int(kb.flags),
                        user32=u32,
                    )
                    if swallow == 1:
                        return 1
            except Exception:
                pass
            return int(u32.CallNextHookEx(wintypes.HHOOK(self._hook_handle or 0), n_code, w_param, l_param))

        return hook_cb_t(_proc)

    @staticmethod
    def _configure_win32_apis(u32: Any) -> None:
        if getattr(u32, "_vayu_ll_configured", False):
            return
        try:
            u32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.HINSTANCE, wintypes.DWORD]
            u32.SetWindowsHookExW.restype = wintypes.HHOOK
            u32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
            u32.UnhookWindowsHookEx.restype = wintypes.BOOL
            u32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
            u32.CallNextHookEx.restype = ctypes.c_ssize_t
            u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u32.GetMessageW.restype = wintypes.BOOL
            u32.PeekMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG),
                wintypes.HWND,
                wintypes.UINT,
                wintypes.UINT,
                wintypes.UINT,
            ]
            u32.PeekMessageW.restype = wintypes.BOOL
            u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.TranslateMessage.restype = wintypes.BOOL
            u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.DispatchMessageW.restype = ctypes.c_ssize_t
            u32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.PostThreadMessageW.restype = wintypes.BOOL
            u32._vayu_ll_configured = True
        except Exception:
            pass

    def start(self, *, user32: Any | None = None, force_run: bool = False) -> bool:
        """Install global `WH_KEYBOARD_LL` on a dedicated Win32 message-pump thread."""
        if self._active:
            return self._install_ok
        if user32 is None and not force_run:
            if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
                return False

        u32 = user32 or ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.windll.kernel32 if sys.platform == "win32" else None
        self._user32 = u32
        if user32 is None:
            self._configure_win32_apis(u32)

        self._ready_ev.clear()
        self._install_ok = False
        self._hook_proc_ref = self._make_raw_proc(u32)

        def _pump() -> None:
            msg = wintypes.MSG()
            if hasattr(u32, "PeekMessageW"):
                u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            if k32 is not None and hasattr(k32, "GetCurrentThreadId"):
                self._thread_id = int(k32.GetCurrentThreadId())
            hhk = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
            self._hook_handle = int(hhk or 0)
            self._install_ok = bool(self._hook_handle)
            self._active = self._install_ok
            self._ready_ev.set()
            if not self._install_ok:
                return
            try:
                while int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0)) > 0:
                    if hasattr(u32, "TranslateMessage"):
                        u32.TranslateMessage(ctypes.byref(msg))
                    if hasattr(u32, "DispatchMessageW"):
                        u32.DispatchMessageW(ctypes.byref(msg))
            finally:
                try:
                    if self._hook_handle:
                        u32.UnhookWindowsHookEx(wintypes.HHOOK(self._hook_handle))
                except Exception:
                    pass
                self._hook_handle = 0
                self._active = False
                self._install_ok = False

        self._thread = threading.Thread(target=_pump, name="vayu-ll-hotkey-pump", daemon=True)
        self._thread.start()
        self._ready_ev.wait(timeout=1.0)
        return self._install_ok

    def stop(self) -> None:
        """Unhook `WH_KEYBOARD_LL` cleanly and exit the Win32 message-pump thread."""
        u32 = self._user32
        tid = self._thread_id
        if u32 is not None and tid and hasattr(u32, "PostThreadMessageW"):
            try:
                u32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if u32 is not None and self._hook_handle:
            try:
                u32.UnhookWindowsHookEx(wintypes.HHOOK(self._hook_handle))
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.8)
        self._thread = None
        self._thread_id = 0
        self._hook_handle = 0
        self._hook_proc_ref = None
        self._active = False
        self._install_ok = False
        self.clear_bindings()


class GlobalHotkeyManager(QObject):
    """Registers and dispatches Win32 hotkeys via `WH_KEYBOARD_LL` (swallowing) or `RegisterHotKey`."""

    hotkey_triggered = Signal(str)
    ghost_key_event = Signal(str, str)

    def __init__(self, parent: QObject | None = None, *, use_ll_hook: bool = False) -> None:
        super().__init__(parent)
        self._callbacks: dict[int, tuple[str, Callable[[], None]]] = {}
        self._next_id = 100
        self._use_ll_hook = bool(use_ll_hook)
        self._ll_user32_override: Any | None = None
        self._ll_force_run = False
        self._filter = _WinHotkeyNativeFilter(self._dispatch_id)
        self._filter_installed = False
        self._ll_hook = _LowLevelKeyboardHook(self)
        self._ll_hook.hotkey_id_triggered.connect(
            self._dispatch_id, Qt.ConnectionType.QueuedConnection
        )
        self._ll_hook.ghost_key_received.connect(
            self.ghost_key_event.emit, Qt.ConnectionType.QueuedConnection
        )
        self.registered: dict[str, str] = {}
        self.failed: dict[str, str] = {}

    @property
    def ll_hook_active(self) -> bool:
        return self._ll_hook.is_active

    def enable_ll_hook(
        self,
        enabled: bool = True,
        *,
        user32: Any | None = None,
        force_run: bool = False,
    ) -> bool:
        """Enable `WH_KEYBOARD_LL` backend cleanly (falls back to `RegisterHotKey` if install fails)."""
        self._use_ll_hook = bool(enabled)
        self._ll_user32_override = user32
        self._ll_force_run = bool(force_run)
        if not enabled:
            self._ll_hook.stop()
            return False
        return self._ll_hook.start(user32=user32, force_run=force_run)

    def set_ghost_typing_check(self, is_active_fn: Callable[[], bool] | None) -> None:
        """Supply predicate returning True when HUD ghost typing capture is active."""
        self._ll_hook.set_ghost_typing_check(is_active_fn)

    def process_ll_key_event(
        self,
        n_code: int,
        w_param: int,
        vk_code: int,
        scan_code: int = 0,
        flags: int = 0,
        **kwargs: Any,
    ) -> int | None:
        """Simulate or process a low-level keyboard event through the active hook table."""
        return self._ll_hook.handle_ll_event(n_code, w_param, vk_code, scan_code, flags, **kwargs)

    def install(self) -> None:
        """Install native event filter onto the active `QCoreApplication`."""
        app = QCoreApplication.instance()
        if app is not None and not self._filter_installed:
            app.installNativeEventFilter(self._filter)
            self._filter_installed = True

    def register(
        self,
        hotkey_str: str,
        callback: Callable[[], None],
        *,
        label: str = "",
        allow_unmodified: bool | None = None,
    ) -> int | None:
        """Parse and register a global hotkey; record diagnostics and return ID or None."""
        action_label = label.strip() or format_hotkey_label(hotkey_str)
        unmod = self._use_ll_hook if allow_unmodified is None else bool(allow_unmodified)
        try:
            modifiers, vk_code = parse_hotkey(hotkey_str, allow_unmodified=unmod)
        except ValueError as exc:
            _LOGGER.warning("Invalid hotkey %r ignored: %s", hotkey_str, exc)
            self.failed[hotkey_str] = str(exc)
            return None

        hotkey_id = self._next_id
        self._next_id += 1

        if self._use_ll_hook:
            hook_ok = self._ll_hook.is_active or self._ll_hook.start(
                user32=self._ll_user32_override,
                force_run=self._ll_force_run,
            )
            if hook_ok:
                self._ll_hook.add_binding(modifiers, vk_code, hotkey_id)
                self._callbacks[hotkey_id] = (hotkey_str, callback)
                self.failed.pop(hotkey_str, None)
                self.registered[hotkey_str] = action_label
                return hotkey_id

        self.install()

        if sys.platform == "win32":
            reg_mods = modifiers
            ok = bool(ctypes.windll.user32.RegisterHotKey(None, hotkey_id, reg_mods, vk_code))
            if not ok:
                err_code = ctypes.GetLastError() if hasattr(ctypes, "GetLastError") else 0
                reason = f"Win32 error {err_code} (already claimed)"
                _LOGGER.warning(
                    "Could not register global hotkey %r (Win32 error=%s; already claimed by another app).",
                    hotkey_str,
                    err_code,
                )
                self.failed[hotkey_str] = reason
                return None

        self._callbacks[hotkey_id] = (hotkey_str, callback)
        self.failed.pop(hotkey_str, None)
        self.registered[hotkey_str] = action_label
        return hotkey_id

    def format_diagnostics(self) -> str:
        """Return a concise summary of registered and conflicting hotkeys."""
        if not self.failed:
            return f"Hotkeys active ({len(self.registered)})"
        conflicts = ", ".join(f"{k}: {v}" for k, v in self.failed.items())
        return f"Hotkey conflicts ({len(self.failed)}): {conflicts}"

    def unregister_all(self) -> None:
        """Unhook `WH_KEYBOARD_LL`, unregister `RegisterHotKey` IDs, and remove event filter."""
        self._ll_hook.stop()
        if sys.platform == "win32":
            for hotkey_id in list(self._callbacks):
                try:
                    ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)
                except Exception:
                    pass
        self._callbacks.clear()
        self.registered.clear()
        self.failed.clear()

        app = QCoreApplication.instance()
        if app is not None and self._filter_installed:
            try:
                app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter_installed = False

    def _dispatch_id(self, hotkey_id: int) -> None:
        entry = self._callbacks.get(hotkey_id)
        if entry is None:
            return
        hotkey_str, cb = entry
        self.hotkey_triggered.emit(hotkey_str)
        cb()
