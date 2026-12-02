"""Zero-admin global Windows hotkeys via Win32 `RegisterHotKey` + Qt `QAbstractNativeEventFilter`."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import sys
from collections.abc import Callable

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

_LOGGER = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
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


def parse_hotkey(hotkey_str: str, *, no_repeat: bool = True) -> tuple[int, int]:
    """Parse a human-readable hotkey like `'ctrl+alt+v'` into `(win32_modifiers, vk_code)`.

    Raises `ValueError` for empty, unknown, ambiguous, or modifier-less shortcuts
    (except function keys F1–F24).
    """
    cleaned = hotkey_str.strip()
    if not cleaned:
        raise ValueError("Hotkey string cannot be empty.")

    tokens = [tok.strip().lower() for tok in cleaned.split("+") if tok.strip()]
    if not tokens:
        raise ValueError(f"Invalid hotkey string: {hotkey_str!r}")

    modifiers = 0
    vk_code: int | None = None
    is_function_key = False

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
        is_function_key = tok.startswith("f") and tok[1:].isdigit()

    if vk_code is None:
        raise ValueError(f"Missing trigger key in hotkey {hotkey_str!r}.")
    if modifiers == 0 and not is_function_key:
        raise ValueError(
            f"Hotkey {hotkey_str!r} must include at least one modifier (ctrl, alt, shift, win)."
        )

    if no_repeat:
        modifiers |= MOD_NOREPEAT
    return modifiers, vk_code


def format_hotkey_label(hotkey_str: str) -> str:
    """Format `'ctrl+alt+space'` nicely as `'Ctrl+Alt+Space'`."""
    display_map = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
    parts: list[str] = []
    for tok in hotkey_str.split("+"):
        low = tok.strip().lower()
        if not low:
            continue
        parts.append(display_map.get(low, low.upper() if len(low) == 1 or low.startswith("f") and low[1:].isdigit() else low.title()))
    return "+".join(parts)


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
            msg = ctypes.wintypes.MSG.from_address(msg_ptr)
            if msg.message == WM_HOTKEY:
                self._on_hotkey_id(int(msg.wParam))
                return True, 0
        except Exception:
            return False, 0
        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers and dispatches Win32 `RegisterHotKey` shortcuts without admin rights."""

    hotkey_triggered = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._callbacks: dict[int, tuple[str, Callable[[], None]]] = {}
        self._next_id = 100
        self._filter = _WinHotkeyNativeFilter(self._dispatch_id)
        self._filter_installed = False
        self.registered: dict[str, str] = {}
        self.failed: dict[str, str] = {}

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
    ) -> int | None:
        """Parse and register a global hotkey; record diagnostics and return ID or None."""
        action_label = label.strip() or format_hotkey_label(hotkey_str)
        try:
            modifiers, vk_code = parse_hotkey(hotkey_str)
        except ValueError as exc:
            _LOGGER.warning("Invalid hotkey %r ignored: %s", hotkey_str, exc)
            self.failed[hotkey_str] = str(exc)
            return None

        self.install()
        hotkey_id = self._next_id
        self._next_id += 1

        if sys.platform == "win32":
            ok = bool(ctypes.windll.user32.RegisterHotKey(None, hotkey_id, modifiers, vk_code))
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
        """Unregister all Win32 hotkeys and remove native event filter cleanly."""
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
