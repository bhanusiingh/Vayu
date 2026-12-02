"""Stealth-protected virtual cursor overlay rendered exclusively under WDA_EXCLUDEFROMCAPTURE."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from vayu.tools.desktop_control import register_own_hwnd
from vayu.ui.stealth import (
    StealthResult,
    apply_capture_exclusion,
    apply_stealth_window_styles,
    is_stealth_supported,
)

CURSOR_OVERLAY_SIZE = 64
CURSOR_HOTSPOT_OFFSET = 18
CLICK_RIPPLE_DURATION_MS = 220
CURSOR_IDLE_HIDE_MS = 1800
CURSOR_FRAME_MS = 16


def _ease_out_cubic(progress: float) -> float:
    clamped = max(0.0, min(1.0, float(progress)))
    return 1.0 - (1.0 - clamped) ** 3


class VayuCursorOverlay(QWidget):
    """Click-through glowing virtual pointer overlay protected by Ring-3 capture exclusion."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        capture_exclusion_fn: Callable[..., StealthResult] | None = None,
        stealth_styles_fn: Callable[..., int] | None = None,
        stealth_supported_fn: Callable[[], bool] | None = None,
        register_hwnd_fn: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._capture_exclusion_fn = capture_exclusion_fn
        self._stealth_styles_fn = stealth_styles_fn
        self._stealth_supported_fn = stealth_supported_fn
        self._register_hwnd_fn = register_hwnd_fn

        self.setObjectName("VayuCursorOverlay")
        self.setWindowTitle("")
        self.setToolTip("")
        self.setFixedSize(CURSOR_OVERLAY_SIZE, CURSOR_OVERLAY_SIZE)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._stealth_result: StealthResult = StealthResult(applied=False)
        self._ripple_active: bool = False
        self._ripple_progress: float = 0.0
        self._ripple_elapsed = QElapsedTimer()
        self._ripple_timer = QTimer(self)
        self._ripple_timer.setInterval(CURSOR_FRAME_MS)
        self._ripple_timer.timeout.connect(self._on_ripple_tick)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(CURSOR_IDLE_HIDE_MS)
        self._idle_timer.timeout.connect(self.hide_immediately)

    @property
    def stealth_result(self) -> StealthResult:
        return self._stealth_result

    @property
    def is_ripple_active(self) -> bool:
        return self._ripple_active

    def _is_stealth_required(self) -> bool:
        fn = self._stealth_supported_fn or is_stealth_supported
        return bool(fn())

    def _apply_and_verify_stealth(self) -> bool:
        hwnd = int(self.winId())
        if hwnd:
            reg_fn = self._register_hwnd_fn or register_own_hwnd
            reg_fn(hwnd)
            styles_fn = self._stealth_styles_fn or apply_stealth_window_styles
            styles_fn(hwnd, click_through=True, no_activate=True)
            cap_fn = self._capture_exclusion_fn or apply_capture_exclusion
            res = cap_fn(hwnd, exclude=True)
        else:
            res = StealthResult(applied=False)
        self._stealth_result = res
        if self._is_stealth_required() and not res.applied:
            return False
        return True

    def event(self, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTip:
            event.accept()
            return True
        return super().event(event)

    def _position_and_show(self, x: int, y: int) -> bool:
        self.move(int(x) - CURSOR_HOTSPOT_OFFSET, int(y) - CURSOR_HOTSPOT_OFFSET)
        if not self._apply_and_verify_stealth():
            self.hide_immediately()
            return False
        if not self.isVisible():
            self.show()
            self.raise_()
            if self._is_stealth_required() and not self._apply_and_verify_stealth():
                self.hide_immediately()
                return False
        else:
            self.raise_()
        self._idle_timer.start(CURSOR_IDLE_HIDE_MS)
        self.update()
        return True

    def show_at(self, x: int, y: int) -> bool:
        """Position virtual pointer hotspot at global `(x, y)` under capture exclusion."""
        return self._position_and_show(x, y)

    def trigger_click(self, x: int, y: int) -> bool:
        """Show virtual pointer at `(x, y)` and animate a 220ms cyan click ripple."""
        if not self._position_and_show(x, y):
            return False
        self._ripple_active = True
        self._ripple_progress = 0.0
        self._ripple_elapsed.start()
        self._ripple_timer.start(CURSOR_FRAME_MS)
        self.update()
        return True

    def hide_immediately(self) -> None:
        """Stop all animation/idle timers and hide the virtual cursor overlay."""
        if self._ripple_timer.isActive():
            self._ripple_timer.stop()
        if self._idle_timer.isActive():
            self._idle_timer.stop()
        self._ripple_active = False
        self._ripple_progress = 0.0
        self.hide()

    def _on_ripple_tick(self) -> None:
        if not self._ripple_active:
            self._ripple_timer.stop()
            return
        progress = self._ripple_elapsed.elapsed() / float(CLICK_RIPPLE_DURATION_MS)
        if progress >= 1.0:
            self._ripple_active = False
            self._ripple_progress = 0.0
            self._ripple_timer.stop()
        else:
            self._ripple_progress = progress
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        _ = event
        if not self.isVisible():
            return
        if self._is_stealth_required() and not self._stealth_result.applied:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        hx = float(CURSOR_HOTSPOT_OFFSET)
        hy = float(CURSOR_HOTSPOT_OFFSET)

        if self._ripple_active:
            eased = _ease_out_cubic(self._ripple_progress)
            alpha = max(0, int(round(220.0 * (1.0 - eased))))
            radius = 4.0 + 18.0 * eased
            ring_color = QColor("#38BDF8")
            ring_color.setAlpha(alpha)
            core_color = QColor("#E0F2FE")
            core_color.setAlpha(int(round(alpha * 0.85)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(ring_color, 3.0 - 1.5 * eased))
            painter.drawEllipse(QPointF(hx, hy), radius + 1.2, radius + 1.2)
            painter.setPen(QPen(core_color, 1.5))
            painter.drawEllipse(QPointF(hx, hy), radius, radius)

        arrow = QPainterPath()
        arrow.moveTo(hx, hy)
        arrow.lineTo(hx, hy + 22.0)
        arrow.lineTo(hx + 6.0, hy + 16.5)
        arrow.lineTo(hx + 10.5, hy + 25.0)
        arrow.lineTo(hx + 14.0, hy + 23.2)
        arrow.lineTo(hx + 9.5, hy + 14.5)
        arrow.lineTo(hx + 17.0, hy + 13.5)
        arrow.closeSubpath()

        halo = QColor("#38BDF8")
        halo.setAlpha(110)
        painter.setPen(QPen(halo, 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(arrow)

        painter.setPen(QPen(QColor("#E0F2FE"), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QColor("#38BDF8"))
        painter.drawPath(arrow)
        painter.end()
