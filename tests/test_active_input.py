"""Unit tests for Phase 8 external window tracking, active textbox R/W, and routing."""

from __future__ import annotations

import json

import pytest

from vayu.config import Settings
from vayu.tools import build_default_registry
from vayu.tools.active_input import read_active_textbox, write_to_active_textbox
from vayu.tools.desktop_control import (
    VK_A,
    VK_BACK,
    VK_C,
    VK_CONTROL,
    VK_RETURN,
    VK_V,
    clear_last_external_window,
    get_last_external_window,
    record_last_external_window,
    register_own_hwnd,
)
from vayu.vision.router import VisionRouter


def test_last_external_window_tracker_ignores_vayu_and_empty_handles() -> None:
    clear_last_external_window()
    assert get_last_external_window() == (0, "")

    assert record_last_external_window(1111, "Gemini - Brave", own_hwnd=9999) is True
    assert get_last_external_window() == (1111, "Gemini - Brave")

    # Never overwrite with Vayu's own HWND or empty/zero handles
    register_own_hwnd(8888)
    assert record_last_external_window(9999, "Vayu", own_hwnd=9999) is False
    assert record_last_external_window(8888, "DesktopHost") is False
    assert record_last_external_window(0, "") is False
    assert record_last_external_window(2222, "   ") is False
    assert get_last_external_window() == (1111, "Gemini - Brave")

    clear_last_external_window()


def test_read_active_textbox_selection_and_ctrl_a_fallback_with_clipboard_restore() -> None:
    # Case 1: existing highlighted selection returned on first Ctrl+C without Ctrl+A
    clipboard_state = {"text": "user saved clip"}
    focused: list[int] = []
    combos: list[tuple[int, ...]] = []

    def _send_with_selection(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_C):
            clipboard_state["text"] = "highlighted sentence"

    raw1 = read_active_textbox(
        select_all=True,
        get_target_fn=lambda: (4242, "ChatGPT - Brave"),
        focus_fn=lambda h: focused.append(h) or True,
        send_combo_fn=_send_with_selection,
        clipboard_get_fn=lambda: clipboard_state["text"],
        clipboard_set_fn=lambda s: clipboard_state.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    data1 = json.loads(raw1)
    assert focused == [4242]
    assert combos == [(VK_CONTROL, VK_C)]
    assert data1 == {"window": "ChatGPT - Brave", "text": "highlighted sentence"}
    assert clipboard_state["text"] == "user saved clip"

    # Case 2: nothing selected -> falls back to Ctrl+A then Ctrl+C and restores clipboard
    clipboard_state2 = {"text": "previous secret clip"}
    combos2: list[tuple[int, ...]] = []
    saw_select_all = {"flag": False}

    def _send_no_selection(*vks: int) -> None:
        combos2.append(vks)
        if vks == (VK_CONTROL, VK_A):
            saw_select_all["flag"] = True
        elif vks == (VK_CONTROL, VK_C) and saw_select_all["flag"]:
            clipboard_state2["text"] = "entire draft in chat bar"

    raw2 = read_active_textbox(
        select_all=True,
        get_target_fn=lambda: (4242, "Gemini - Brave"),
        focus_fn=lambda _h: True,
        send_combo_fn=_send_no_selection,
        clipboard_get_fn=lambda: clipboard_state2["text"],
        clipboard_set_fn=lambda s: clipboard_state2.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    data2 = json.loads(raw2)
    assert combos2 == [(VK_CONTROL, VK_C), (VK_CONTROL, VK_A), (VK_CONTROL, VK_C)]
    assert data2 == {"window": "Gemini - Brave", "text": "entire draft in chat bar"}
    assert clipboard_state2["text"] == "previous secret clip"


def test_write_to_active_textbox_replace_submit_and_clipboard_restore() -> None:
    clipboard_state = {"text": "original user clipboard"}
    focused: list[int] = []
    combos: list[tuple[int, ...]] = []
    sleeps: list[float] = []
    pasted_payloads: list[str] = []

    def _send_record(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_V):
            pasted_payloads.append(clipboard_state["text"])

    # replace=True, submit=False (default safe draft insertion)
    res1 = write_to_active_textbox(
        "Polished prompt for Gemini",
        replace=True,
        submit=False,
        get_target_fn=lambda: (5150, "Gemini - Brave"),
        focus_fn=lambda h: focused.append(h) or True,
        send_combo_fn=_send_record,
        clipboard_get_fn=lambda: clipboard_state["text"],
        clipboard_set_fn=lambda s: clipboard_state.__setitem__("text", s),
        sleep_fn=sleeps.append,
    )
    assert focused == [5150]
    assert combos == [(VK_CONTROL, VK_A), (VK_BACK,), (VK_CONTROL, VK_V)]
    assert pasted_payloads == ["Polished prompt for Gemini"]
    assert clipboard_state["text"] == "original user clipboard"
    assert 0.12 in sleeps
    assert "Gemini - Brave" in res1
    assert "submitted" not in res1

    # replace=False, submit=True
    combos.clear()
    pasted_payloads.clear()
    res2 = write_to_active_textbox(
        "Send this now",
        replace=False,
        submit=True,
        get_target_fn=lambda: (5150, "WhatsApp - Brave"),
        focus_fn=lambda _h: True,
        send_combo_fn=_send_record,
        clipboard_get_fn=lambda: clipboard_state["text"],
        clipboard_set_fn=lambda s: clipboard_state.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    assert combos == [(VK_CONTROL, VK_V), (VK_RETURN,)]
    assert pasted_payloads == ["Send this now"]
    assert clipboard_state["text"] == "original user clipboard"
    assert "and submitted" in res2


@pytest.mark.parametrize(
    "prompt",
    [
        "rewrite my prompt in chat bar",
        "read what I wrote in the chat box and rewrite it",
        "write in this chat box",
        "type a crisp reply in the input box",
        "rewrite this paragraph in the editor",
    ],
)
def test_vision_router_does_not_force_screenshot_on_active_chatbox_prompts(prompt: str) -> None:
    router = VisionRouter()
    assert router.detect(prompt) is None


def test_builtin_registry_exposes_active_textbox_tools() -> None:
    reg = build_default_registry(Settings(MEMORY_ENABLED=False))
    names = {spec.name for spec in reg.list_specs()}
    assert "read_active_textbox" in names
    assert "write_to_active_textbox" in names
