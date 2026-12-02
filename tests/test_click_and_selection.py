"""Unit tests for Phase 8.5 click-to-write, read_selected_text, and navigate_current_tab."""

from __future__ import annotations

import json

import pytest

from vayu.config import Settings
from vayu.core.fast_path import FastPathRouter
from vayu.tools import browser, build_default_registry
from vayu.tools.active_input import read_selected_text, write_where_i_click
from vayu.tools.desktop_control import (
    VK_A,
    VK_BACK,
    VK_C,
    VK_CONTROL,
    VK_ESCAPE,
    VK_L,
    VK_LBUTTON,
    VK_RETURN,
    VK_V,
    clear_last_external_window,
    get_last_external_window,
    open_url_in_same_browser_tab,
    wait_for_external_click,
)
from vayu.vision.router import VisionRouter


def test_wait_for_external_click_detects_click_ignores_self_esc_and_timeout() -> None:
    clear_last_external_window()

    # 1. Valid external click after initial held LBUTTON release
    lbtn_seq = iter([0x8000, 0x0000, 0x0000, 0x8000, 0x8000, 0x0000])
    last_lbtn = 0

    def _key_state_valid(vk: int) -> int:
        nonlocal last_lbtn
        if vk == VK_ESCAPE:
            return 0
        if vk == VK_LBUTTON:
            last_lbtn = next(lbtn_seq, 0)
            return last_lbtn
        return 0

    recorded: list[tuple[int, str]] = []
    picked = wait_for_external_click(
        timeout_sec=5.0,
        get_key_state_fn=_key_state_valid,
        get_fg_fn=lambda: (4040, "Untitled - Notepad"),
        record_fn=lambda h, t: recorded.append((h, t)) or True,
        sleep_fn=lambda _s: None,
    )
    assert picked == (4040, "Untitled - Notepad")
    assert recorded == [(4040, "Untitled - Notepad")]

    # 2. Self-HWND click is ignored; subsequent click on external window succeeds
    click_states = iter([0x0000, 0x8000, 0x0000, 0x8000, 0x0000])
    fg_targets = iter([(9999, "Vayu"), (5050, "Docs - Brave")])

    picked2 = wait_for_external_click(
        timeout_sec=5.0,
        ignore_hwnds={9999},
        get_key_state_fn=lambda vk: next(click_states, 0) if vk == VK_LBUTTON else 0,
        get_fg_fn=lambda: next(fg_targets, (5050, "Docs - Brave")),
        record_fn=lambda h, t: h != 9999,
        sleep_fn=lambda _s: None,
    )
    assert picked2 == (5050, "Docs - Brave")

    # 3. Escape cancels immediately
    assert (
        wait_for_external_click(
            timeout_sec=5.0,
            get_key_state_fn=lambda vk: 0x8000 if vk == VK_ESCAPE else 0,
            sleep_fn=lambda _s: None,
        )
        is None
    )

    # 4. Timeout returns None cleanly
    assert (
        wait_for_external_click(
            timeout_sec=0.1,
            get_key_state_fn=lambda _vk: 0,
            sleep_fn=lambda _s: None,
        )
        is None
    )
    _ = get_last_external_window()


def test_write_where_i_click_enabled_disabled_cancel_and_clipboard_preserve() -> None:
    disabled_cfg = Settings(MEMORY_ENABLED=False, CLICK_TO_WRITE_ENABLED=False)
    disabled_msg = write_where_i_click("hello", settings=disabled_cfg)
    assert "disabled" in disabled_msg.lower()

    enabled_cfg = Settings(
        MEMORY_ENABLED=False,
        CLICK_TO_WRITE_ENABLED=True,
        CLICK_TO_WRITE_TIMEOUT_SEC=5.0,
    )

    # Cancelled / timed out
    statuses: list[tuple[str, bool]] = []
    cancel_msg = write_where_i_click(
        "hello",
        settings=enabled_cfg,
        wait_for_click_fn=lambda **_kw: None,
        status_callback=lambda msg, active: statuses.append((msg, active)),
    )
    assert "cancelled" in cancel_msg.lower()
    assert statuses[0][1] is True and "Esc" in statuses[0][0]
    assert statuses[-1] == ("", False)

    # Clicked external field -> pastes with clipboard backup/restore & optional submit
    clipboard_state = {"text": "keep my clip"}
    combos: list[tuple[int, ...]] = []
    pasted: list[str] = []

    def _send(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_V):
            pasted.append(clipboard_state["text"])

    ok_msg = write_where_i_click(
        "Clicked reply!",
        replace=True,
        submit=True,
        settings=enabled_cfg,
        wait_for_click_fn=lambda **_kw: (7171, "Gemini - Brave"),
        status_callback=lambda msg, active: statuses.append((msg, active)),
        send_combo_fn=_send,
        clipboard_get_fn=lambda: clipboard_state["text"],
        clipboard_set_fn=lambda s: clipboard_state.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    assert "Wrote 14 characters where you clicked in 'Gemini - Brave' and submitted." == ok_msg
    assert combos == [(VK_CONTROL, VK_A), (VK_BACK,), (VK_CONTROL, VK_V), (VK_RETURN,)]
    assert pasted == ["Clicked reply!"]
    assert clipboard_state["text"] == "keep my clip"


def test_read_selected_text_uses_ctrl_c_only_never_ctrl_a() -> None:
    # 1. With highlighted selection
    clip = {"text": "saved clip"}
    combos: list[tuple[int, ...]] = []

    def _send_selected(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_C):
            clip["text"] = "highlighted snippet"

    raw = read_selected_text(
        get_target_fn=lambda: (2222, "Paper - Chrome"),
        focus_fn=lambda _h: True,
        send_combo_fn=_send_selected,
        clipboard_get_fn=lambda: clip["text"],
        clipboard_set_fn=lambda s: clip.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    data = json.loads(raw)
    assert combos == [(VK_CONTROL, VK_C)]
    assert (VK_CONTROL, VK_A) not in combos
    assert data == {
        "window": "Paper - Chrome",
        "selected_text": "highlighted snippet",
        "char_count": len("highlighted snippet"),
    }
    assert clip["text"] == "saved clip"

    # 2. Empty selection MUST return clear message and MUST NOT send Ctrl+A
    combos2: list[tuple[int, ...]] = []
    clip2 = {"text": "keep untouched"}
    empty_res = read_selected_text(
        get_target_fn=lambda: (2222, "Paper - Chrome"),
        focus_fn=lambda _h: True,
        send_combo_fn=lambda *vks: combos2.append(vks),
        clipboard_get_fn=lambda: clip2["text"],
        clipboard_set_fn=lambda s: clip2.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    assert combos2 == [(VK_CONTROL, VK_C)]
    assert (VK_CONTROL, VK_A) not in combos2
    assert empty_res == "No text was selected in 'Paper - Chrome'."
    assert clip2["text"] == "keep untouched"


def test_navigate_current_tab_uses_ctrl_l_and_fast_path(monkeypatch: pytest.MonkeyPatch) -> None:
    clip = {"text": "old clip"}
    combos: list[tuple[int, ...]] = []
    pasted: list[str] = []

    def _send(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_V):
            pasted.append(clip["text"])

    ok = open_url_in_same_browser_tab(
        777,
        "https://github.com",
        focus_fn=lambda _h: True,
        send_combo_fn=_send,
        clipboard_get_fn=lambda: clip["text"],
        clipboard_set_fn=lambda s: clip.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    assert ok is True
    assert combos == [(VK_CONTROL, VK_L), (VK_CONTROL, VK_V), (VK_RETURN,)]
    assert pasted == ["https://github.com"]
    assert clip["text"] == "old clip"

    # Tool-level navigate_current_tab uses open_url_in_same_browser_tab
    nav_calls: list[tuple[int, str]] = []
    monkeypatch.setattr(browser, "find_active_browser_window", lambda _p="": (777, "Tab", "brave"))
    monkeypatch.setattr(
        browser,
        "open_url_in_same_browser_tab",
        lambda hwnd, url: nav_calls.append((hwnd, url)) or True,
    )
    msg = browser.navigate_current_tab("github")
    assert nav_calls == [(777, "https://github.com")]
    assert "current Brave tab" in msg

    fp = FastPathRouter().match("open github.com in this tab")
    assert fp is not None
    assert fp.tool_name == "navigate_current_tab"
    assert fp.arguments == {"url": "github.com"}


@pytest.mark.parametrize(
    "prompt",
    [
        "read selected text",
        "read what I selected",
        "explain what I highlighted",
        "summarize selected text",
        "rewrite selected text",
        "write this where I click",
    ],
)
def test_vision_router_skips_screenshot_for_selection_and_click(prompt: str) -> None:
    assert VisionRouter().detect(prompt) is None


def test_builtin_registry_exposes_phase85_tools() -> None:
    reg = build_default_registry(Settings(MEMORY_ENABLED=False))
    names = {spec.name for spec in reg.list_specs()}
    assert {"read_selected_text", "write_where_i_click", "navigate_current_tab"}.issubset(names)
