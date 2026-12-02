"""Direct lossless read/write inside any active chat bar, input box, or editor via Win32."""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from vayu.tools.desktop_control import (
    VK_A,
    VK_BACK,
    VK_C,
    VK_CONTROL,
    VK_RETURN,
    VK_V,
    capture_current_external_window,
    focus_hwnd_and_settle,
    get_last_external_window,
    safe_clipboard_get,
    safe_clipboard_set,
    send_key_combo,
)


def _resolve_target_external_window(
    get_target_fn: Callable[[], tuple[int, str]] | None = None,
) -> tuple[int, str]:
    if get_target_fn is not None:
        return get_target_fn()
    hwnd, title = get_last_external_window()
    if hwnd > 0:
        return (hwnd, title)
    return capture_current_external_window()


def read_active_textbox(
    select_all: bool = True,
    *,
    get_target_fn: Callable[[], tuple[int, str]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Capture text from the last active non-Vayu chat box/editor while preserving clipboard."""
    hwnd, title = _resolve_target_external_window(get_target_fn)
    if hwnd <= 0:
        return json.dumps(
            {"window": "", "text": "", "error": "No active external window found."},
            ensure_ascii=False,
        )

    sleeper = sleep_fn or time.sleep
    focuser = focus_fn or (lambda h: focus_hwnd_and_settle(h, settle_sec=0.10, sleep_fn=sleeper))
    sender = send_combo_fn or send_key_combo

    focuser(hwnd)
    prev_clipboard = safe_clipboard_get(clipboard_get_fn)
    try:
        safe_clipboard_set("", clipboard_set_fn)
        sleeper(0.03)
        sender(VK_CONTROL, VK_C)
        sleeper(0.07)
        captured = safe_clipboard_get(clipboard_get_fn)

        if not captured and select_all:
            sender(VK_CONTROL, VK_A)
            sleeper(0.05)
            sender(VK_CONTROL, VK_C)
            sleeper(0.07)
            captured = safe_clipboard_get(clipboard_get_fn)
    finally:
        safe_clipboard_set(prev_clipboard, clipboard_set_fn)

    return json.dumps({"window": title, "text": captured}, ensure_ascii=False)


def write_to_active_textbox(
    text: str,
    replace: bool = True,
    submit: bool = False,
    *,
    get_target_fn: Callable[[], tuple[int, str]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Write or replace text directly into the last active non-Vayu chat box/editor."""
    if text is None:
        return "Error: text cannot be None."
    if text == "" and not replace:
        return "Error: text cannot be empty when replace=False."

    hwnd, title = _resolve_target_external_window(get_target_fn)
    if hwnd <= 0:
        return "Error: No active external window found to write into."

    sleeper = sleep_fn or time.sleep
    focuser = focus_fn or (lambda h: focus_hwnd_and_settle(h, settle_sec=0.10, sleep_fn=sleeper))
    sender = send_combo_fn or send_key_combo

    focuser(hwnd)
    prev_clipboard = safe_clipboard_get(clipboard_get_fn)
    try:
        if not safe_clipboard_set(text, clipboard_set_fn):
            return "Error: Could not write text to system clipboard."
        sleeper(0.03)

        if replace:
            sender(VK_CONTROL, VK_A)
            sleeper(0.04)
            sender(VK_BACK)
            sleeper(0.04)

        sender(VK_CONTROL, VK_V)
        if submit:
            sleeper(0.06)
            sender(VK_RETURN)
            sleeper(0.06)
        else:
            sleeper(0.12)
    finally:
        safe_clipboard_set(prev_clipboard, clipboard_set_fn)

    suffix = " and submitted" if submit else ""
    return f"Wrote {len(text)} characters directly into '{title}'{suffix}."
