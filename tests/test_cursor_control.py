"""Unit tests for Phase 9 Dual-Mode Stealth Cursor Engine & VayuCursorOverlay."""

from __future__ import annotations

import os
from typing import Any

import pytest

PySide6 = pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from vayu.config import Settings  # noqa: E402
from vayu.core.agent import _SIDE_EFFECT_TOOLS  # noqa: E402
from vayu.core.fast_path import FastPathRouter  # noqa: E402
from vayu.tools.builtin import build_default_registry  # noqa: E402
from vayu.tools.cursor_control import CursorController  # noqa: E402
from vayu.ui.cursor_overlay import VayuCursorOverlay  # noqa: E402
from vayu.ui.stealth import StealthResult  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication(["vayu-cursor-test", "-platform", "offscreen"])
    yield app


def test_cursor_controller_virtual_mode_move_click_and_restore() -> None:
    hw_pos = [300, 400]
    hw_moves: list[tuple[int, int]] = []
    sent_inputs: list[tuple[str, str, int]] = []
    overlay_events: list[tuple[str, int, int, bool]] = []
    mode_events: list[str] = []

    ctrl = CursorController(
        Settings(CURSOR_MODE="virtual", CURSOR_GLIDE_MS=36),
        get_cursor_pos_fn=lambda: (hw_pos[0], hw_pos[1]),
        set_cursor_pos_fn=lambda x, y: (hw_moves.append((x, y)), hw_pos.__setitem__(0, x), hw_pos.__setitem__(1, y)) and True,
        send_mouse_input_fn=lambda kind, button="left", delta=0: sent_inputs.append((kind, button, delta)),
        get_virtual_bounds_fn=lambda: (0, 0, 1920, 1080),
        is_escape_pressed_fn=lambda: False,
        sleep_fn=lambda _s: None,
        overlay_notify_fn=lambda k, x, y, v: overlay_events.append((k, x, y, v)),
        mode_notify_fn=lambda m: mode_events.append(m),
    )

    # Virtual "move" updates ONLY Vayu overlay without moving user's hardware pointer
    move_res = ctrl.mouse_action("move", x=850, y=520)
    assert "(850, 520)" in move_res
    assert hw_moves == []
    assert (hw_pos[0], hw_pos[1]) == (300, 400)
    assert any(k == "move" and x == 850 and y == 520 and vis for k, x, y, vis in overlay_events)

    # Virtual "click" moves to target, clicks, triggers ripple, then restores original hardware position
    click_res = ctrl.mouse_action("click", x=9999, y=-50)
    assert "(1919, 0)" in click_res  # clamped cleanly to virtual desktop bounds
    assert sent_inputs == [("click", "left", 0)]
    assert hw_moves[0] == (1919, 0)
    assert hw_moves[-1] == (300, 400)
    assert (hw_pos[0], hw_pos[1]) == (300, 400)
    assert any(k == "click" and x == 1919 and y == 0 for k, x, y, _v in overlay_events)

    # Scroll & double/right click work cleanly and restore cursor
    sent_inputs.clear()
    ctrl.mouse_action("right_click", x=500, y=500)
    assert sent_inputs[-1] == ("click", "right", 0)
    assert (hw_pos[0], hw_pos[1]) == (300, 400)

    ctrl.mouse_action("scroll", x=500, y=500, scroll_amount=-4)
    assert sent_inputs[-1] == ("wheel", "left", -4)
    assert (hw_pos[0], hw_pos[1]) == (300, 400)

    # Switch to real mode notifies mode listeners & hides overlay
    mode_msg = ctrl.set_cursor_mode("real")
    assert "real" in mode_msg
    assert mode_events[-1] == "real"
    assert overlay_events[-1][0] == "hide"


def test_cursor_controller_real_mode_human_override_and_escape() -> None:
    hw_pos = [100, 100]
    sent_inputs: list[tuple[str, str, int]] = []
    step_count = {"n": 0}

    def fake_set(x: int, y: int) -> bool:
        step_count["n"] += 1
        # Simulate user jerking mouse 120px away after step 1
        if step_count["n"] == 1:
            hw_pos[0], hw_pos[1] = x + 120, y
        else:
            hw_pos[0], hw_pos[1] = x, y
        return True

    ctrl = CursorController(
        Settings(CURSOR_MODE="real", CURSOR_GLIDE_MS=120, CURSOR_HUMAN_OVERRIDE_PX=40),
        get_cursor_pos_fn=lambda: (hw_pos[0], hw_pos[1]),
        set_cursor_pos_fn=fake_set,
        send_mouse_input_fn=lambda kind, button="left", delta=0: sent_inputs.append((kind, button, delta)),
        get_virtual_bounds_fn=lambda: (0, 0, 1920, 1080),
        is_escape_pressed_fn=lambda: False,
        sleep_fn=lambda _s: None,
    )

    msg = ctrl.mouse_action("click", x=900, y=600)
    assert msg == "Cursor control yielded to user."
    assert sent_inputs == []

    # Pressing Esc aborts immediately too
    esc_ctrl = CursorController(
        Settings(CURSOR_MODE="real", CURSOR_GLIDE_MS=120),
        get_cursor_pos_fn=lambda: (100, 100),
        set_cursor_pos_fn=lambda _x, _y: True,
        send_mouse_input_fn=lambda *_a, **_kw: sent_inputs.append(("x", "y", 0)),
        is_escape_pressed_fn=lambda: True,
        sleep_fn=lambda _s: None,
    )
    assert esc_ctrl.mouse_action("move", x=500, y=500) == "Cursor control yielded to user."


def test_cursor_overlay_stealth_gate_and_ripple(qt_app: Any) -> None:
    # 1. Verified stealth allows showing, pointer/ripple rendering, and immediate hide
    calls: list[tuple[str, Any]] = []
    overlay = VayuCursorOverlay(
        capture_exclusion_fn=lambda hwnd, exclude=True: calls.append(("capture", exclude)) or StealthResult(applied=True, affinity=17, last_error=0),
        stealth_styles_fn=lambda hwnd, click_through=False, no_activate=False: calls.append(("styles", click_through, no_activate)) or 1,
        stealth_supported_fn=lambda: True,
        register_hwnd_fn=lambda hwnd: calls.append(("register", hwnd)),
    )
    try:
        assert overlay.windowTitle() == ""
        assert overlay.toolTip() == ""
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert QApplication.sendEvent(overlay, QEvent(QEvent.Type.ToolTip)) is True

        assert overlay.trigger_click(250, 220) is True
        qt_app.processEvents()
        assert overlay.isVisible() is True
        assert overlay.is_ripple_active is True
        assert ("styles", True, True) in calls
        assert ("capture", True) in calls

        img = QImage(overlay.size(), QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        overlay.render(img)
        assert any(
            img.pixelColor(x, y).alpha() > 0
            for y in range(0, img.height(), 2)
            for x in range(0, img.width(), 2)
        )

        overlay.hide_immediately()
        assert overlay.isVisible() is False
        assert overlay.is_ripple_active is False
    finally:
        overlay.hide_immediately()
        overlay.close()

    # 2. Failed capture exclusion must block show and refuse paint completely
    blocked = VayuCursorOverlay(
        capture_exclusion_fn=lambda _h, exclude=True: StealthResult(applied=False, last_error=8),
        stealth_styles_fn=lambda *_a, **_kw: 1,
        stealth_supported_fn=lambda: True,
        register_hwnd_fn=lambda _h: None,
    )
    try:
        assert blocked.show_at(200, 200) is False
        assert blocked.isVisible() is False
        blocked.setVisible(True)
        img_blank = QImage(blocked.size(), QImage.Format.Format_ARGB32)
        img_blank.fill(Qt.GlobalColor.transparent)
        blocked.render(img_blank)
        assert all(
            img_blank.pixelColor(x, y).alpha() == 0
            for y in range(0, img_blank.height(), 4)
            for x in range(0, img_blank.width(), 4)
        )
    finally:
        blocked.hide_immediately()
        blocked.close()


def test_cursor_tools_registered_side_effect_and_fast_path() -> None:
    reg = build_default_registry()
    assert "set_cursor_mode" in reg
    assert "mouse_action" in reg
    assert "mouse_action" in _SIDE_EFFECT_TOOLS

    router = FastPathRouter()
    for p in ("use your own cursor", "virtual cursor mode"):
        m = router.match(p)
        assert m is not None and m.tool_name == "set_cursor_mode" and m.arguments == {"mode": "virtual"}
    for p in ("control my cursor", "real cursor mode"):
        m = router.match(p)
        assert m is not None and m.tool_name == "set_cursor_mode" and m.arguments == {"mode": "real"}
