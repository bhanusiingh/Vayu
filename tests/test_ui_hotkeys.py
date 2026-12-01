"""Unit tests for global Windows hotkey parsing and Win32 RegisterHotKey manager."""

from __future__ import annotations

import ctypes

import pytest

from vayu.ui.hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    GlobalHotkeyManager,
    format_hotkey_label,
    parse_hotkey,
)


@pytest.mark.parametrize(
    ("hotkey_str", "expected"),
    [
        ("ctrl+alt+v", (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("V"))),
        ("ctrl+alt+space", (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x20)),
        ("alt+shift+f1", (MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x70)),
        ("Ctrl + Win + 5", (MOD_CONTROL | MOD_WIN | MOD_NOREPEAT, ord("5"))),
        ("f12", (MOD_NOREPEAT, 0x7B)),
    ],
)
def test_parse_hotkey_valid_bitmasks_and_vks(
    hotkey_str: str,
    expected: tuple[int, int],
) -> None:
    assert parse_hotkey(hotkey_str) == expected


def test_parse_hotkey_without_norepeat_and_formatting() -> None:
    mods, vk = parse_hotkey("ctrl+alt+v", no_repeat=False)
    assert mods == (MOD_CONTROL | MOD_ALT)
    assert vk == ord("V")
    assert format_hotkey_label("ctrl+alt+v") == "Ctrl+Alt+V"
    assert format_hotkey_label("ctrl+alt+space") == "Ctrl+Alt+Space"


@pytest.mark.parametrize(
    "bad_hotkey",
    [
        "",
        "   ",
        "v",
        "space",
        "ctrl+alt",
        "ctrl+ctrl+v",
        "ctrl+unknown_key",
        "ctrl+a+b",
    ],
)
def test_parse_hotkey_rejects_invalid_strings(bad_hotkey: str) -> None:
    with pytest.raises(ValueError):
        parse_hotkey(bad_hotkey)


def test_global_hotkey_manager_handles_conflict_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[tuple[int, int, int]] = []
    unregistered: list[int] = []

    class _FakeUser32:
        def RegisterHotKey(self, hwnd, hid, mods, vk):  # noqa: N802
            if vk == ord("V"):
                return 0  # simulate conflict claimed by another app
            registered.append((hid, mods, vk))
            return 1

        def UnregisterHotKey(self, hwnd, hid):  # noqa: N802
            unregistered.append(hid)
            return 1

    monkeypatch.setattr(ctypes.windll, "user32", _FakeUser32(), raising=False)
    mgr = GlobalHotkeyManager()
    fired: list[str] = []

    # Conflicting hotkey returns None cleanly without crashing
    assert mgr.register("ctrl+alt+v", lambda: fired.append("v")) is None
    # Non-conflicting hotkey succeeds and dispatches
    hid = mgr.register("ctrl+alt+space", lambda: fired.append("space"))
    assert hid is not None
    assert len(registered) == 1

    mgr._dispatch_id(hid)
    assert fired == ["space"]

    mgr.unregister_all()
    assert unregistered == [hid]
