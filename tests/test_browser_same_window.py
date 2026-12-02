"""Unit tests for Phase 8 same-window browser tab reuse (`Ctrl+T` + paste + `Enter`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from vayu.tools import browser, browser_profiles
from vayu.tools.desktop_control import (
    VK_CONTROL,
    VK_RETURN,
    VK_T,
    VK_V,
    clear_last_external_window,
    find_active_browser_window,
    open_url_in_existing_browser_tab,
)


def test_find_active_browser_window_prefers_last_external_and_filters_by_process() -> None:
    clear_last_external_window()
    proc_map = {100: "brave.exe", 200: "chrome.exe", 300: "Code.exe"}
    windows = [
        {"hwnd": 300, "title": "Vayu - Visual Studio Code"},
        {"hwnd": 200, "title": "GitHub - Google Chrome"},
        {"hwnd": 100, "title": "Gemini - Brave"},
    ]

    # When last external is Brave (100), empty preferred returns Brave immediately
    found_any = find_active_browser_window(
        "",
        get_last_fn=lambda: (100, "Gemini - Brave"),
        find_windows_fn=lambda _s: windows,
        get_proc_name_fn=lambda h: proc_map.get(h, ""),
    )
    assert found_any == (100, "Gemini - Brave", "brave")

    # Requesting Chrome skips Brave (100) and picks Chrome (200) from Z-order scan
    found_chrome = find_active_browser_window(
        "chrome",
        get_last_fn=lambda: (100, "Gemini - Brave"),
        find_windows_fn=lambda _s: windows,
        get_proc_name_fn=lambda h: proc_map.get(h, ""),
    )
    assert found_chrome == (200, "GitHub - Google Chrome", "chrome")

    # Requesting Edge when only Brave/Chrome exist returns None
    found_edge = find_active_browser_window(
        "edge",
        get_last_fn=lambda: (100, "Gemini - Brave"),
        find_windows_fn=lambda _s: windows,
        get_proc_name_fn=lambda h: proc_map.get(h, ""),
    )
    assert found_edge is None


def test_open_url_in_existing_browser_tab_sends_ctrl_t_paste_enter_and_restores_clip() -> None:
    clipboard_state = {"text": "keep my copied code"}
    focused: list[int] = []
    combos: list[tuple[int, ...]] = []
    pasted: list[str] = []

    def _send_record(*vks: int) -> None:
        combos.append(vks)
        if vks == (VK_CONTROL, VK_V):
            pasted.append(clipboard_state["text"])

    ok = open_url_in_existing_browser_tab(
        777,
        "https://web.whatsapp.com",
        focus_fn=lambda h: focused.append(h) or True,
        send_combo_fn=_send_record,
        clipboard_get_fn=lambda: clipboard_state["text"],
        clipboard_set_fn=lambda s: clipboard_state.__setitem__("text", s),
        sleep_fn=lambda _s: None,
    )
    assert ok is True
    assert focused == [777]
    assert combos == [(VK_CONTROL, VK_T), (VK_CONTROL, VK_V), (VK_RETURN,)]
    assert pasted == ["https://web.whatsapp.com"]
    assert clipboard_state["text"] == "keep my copied code"


def test_open_website_and_search_web_reuse_existing_browser_without_webbrowser_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    webbrowser_calls: list[str] = []
    tab_calls: list[tuple[int, str]] = []

    monkeypatch.setattr(browser.webbrowser, "open", lambda url: webbrowser_calls.append(url) or True)
    monkeypatch.setattr(
        browser,
        "find_active_browser_window",
        lambda pref="": (777, "Gemini - Brave", "brave"),
    )
    monkeypatch.setattr(
        browser,
        "open_url_in_existing_browser_tab",
        lambda hwnd, url: tab_calls.append((hwnd, url)) or True,
    )

    msg1 = browser.open_website("youtube")
    msg2 = browser.search_web("phase 8 vayu", engine="google")
    assert webbrowser_calls == []
    assert tab_calls == [
        (777, "https://www.youtube.com"),
        (777, "https://www.google.com/search?q=phase+8+vayu"),
    ]
    assert "existing Brave window tab" in msg1
    assert "existing Brave window tab" in msg2


def test_open_in_browser_reuses_existing_window_or_spawns_when_profile_specified(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    popen_calls: list[list[str]] = []
    tab_calls: list[tuple[int, str]] = []

    monkeypatch.setattr(
        browser_profiles,
        "find_browser_executable",
        lambda b: f"C:\\Mock\\{b}.exe",
    )
    monkeypatch.setattr(
        browser_profiles.subprocess,
        "Popen",
        lambda argv, **_kw: popen_calls.append(argv),
    )
    monkeypatch.setattr(
        browser_profiles,
        "find_active_browser_window",
        lambda pref="": (888, "New Tab - Brave", "brave") if pref in ("", "brave") else None,
    )
    monkeypatch.setattr(
        browser_profiles,
        "open_url_in_existing_browser_tab",
        lambda hwnd, url: tab_calls.append((hwnd, url)) or True,
    )

    # Empty profile + running Brave -> opens tab in existing window, zero Popen
    msg = browser_profiles.open_in_browser("brave", "whatsapp")
    assert popen_calls == []
    assert tab_calls == [(888, "https://web.whatsapp.com")]
    assert "existing brave window" in msg.lower()

    # Requesting a specific profile MUST still spawn Popen with --profile-directory
    local_state = tmp_path / "AppData" / "Local" / "BraveSoftware" / "Brave-Browser" / "User Data" / "Local State"
    local_state.parent.mkdir(parents=True, exist_ok=True)
    local_state.write_text(
        '{"profile": {"info_cache": {"Profile 1": {"name": "Work"}}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    msg_prof = browser_profiles.open_in_browser("brave", "whatsapp", profile="Work")
    assert len(popen_calls) == 1
    assert "--profile-directory=Profile 1" in popen_calls[0]
    assert "Profile 1" in msg_prof
