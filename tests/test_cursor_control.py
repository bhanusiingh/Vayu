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


def test_norm1000_virtualdesk_sendinput_dwell_and_target_diagnostics() -> None:
    from vayu.tools.cursor_control import (
        _MOUSEEVENTF_ABSOLUTE,
        _MOUSEEVENTF_LEFTDOWN,
        _MOUSEEVENTF_LEFTUP,
        _MOUSEEVENTF_MOVE,
        _MOUSEEVENTF_VIRTUALDESK,
        _default_send_mouse_input,
        _send_absolute_move,
        norm1000_to_pixel,
        pixel_to_norm1000,
    )

    # 1. Single monitor & negative-left multi-monitor norm1000 <-> pixel conversions
    assert norm1000_to_pixel(0, 0, (0, 0, 1920, 1080)) == (0, 0)
    assert norm1000_to_pixel(500, 500, (0, 0, 1920, 1080)) == (960, 540)
    assert norm1000_to_pixel(1000, 1000, (0, 0, 1920, 1080)) == (1919, 1079)
    assert pixel_to_norm1000(960, 540, (0, 0, 1920, 1080)) == (500, 500)

    # Multi-monitor with left=-1920, total width=3840
    assert norm1000_to_pixel(0, 500, (-1920, 0, 3840, 1080)) == (-1920, 540)
    assert norm1000_to_pixel(500, 500, (-1920, 0, 3840, 1080)) == (0, 540)
    assert norm1000_to_pixel(1000, 1000, (-1920, 0, 3840, 1080)) == (1919, 1079)

    # 2. SendInput uses MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK & >=40ms hold
    sent_raw: list[tuple[int, int, int]] = []
    dwell_sleeps: list[float] = []

    class _FakeUser32:
        def SendInput(self, count: int, arr: Any, _cb_size: int) -> int:
            for i in range(count):
                mi = arr[i].union.mi
                sent_raw.append((int(mi.dwFlags), int(mi.dx), int(mi.dy)))
            return count

    u32 = _FakeUser32()
    _send_absolute_move(u32, 0, 540, (-1920, 0, 3840, 1080))
    assert sent_raw[-1][0] == (_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)
    assert 32760 <= sent_raw[-1][1] <= 32780
    assert 32760 <= sent_raw[-1][2] <= 32800

    sent_raw.clear()
    _default_send_mouse_input("click", user32=u32, sleep_fn=dwell_sleeps.append)
    assert [f for f, _dx, _dy in sent_raw] == [_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP]
    assert len(dwell_sleeps) == 1 and dwell_sleeps[0] >= 0.040

    # 3. CursorController virtual click on norm1000 applies >=40ms pre-hover + >=60ms post-restore wait
    sleeps: list[float] = []
    hw_pos = [100, 100]
    hw_moves: list[tuple[int, int]] = []
    ctrl = CursorController(
        Settings(CURSOR_MODE="virtual", CURSOR_GLIDE_MS=0),
        get_cursor_pos_fn=lambda: (hw_pos[0], hw_pos[1]),
        set_cursor_pos_fn=lambda x, y: (hw_moves.append((x, y)), hw_pos.__setitem__(0, x), hw_pos.__setitem__(1, y)) and True,
        send_mouse_input_fn=lambda *_a, **_kw: None,
        get_virtual_bounds_fn=lambda: (0, 0, 1920, 1080),
        sleep_fn=sleeps.append,
        prepare_target_fn=lambda _px, _py: ("Global and Indian General Knowledge Quiz - Brave", None),
    )

    msg = ctrl.mouse_action("click", x=166, y=515, coord_space="norm1000")
    assert "(319, 556)" in msg or "(318, 556)" in msg
    assert "[norm (166, 515)]" in msg
    assert "Global and Indian General Knowledge Quiz - Brave" in msg
    assert any(s >= 0.040 for s in sleeps)
    assert any(s >= 0.060 for s in sleeps)
    assert (hw_pos[0], hw_pos[1]) == (100, 100)  # restored cleanly after >=60ms dwell


def test_default_prepare_target_activates_unfocused_window_with_thread_attach_and_timing() -> None:
    from vayu.tools.cursor_control import _GA_ROOT, _default_prepare_target

    calls: list[tuple[Any, ...]] = []
    fg_state = {"hwnd": 999}
    sleeps: list[float] = []

    class _FakeKernel32:
        def GetCurrentThreadId(self) -> int:
            return 111

    class _FakeUser32:
        def WindowFromPoint(self, _pt: Any) -> int:
            return 2220

        def GetAncestor(self, hwnd: Any, flag: int) -> int:
            val = getattr(hwnd, "value", hwnd)
            if flag == _GA_ROOT:
                return 222 if int(val) in (2220, 222) else int(val)
            return int(val)

        def GetWindowTextLengthW(self, hwnd: Any) -> int:
            return len("C# Quiz - Brave") if int(getattr(hwnd, "value", hwnd)) == 222 else 0

        def GetWindowTextW(self, _hwnd: Any, buf: Any, _n: int) -> int:
            buf.value = "C# Quiz - Brave"
            return len("C# Quiz - Brave")

        def GetForegroundWindow(self) -> int:
            return fg_state["hwnd"]

        def IsWindow(self, _h: Any) -> bool:
            return True

        def IsIconic(self, _h: Any) -> bool:
            return False

        def AllowSetForegroundWindow(self, dw_pid: int) -> bool:
            calls.append(("AllowSetForegroundWindow", dw_pid))
            return True

        def GetWindowThreadProcessId(self, hwnd: Any, _pid: Any) -> int:
            val = int(getattr(hwnd, "value", hwnd))
            return 333 if val == 999 else 444

        def AttachThreadInput(self, attach: int, to: int, flag: bool) -> bool:
            calls.append(("AttachThreadInput", attach, to, flag))
            return True

        def BringWindowToTop(self, hwnd: Any) -> bool:
            calls.append(("BringWindowToTop", int(getattr(hwnd, "value", hwnd))))
            return True

        def SetForegroundWindow(self, hwnd: Any) -> bool:
            target = int(getattr(hwnd, "value", hwnd))
            calls.append(("SetForegroundWindow", target))
            fg_state["hwnd"] = target
            return True

        def SendMessageW(self, hwnd: Any, msg: int, _w: int, _l: int) -> int:
            calls.append(("SendMessageW", int(getattr(hwnd, "value", hwnd)), msg))
            return 0

    u32 = _FakeUser32()
    k32 = _FakeKernel32()
    title, restore_cb, activated = _default_prepare_target(
        400,
        500,
        sleep_fn=sleeps.append,
        user32=u32,
        kernel32=k32,
        is_own_fn=lambda h: int(h) == 888,
    )
    assert title == "C# Quiz - Brave"
    assert restore_cb is None
    assert activated is True
    assert ("AllowSetForegroundWindow", -1) in calls
    assert ("AttachThreadInput", 111, 333, True) in calls
    assert ("AttachThreadInput", 111, 444, True) in calls
    assert ("BringWindowToTop", 222) in calls
    assert ("SetForegroundWindow", 222) in calls
    assert ("AttachThreadInput", 111, 333, False) in calls
    assert ("AttachThreadInput", 111, 444, False) in calls
    assert sleeps == [0.080]

    # Controller reports window title, pixel coords, focus activation note, 50ms hover + 90ms post dwell
    fg_state["hwnd"] = 999
    ctrl_sleeps: list[float] = []
    ctrl = CursorController(
        Settings(CURSOR_MODE="virtual", CURSOR_GLIDE_MS=0),
        get_cursor_pos_fn=lambda: (50, 50),
        set_cursor_pos_fn=lambda _x, _y: True,
        send_mouse_input_fn=lambda *_a, **_kw: None,
        get_virtual_bounds_fn=lambda: (0, 0, 1920, 1080),
        sleep_fn=ctrl_sleeps.append,
        prepare_target_fn=lambda px, py: _default_prepare_target(
            px, py, sleep_fn=ctrl_sleeps.append, user32=_FakeUser32(), kernel32=k32, is_own_fn=lambda _h: False
        ),
    )
    res = ctrl.mouse_action("click", x=400, y=500, coord_space="pixel")
    assert "C# Quiz - Brave" in res
    assert "(400, 500)" in res
    assert "focus activated" in res
    assert 0.050 in ctrl_sleeps and 0.080 in ctrl_sleeps and 0.090 in ctrl_sleeps
