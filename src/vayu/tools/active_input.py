"""Direct lossless read/write inside active boxes, selections, and click targets via Win32."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable

from vayu.config import Settings, get_settings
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
    wait_for_external_click,
)

_NOTIFY_LOCK = threading.Lock()
_CLICK_TO_WRITE_NOTIFIER: Callable[[str, bool], None] | None = None


def set_click_to_write_notifier(fn: Callable[[str, bool], None] | None) -> None:
    """Register `(message, active)` notifier used by HUD/Voice during click-target picking."""
    global _CLICK_TO_WRITE_NOTIFIER
    with _NOTIFY_LOCK:
        _CLICK_TO_WRITE_NOTIFIER = fn


def _notify_click_status(message: str, *, active: bool) -> None:
    with _NOTIFY_LOCK:
        cb = _CLICK_TO_WRITE_NOTIFIER
    if cb is not None:
        try:
            cb(message, active)
            return
        except Exception:
            pass
    if active:
        print("Click the target field now (Esc to cancel)...")


def _resolve_target_external_window(
    get_target_fn: Callable[[], tuple[int, str]] | None = None,
) -> tuple[int, str]:
    if get_target_fn is not None:
        return get_target_fn()
    hwnd, title = get_last_external_window()
    if hwnd > 0:
        return (hwnd, title)
    return capture_current_external_window()


def _copy_from_target(
    hwnd: int,
    *,
    select_all_fallback: bool,
    wait_after_copy: float,
    focus_fn: Callable[[int], bool] | None,
    send_combo_fn: Callable[..., None] | None,
    clipboard_get_fn: Callable[[], str] | None,
    clipboard_set_fn: Callable[[str], None] | None,
    sleep_fn: Callable[[float], None] | None,
) -> str:
    sleeper = sleep_fn or time.sleep
    focuser = focus_fn or (lambda h: focus_hwnd_and_settle(h, settle_sec=0.10, sleep_fn=sleeper))
    sender = send_combo_fn or send_key_combo

    focuser(hwnd)
    prev_clipboard = safe_clipboard_get(clipboard_get_fn)
    try:
        safe_clipboard_set("", clipboard_set_fn)
        sleeper(0.03)
        sender(VK_CONTROL, VK_C)
        sleeper(wait_after_copy)
        captured = safe_clipboard_get(clipboard_get_fn)

        if not captured and select_all_fallback:
            sender(VK_CONTROL, VK_A)
            sleeper(0.05)
            sender(VK_CONTROL, VK_C)
            sleeper(wait_after_copy)
            captured = safe_clipboard_get(clipboard_get_fn)
    finally:
        safe_clipboard_set(prev_clipboard, clipboard_set_fn)
    return captured


def _paste_into_target(
    hwnd: int,
    title: str,
    text: str,
    *,
    replace: bool,
    submit: bool,
    verb_phrase: str,
    focus_fn: Callable[[int], bool] | None,
    send_combo_fn: Callable[..., None] | None,
    clipboard_get_fn: Callable[[], str] | None,
    clipboard_set_fn: Callable[[str], None] | None,
    sleep_fn: Callable[[float], None] | None,
) -> str:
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
    return f"Wrote {len(text)} characters {verb_phrase} '{title}'{suffix}."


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

    captured = _copy_from_target(
        hwnd,
        select_all_fallback=bool(select_all),
        wait_after_copy=0.07,
        focus_fn=focus_fn,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )
    return json.dumps({"window": title, "text": captured}, ensure_ascii=False)


def read_selected_text(
    *,
    get_target_fn: Callable[[], tuple[int, str]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Copy strictly the currently highlighted text (`Ctrl+C` ONLY, never `Ctrl+A`)."""
    hwnd, title = _resolve_target_external_window(get_target_fn)
    if hwnd <= 0:
        return "No active external window found to read selected text from."

    captured = _copy_from_target(
        hwnd,
        select_all_fallback=False,
        wait_after_copy=0.08,
        focus_fn=focus_fn,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )
    if not captured:
        return f"No text was selected in '{title}'."

    return json.dumps(
        {
            "window": title,
            "selected_text": captured,
            "char_count": len(captured),
        },
        ensure_ascii=False,
    )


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

    return _paste_into_target(
        hwnd,
        title,
        text,
        replace=replace,
        submit=submit,
        verb_phrase="directly into",
        focus_fn=focus_fn,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )


def write_where_i_click(
    text: str,
    replace: bool = False,
    submit: bool = False,
    *,
    settings: Settings | None = None,
    wait_for_click_fn: Callable[..., tuple[int, str] | None] | None = None,
    status_callback: Callable[[str, bool], None] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    send_combo_fn: Callable[..., None] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Wait for the user to click any external field (Esc cancels), then paste `text`."""
    if text is None:
        return "Error: text cannot be None."
    if text == "" and not replace:
        return "Error: text cannot be empty when replace=False."

    cfg = settings or get_settings()
    if not bool(cfg.CLICK_TO_WRITE_ENABLED):
        return "Click-to-write is disabled (set CLICK_TO_WRITE_ENABLED=true to enable)."

    banner = "Click anywhere to write... (Esc to cancel)"
    if status_callback is not None:
        status_callback(banner, True)
    else:
        _notify_click_status(banner, active=True)

    click_picker = wait_for_click_fn or wait_for_external_click
    try:
        picked = click_picker(timeout_sec=float(cfg.CLICK_TO_WRITE_TIMEOUT_SEC))
    finally:
        if status_callback is not None:
            status_callback("", False)
        else:
            _notify_click_status("", active=False)

    if picked is None:
        return "Click-to-write cancelled (no external target clicked)."

    hwnd, title = picked
    if hwnd <= 0:
        return "Click-to-write cancelled (no external target clicked)."

    # Click already focused the target field; pass no-op focus by default unless override provided
    target_focus = focus_fn or (lambda _h: True)
    return _paste_into_target(
        hwnd,
        title,
        text,
        replace=replace,
        submit=submit,
        verb_phrase="where you clicked in",
        focus_fn=target_focus,
        send_combo_fn=send_combo_fn,
        clipboard_get_fn=clipboard_get_fn,
        clipboard_set_fn=clipboard_set_fn,
        sleep_fn=sleep_fn,
    )
