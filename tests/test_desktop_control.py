"""Unit tests for `vayu.tools.desktop_control` (window enumeration, focus, and tab closing)."""

from __future__ import annotations

from unittest.mock import MagicMock

from vayu.tools import desktop_control


def test_close_browser_tab_prefers_matching_playwright_tab() -> None:
    controller = MagicMock()
    controller.is_running = True
    controller.close_tab.return_value = (True, "Closed Playwright tab: WhatsApp")

    send_ctrl_w = MagicMock()
    res = desktop_control.close_browser_tab(
        "whatsapp",
        controller=controller,
        find_windows_fn=lambda _: [{"hwnd": 101, "title": "WhatsApp - Brave"}],
        focus_hwnd_fn=lambda _: True,
        send_ctrl_w_fn=send_ctrl_w,
        sleep_fn=lambda _: None,
    )

    assert res == "Closed Playwright tab: WhatsApp"
    controller.close_tab.assert_called_once_with("whatsapp")
    send_ctrl_w.assert_not_called()


def test_close_browser_tab_focuses_matching_os_browser_and_sends_ctrl_w() -> None:
    windows = [
        {"hwnd": 111, "title": "Visual Studio Code"},
        {"hwnd": 222, "title": "WhatsApp Web - Brave"},
        {"hwnd": 333, "title": "YouTube - Google Chrome"},
    ]
    focused: list[int] = []
    slept: list[float] = []
    sent_calls = 0

    def _send_ctrl_w() -> None:
        nonlocal sent_calls
        sent_calls += 1

    res = desktop_control.close_browser_tab(
        "whatsapp",
        find_windows_fn=lambda _: windows,
        focus_hwnd_fn=lambda hwnd: focused.append(hwnd) or True,
        send_ctrl_w_fn=_send_ctrl_w,
        sleep_fn=lambda sec: slept.append(sec),
    )

    assert res == "Closed active tab in 'WhatsApp Web - Brave'."
    assert focused == [222]
    assert slept == [0.12]
    assert sent_calls == 1


def test_close_browser_tab_reports_open_browsers_when_target_missing() -> None:
    windows = [
        {"hwnd": 111, "title": "Visual Studio Code"},
        {"hwnd": 333, "title": "YouTube - Google Chrome"},
    ]
    send_ctrl_w = MagicMock()

    res = desktop_control.close_browser_tab(
        "github",
        find_windows_fn=lambda _: windows,
        focus_hwnd_fn=lambda _: True,
        send_ctrl_w_fn=send_ctrl_w,
        sleep_fn=lambda _: None,
    )

    assert res.startswith("Error: No open browser window matched 'github'.")
    assert "YouTube - Google Chrome" in res
    send_ctrl_w.assert_not_called()


def test_close_browser_tab_active_or_empty_windows() -> None:
    send_ctrl_w = MagicMock()
    focused: list[int] = []

    res_active = desktop_control.close_browser_tab(
        "",
        find_windows_fn=lambda _: [
            {"hwnd": 10, "title": "Windows Terminal"},
            {"hwnd": 20, "title": "Docs - Microsoft Edge"},
        ],
        focus_hwnd_fn=lambda hwnd: focused.append(hwnd) or True,
        send_ctrl_w_fn=send_ctrl_w,
        sleep_fn=lambda _: None,
    )
    assert res_active == "Closed active tab in 'Docs - Microsoft Edge'."
    assert focused == [20]
    send_ctrl_w.assert_called_once()

    res_none = desktop_control.close_browser_tab(
        "",
        find_windows_fn=lambda _: [{"hwnd": 10, "title": "Windows Terminal"}],
        focus_hwnd_fn=lambda _: True,
        send_ctrl_w_fn=send_ctrl_w,
        sleep_fn=lambda _: None,
    )
    assert res_none == "Error: No open browser windows found."


def test_focus_window_uses_first_match(monkeypatch) -> None:
    monkeypatch.setattr(desktop_control, "find_windows", lambda s: [{"hwnd": 42, "title": f"{s} Window"}] if s == "Brave" else [])
    focus_mock = MagicMock(return_value=True)
    monkeypatch.setattr(desktop_control, "focus_hwnd", focus_mock)

    assert desktop_control.focus_window("Brave") is True
    focus_mock.assert_called_once_with(42)
    assert desktop_control.focus_window("Nonexistent") is False
