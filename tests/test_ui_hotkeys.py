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


def test_parse_phase75_stealth_hotkeys() -> None:
    import ctypes

    from vayu.ui.hotkeys import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, parse_hotkey

    base = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
    assert parse_hotkey("ctrl+alt+s") == (base, ord("S"))
    assert parse_hotkey("ctrl+alt+t") == (base, ord("T"))
    assert parse_hotkey("ctrl+alt+shift+h") == (base | MOD_SHIFT, ord("H"))
    assert parse_hotkey("ctrl+alt+up") == (base, 0x26)
    assert parse_hotkey("ctrl+alt+down") == (base, 0x28)
    assert parse_hotkey("ctrl+alt+q") == (base, ord("Q"))
    assert hasattr(ctypes, "WinDLL")


def test_register_and_unregister_all_phase75_hotkeys(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes
    import sys

    from vayu.ui.hotkeys import GlobalHotkeyManager

    if sys.platform == "win32":
        registered: list[tuple[int, int, int]] = []
        unregistered: list[int] = []

        monkeypatch.setattr(
            ctypes.windll.user32,
            "RegisterHotKey",
            lambda _hwnd, hid, mod, vk: registered.append((hid, mod, vk)) or True,
        )
        monkeypatch.setattr(
            ctypes.windll.user32,
            "UnregisterHotKey",
            lambda _hwnd, hid: unregistered.append(hid) or True,
        )

    mgr = GlobalHotkeyManager()
    monkeypatch.setattr(mgr, "install", lambda: None)

    fired: list[str] = []
    combos = (
        "ctrl+alt+v",
        "ctrl+alt+space",
        "ctrl+alt+s",
        "ctrl+alt+t",
        "ctrl+alt+shift+h",
        "ctrl+alt+up",
        "ctrl+alt+down",
        "ctrl+alt+q",
    )
    ids = [mgr.register(combo, lambda c=combo: fired.append(c)) for combo in combos]
    assert all(hid is not None for hid in ids)
    assert len(set(ids)) == 8

    for hid in ids:
        assert hid is not None
        mgr._dispatch_id(hid)
    assert fired == list(combos)

    mgr.unregister_all()
    if sys.platform == "win32":
        assert len(registered) == 8
        assert unregistered == [hid for hid in ids if hid is not None]


def test_phase8_defaults_unchanged_and_hotkey_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from vayu.config import Settings

    cfg = Settings(MEMORY_ENABLED=False)
    assert cfg.HUD_HOTKEY == "ctrl+alt+v"
    assert cfg.HUD_PTT_HOTKEY == "ctrl+alt+space"
    assert cfg.HUD_VISION_HOTKEY == "ctrl+alt+s"
    assert cfg.HUD_CLICK_THROUGH_HOTKEY == "ctrl+alt+t"
    assert cfg.HUD_OPACITY_UP_HOTKEY == "ctrl+alt+up"
    assert cfg.HUD_OPACITY_DOWN_HOTKEY == "ctrl+alt+down"
    assert cfg.HUD_PANIC_HOTKEY == "ctrl+alt+shift+h"
    assert cfg.HUD_QUIT_HOTKEY == "ctrl+alt+q"

    if sys.platform == "win32":
        monkeypatch.setattr(
            ctypes.windll.user32,
            "RegisterHotKey",
            lambda _hwnd, _hid, _mod, vk: 0 if vk == ord("S") else 1,
        )
        monkeypatch.setattr(
            ctypes.windll.user32,
            "UnregisterHotKey",
            lambda _hwnd, _hid: 1,
        )

    mgr = GlobalHotkeyManager()
    monkeypatch.setattr(mgr, "install", lambda: None)

    assert mgr.register(cfg.HUD_HOTKEY, lambda: None, label="Show / Hide HUD") is not None
    if sys.platform == "win32":
        assert mgr.register(cfg.HUD_VISION_HOTKEY, lambda: None, label="Passive Vision") is None
        assert cfg.HUD_VISION_HOTKEY in mgr.failed
        assert "already claimed" in mgr.failed[cfg.HUD_VISION_HOTKEY]
    assert mgr.register("invalid+badkey", lambda: None, label="Broken") is None
    assert "invalid+badkey" in mgr.failed
    assert cfg.HUD_HOTKEY in mgr.registered
    assert mgr.registered[cfg.HUD_HOTKEY] == "Show / Hide HUD"
    assert "Hotkey conflicts" in mgr.format_diagnostics()

    mgr.unregister_all()
    assert mgr.registered == {}
    assert mgr.failed == {}
