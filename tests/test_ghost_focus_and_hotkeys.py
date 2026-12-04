"""Phase 9.5 tests for zero-focus Ghost HUD, MA_NOACTIVATE, topmost timer, and single-key swallowing hotkeys."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication


def _make_settings(tmp_path: Path, **overrides: Any):
    from vayu.config import Settings

    kwargs: dict[str, Any] = {
        "MEMORY_ENABLED": False,
        "MEMORY_DB_PATH": str(tmp_path / "mem.db"),
        "HUD_ANIMATION_ENABLED": False,
        "HUD_STEALTH_CAPTURE": False,
    }
    kwargs.update(overrides)
    return Settings(**kwargs)


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    from vayu.ui.app import configure_zero_vram_qt

    configure_zero_vram_qt()
    app = QApplication.instance()
    if app is None:
        app = QApplication(["vayu-ghost-test"])
    assert isinstance(app, QApplication)
    return app


def test_phase95_config_defaults_and_single_key_parsing() -> None:
    from vayu.config import Settings
    from vayu.ui.hotkeys import (
        MOD_ALT,
        MOD_CONTROL,
        MOD_SHIFT,
        MOD_WIN,
        format_hotkey_label,
        parse_hotkey,
    )

    cfg = Settings(MEMORY_ENABLED=False)
    assert cfg.HUD_NO_ACTIVATE_MODE is True
    assert cfg.HUD_TOPMOST_KEEPALIVE_MS == 180
    assert cfg.HOTKEY_PROFILE == "single_key"
    assert cfg.HOTKEY_TOGGLE_HUD == "F8"
    assert cfg.HOTKEY_QUICK_VISION == "F9"
    assert cfg.HOTKEY_QUICK_CLICK == "F10"
    assert cfg.HOTKEY_PTT == "F7"
    assert cfg.HOTKEY_PASS_THROUGH == "F6"
    assert cfg.HOTKEY_PANIC_HIDE == "Pause"
    assert cfg.HOTKEY_QUIT == "ScrollLock"

    mod_mask = MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_WIN
    for key_str, expected_vk in (
        ("F6", 0x75),
        ("F7", 0x76),
        ("F8", 0x77),
        ("F9", 0x78),
        ("F10", 0x79),
        ("Pause", 0x13),
        ("ScrollLock", 0x91),
    ):
        mods, vk = parse_hotkey(key_str, no_repeat=False)
        assert (mods & mod_mask) == 0
        assert vk == expected_vk

    assert format_hotkey_label("scrolllock") == "ScrollLock"
    assert format_hotkey_label("pause") == "Pause"


def test_ghost_hud_no_activate_show_native_mouseactivate_and_topmost(
    qt_app: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import vayu.ui.hud as hud_mod
    from vayu.ui.controller import VayuUIController
    from vayu.ui.stealth import MA_NOACTIVATE, WM_MOUSEACTIVATE

    cfg = _make_settings(tmp_path, HUD_NO_ACTIVATE_MODE=True, HUD_TOPMOST_KEEPALIVE_MS=180)
    ctrl = VayuUIController(settings=cfg, check_vram_fn=lambda *_a: None)  # type: ignore[arg-type]
    hud = hud_mod.VayuHUD(ctrl)

    try:
        assert bool(hud.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus) is True
        assert hud.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True

        # Verify WM_MOUSEACTIVATE returns (True, MA_NOACTIVATE=3) on Windows in Ghost Mode
        if sys.platform == "win32":
            msg = wintypes.MSG()
            msg.message = WM_MOUSEACTIVATE
            handled, code = hud.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
            assert (handled, code) == (True, MA_NOACTIVATE)

        activate_calls: list[str] = []
        raise_calls: list[str] = []
        focus_calls: list[str] = []
        no_act_shows: list[int] = []

        monkeypatch.setattr(hud, "activateWindow", lambda: activate_calls.append("activate"))
        monkeypatch.setattr(hud, "raise_", lambda: raise_calls.append("raise"))
        monkeypatch.setattr(hud._input, "setFocus", lambda *_a: focus_calls.append("focus"))
        monkeypatch.setattr(
            hud_mod,
            "show_window_no_activate",
            lambda hwnd, **_kw: no_act_shows.append(int(hwnd)) or True,
        )

        hud.show_and_focus()
        qt_app.processEvents()

        assert hud.isVisible() is True
        assert activate_calls == []
        assert raise_calls == []
        assert focus_calls == []
        assert len(no_act_shows) >= 1
        assert hud._topmost_timer.isActive() is True
        assert hud._topmost_timer.interval() == 180

        hud.panic_hide()
        qt_app.processEvents()
        assert hud._topmost_timer.isActive() is False
        assert hud.isVisible() is False

        # When HUD_TOPMOST_KEEPALIVE_MS=0, timer does not start
        cfg.HUD_TOPMOST_KEEPALIVE_MS = 0
        hud.show_passive()
        qt_app.processEvents()
        assert hud._topmost_timer.isActive() is False
        hud.hide_to_tray()
    finally:
        ctrl.shutdown()
        hud.close()


def test_ll_hook_swallows_single_keys_ignores_injected_passes_non_matched_and_falls_back(
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vayu.ui.hotkeys import (
        HC_ACTION,
        LLKHF_INJECTED,
        MOD_NOREPEAT,
        GlobalHotkeyManager,
        WM_KEYDOWN,
        WM_KEYUP,
    )

    mgr = GlobalHotkeyManager(use_ll_hook=True)
    # Mark LL hook installed cleanly without installing OS-wide hook in unit test
    mgr._ll_hook._active = True
    mgr._ll_hook._install_ok = True

    fired: list[str] = []
    mgr.register("F8", lambda: fired.append("F8"), label="Toggle", allow_unmodified=True)
    mgr.register("Pause", lambda: fired.append("Pause"), label="Panic", allow_unmodified=True)

    # 1. Matched F8 non-injected -> swallowed (returns 1) and queues dispatch cleanly
    assert mgr.process_ll_key_event(
        HC_ACTION, WM_KEYDOWN, 0x77, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
    ) == 1
    # Repeat keydown while still held is swallowed without re-triggering
    assert mgr.process_ll_key_event(
        HC_ACTION, WM_KEYDOWN, 0x77, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
    ) == 1
    assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, 0x77) == 1
    qt_app.processEvents()
    assert fired == ["F8"]

    # 2. Synthesized LLKHF_INJECTED keypress -> NOT swallowed, NOT fired
    assert mgr.process_ll_key_event(
        HC_ACTION,
        WM_KEYDOWN,
        0x13,  # Pause
        flags=LLKHF_INJECTED,
        ctrl_down=False,
        alt_down=False,
        shift_down=False,
        win_down=False,
    ) is None
    qt_app.processEvents()
    assert fired == ["F8"]

    # 3. Real Pause -> swallowed and fired; unrelated key 'A' passes through (returns None)
    assert mgr.process_ll_key_event(
        HC_ACTION, WM_KEYDOWN, 0x13, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
    ) == 1
    assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, 0x13) == 1
    assert mgr.process_ll_key_event(
        HC_ACTION, WM_KEYDOWN, ord("A"), ctrl_down=False, alt_down=False, shift_down=False, win_down=False
    ) is None
    qt_app.processEvents()
    assert fired == ["F8", "Pause"]

    mgr.unregister_all()

    # 4. Fallback to RegisterHotKey(MOD_NONE / MOD_NOREPEAT) when WH_KEYBOARD_LL install fails
    mgr_fb = GlobalHotkeyManager(use_ll_hook=True)
    monkeypatch.setattr(mgr_fb._ll_hook, "start", lambda **_kw: False)
    monkeypatch.setattr(mgr_fb, "install", lambda: None)

    reg_calls: list[tuple[int, int, int]] = []
    if sys.platform == "win32":
        monkeypatch.setattr(
            ctypes.windll.user32,
            "RegisterHotKey",
            lambda _hwnd, hid, mods, vk: reg_calls.append((hid, mods, vk)) or 1,
        )
        monkeypatch.setattr(
            ctypes.windll.user32,
            "UnregisterHotKey",
            lambda _hwnd, _hid: 1,
        )

    hid = mgr_fb.register("F9", lambda: fired.append("F9"), label="Vision")
    assert hid is not None
    if sys.platform == "win32":
        assert reg_calls == [(hid, MOD_NOREPEAT, 0x78)]
    mgr_fb.unregister_all()


def test_ghost_typing_mode_captures_and_swallows_keys_into_qlineedit_and_clears_on_esc_and_panic(
    qt_app: QApplication,
    tmp_path: Path,
) -> None:
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hotkeys import HC_ACTION, GlobalHotkeyManager, WM_KEYDOWN, WM_KEYUP
    from vayu.ui.hud import VayuHUD

    cfg = _make_settings(tmp_path, HUD_NO_ACTIVATE_MODE=True)
    submitted: list[str] = []
    ctrl = VayuUIController(settings=cfg, check_vram_fn=lambda *_a: None)  # type: ignore[arg-type]
    ctrl.submit_prompt_async = lambda text, **_kw: submitted.append(text)  # type: ignore[method-assign]
    hud = VayuHUD(ctrl)
    mgr = GlobalHotkeyManager(use_ll_hook=True)
    mgr.set_ghost_typing_check(lambda: bool(hud.is_ghost_typing_active))
    mgr.ghost_key_event.connect(hud.handle_ghost_hook_key)

    try:
        hud.show_passive()
        qt_app.processEvents()
        assert hud.is_ghost_typing_active is False

        # Clicking _input activates Ghost Typing without giving focus
        click_in = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(hud._input.rect().center()),
            QPointF(hud._input.mapToGlobal(hud._input.rect().center())),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(hud._input, click_in)
        assert hud.is_ghost_typing_active is True
        assert hud._input.property("ghost_typing") == "true"

        # Printable chars ('H', 'i', '!') + Backspace + Enter are swallowed (return 1) and feed QLineEdit
        for vk, shift in ((ord("H"), True), (ord("I"), False), (ord("X"), False)):
            assert (
                mgr.process_ll_key_event(
                    HC_ACTION, WM_KEYDOWN, vk, ctrl_down=False, alt_down=False, shift_down=shift, win_down=False
                )
                == 1
            )
            assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, vk) == 1
        assert mgr.process_ll_key_event(
            HC_ACTION, WM_KEYDOWN, 0x08, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
        ) == 1
        assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, 0x08) == 1
        qt_app.processEvents()
        assert hud._input.text() == "Hi"

        assert mgr.process_ll_key_event(
            HC_ACTION, WM_KEYDOWN, 0x0D, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
        ) == 1
        assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, 0x0D) == 1
        qt_app.processEvents()
        assert submitted == ["Hi"]
        assert hud._input.text() == ""

        # Esc cancels Ghost Typing cleanly
        assert mgr.process_ll_key_event(
            HC_ACTION, WM_KEYDOWN, 0x1B, ctrl_down=False, alt_down=False, shift_down=False, win_down=False
        ) == 1
        assert mgr.process_ll_key_event(HC_ACTION, WM_KEYUP, 0x1B) == 1
        qt_app.processEvents()
        assert hud.is_ghost_typing_active is False
        assert hud._input.property("ghost_typing") == "false"

        # Panic hide also clears Ghost Typing
        hud.set_ghost_typing_active(True)
        assert hud.is_ghost_typing_active is True
        hud.panic_hide()
        assert hud.is_ghost_typing_active is False
    finally:
        mgr.unregister_all()
        ctrl.shutdown()
        hud.close()


def test_cursor_control_skips_activation_when_target_already_foreground() -> None:
    from vayu.tools.cursor_control import _activate_target_hwnd

    calls: list[str] = []

    class _FakeUser32:
        def IsWindow(self, _hwnd):  # noqa: N802
            return 1

        def GetForegroundWindow(self):  # noqa: N802
            return 55555

        def AllowSetForegroundWindow(self, _pid):  # noqa: N802
            calls.append("allow")
            return 1

        def BringWindowToTop(self, _hwnd):  # noqa: N802
            calls.append("bring")
            return 1

        def SetForegroundWindow(self, _hwnd):  # noqa: N802
            calls.append("setfg")
            return 1

    assert _activate_target_hwnd(_FakeUser32(), 55555) is True
    assert calls == []
