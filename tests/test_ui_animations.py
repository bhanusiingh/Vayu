"""Unit tests for Phase 8.7 stealth-protected VayuWaveOverlay and RimGlowController."""

from __future__ import annotations

import os
from typing import Any

import pytest

PySide6 = pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QRect, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from vayu.ui.animations import (  # noqa: E402
    WAVE_PADDING_PX,
    RimGlowController,
    VayuWaveOverlay,
)
from vayu.ui.stealth import StealthResult  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication(["vayu-anim-test", "-platform", "offscreen"])
    yield app


def test_wave_overlay_applies_stealth_before_paint_and_tightly_bounded(qt_app: Any) -> None:
    events: list[tuple[str, Any]] = []

    def fake_register(hwnd: int) -> None:
        events.append(("register", hwnd))

    def fake_styles(hwnd: int, *, click_through: bool = False, no_activate: bool = False) -> int:
        events.append(("styles", click_through, no_activate))
        return 1

    def fake_capture(hwnd: int, *, exclude: bool = True) -> StealthResult:
        events.append(("capture", exclude))
        return StealthResult(applied=True, affinity=17, last_error=0)

    overlay = VayuWaveOverlay(
        capture_exclusion_fn=fake_capture,
        stealth_styles_fn=fake_styles,
        stealth_supported_fn=lambda: True,
        register_hwnd_fn=fake_register,
    )
    try:
        assert overlay.windowTitle() == ""
        assert overlay.toolTip() == ""
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert QApplication.sendEvent(overlay, QEvent(QEvent.Type.ToolTip)) is True

        target = QRect(200, 180, 680, 78)
        started = overlay.trigger_pulse(target)
        qt_app.processEvents()

        assert started is True
        assert overlay.is_active is True
        assert overlay.isVisible() is True
        assert overlay.stealth_result.applied is True
        assert overlay.geometry() == target.adjusted(
            -WAVE_PADDING_PX,
            -WAVE_PADDING_PX,
            WAVE_PADDING_PX,
            WAVE_PADDING_PX,
        )

        # Stealth registration, extended styles, and capture exclusion must run before first show/paint
        kinds = [item[0] for item in events]
        assert "register" in kinds
        assert ("styles", True, True) in events
        assert ("capture", True) in events

        # Rendering onto a transparent QImage must produce visible luminous wave pixels
        img = QImage(overlay.size(), QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        overlay._progress = 0.25
        overlay.render(img)
        non_zero = sum(
            1
            for y in range(0, img.height(), 4)
            for x in range(0, img.width(), 4)
            if img.pixelColor(x, y).alpha() > 0
        )
        assert non_zero > 0

        overlay.stop()
        assert overlay.is_active is False
        assert overlay.isVisible() is False
    finally:
        overlay.stop()
        overlay.close()


def test_wave_overlay_refuses_to_show_or_paint_if_capture_exclusion_fails(qt_app: Any) -> None:
    overlay = VayuWaveOverlay(
        capture_exclusion_fn=lambda _hwnd, exclude=True: StealthResult(
            applied=False,
            affinity=0,
            last_error=8,
            fallback_needed=True,
        ),
        stealth_styles_fn=lambda _hwnd, **_kw: 1,
        stealth_supported_fn=lambda: True,
        register_hwnd_fn=lambda _hwnd: None,
    )
    try:
        started = overlay.trigger_pulse(QRect(120, 120, 680, 78))
        qt_app.processEvents()

        assert started is False
        assert overlay.is_active is False
        assert overlay.isVisible() is False
        assert overlay.isHidden() is True

        # Even if paintEvent were somehow forced without verified exclusion, zero pixels are drawn
        overlay._active = True
        overlay._progress = 0.3
        img = QImage(240, 160, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        overlay.resize(240, 160)
        overlay.render(img)
        assert all(
            img.pixelColor(x, y).alpha() == 0
            for y in range(0, img.height(), 8)
            for x in range(0, img.width(), 8)
        )
    finally:
        overlay.stop()
        overlay.close()


def test_rim_glow_controller_summon_ambient_and_stop(qt_app: Any) -> None:
    rim = RimGlowController()
    redraws: list[int] = []
    rim.redraw_requested.connect(lambda: redraws.append(1))

    assert rim.is_active is False
    assert rim.mode == "idle"

    rim.trigger_summon("#38BDF8")
    assert rim.is_active is True
    assert rim.mode == "summon"
    assert len(redraws) >= 1

    # Queuing ambient during summon must not interrupt summon, and stop_ambient leaves summon intact
    rim.start_ambient("#F59E0B")
    assert rim.mode == "summon"
    rim.stop_ambient()
    assert rim.mode == "summon"

    # Paint active conical gradient rim stroke cleanly onto QImage
    rim._progress = 0.35
    canvas = QImage(320, 80, QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    rim.paint_rim(painter, QRect(0, 0, 320, 80), radius=14.0)
    painter.end()
    lit = sum(
        1
        for x in range(0, canvas.width(), 2)
        if canvas.pixelColor(x, 1).alpha() > 0 or canvas.pixelColor(x, 78).alpha() > 0
    )
    assert lit > 20

    # Ambient mode transitions cleanly when idle
    rim.stop()
    assert rim.is_active is False
    rim.start_ambient("#38BDF8")
    assert rim.is_active is True
    assert rim.mode == "ambient"

    rim.stop()
    assert rim.is_active is False
    assert rim.mode == "idle"
