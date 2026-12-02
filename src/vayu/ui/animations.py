"""Stealth-protected luminous summon wave and rim-glow animation engine for Vayu HUD."""

from __future__ import annotations

import math
from typing import Any, Callable, Literal

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QWidget

from vayu.tools.desktop_control import register_own_hwnd
from vayu.ui.stealth import (
    StealthResult,
    apply_capture_exclusion,
    apply_stealth_window_styles,
    is_stealth_supported,
)

WAVE_PADDING_PX = 90
WAVE_DURATION_MS = 420
RIM_DURATION_MS = 680
AMBIENT_RIM_CYCLE_MS = 1800
ANIM_FRAME_MS = 16


def _ease_out_cubic(progress: float) -> float:
    clamped = max(0.0, min(1.0, float(progress)))
    return 1.0 - (1.0 - clamped) ** 3


class VayuWaveOverlay(QWidget):
    """Tightly bounded, click-through luminous shockwave overlay under Ring-3 capture exclusion."""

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

        self.setObjectName("VayuWaveOverlay")
        self.setWindowTitle("")
        self.setToolTip("")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._target_rect: QRect = QRect()
        self._color: QColor = QColor("#38BDF8")
        self._progress: float = 0.0
        self._active: bool = False
        self._stealth_result: StealthResult = StealthResult(applied=False)
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(ANIM_FRAME_MS)
        self._timer.timeout.connect(self._on_tick)

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def progress(self) -> float:
        return self._progress

    @property
    def stealth_result(self) -> StealthResult:
        return self._stealth_result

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
            result = cap_fn(hwnd, exclude=True)
        else:
            result = StealthResult(applied=False)

        self._stealth_result = result
        if self._is_stealth_required() and not result.applied:
            return False
        return True

    def event(self, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTip:
            event.accept()
            return True
        return super().event(event)

    def trigger_pulse(self, target_rect: QRect, color_hex: str = "#38BDF8") -> bool:
        """Verify Ring-3 capture exclusion, then radiate a 420ms outer luminous wave."""
        self.stop()
        if not target_rect.isValid() or target_rect.width() <= 0 or target_rect.height() <= 0:
            return False

        self._target_rect = QRect(target_rect)
        self._color = QColor(color_hex)
        padded = self._target_rect.adjusted(
            -WAVE_PADDING_PX,
            -WAVE_PADDING_PX,
            WAVE_PADDING_PX,
            WAVE_PADDING_PX,
        )
        screen = (
            QGuiApplication.screenAt(self._target_rect.center())
            or QGuiApplication.primaryScreen()
        )
        if screen is not None:
            avail = screen.availableGeometry()
            if padded.top() < avail.top() <= self._target_rect.top():
                padded.setTop(avail.top())
        self.setGeometry(padded)

        # Hard Zero-Leak Gate before showing or painting a single frame
        if not self._apply_and_verify_stealth():
            self.stop()
            return False

        self._progress = 0.0
        self._active = True
        self._elapsed.start()
        self.show()
        self.raise_()

        # Re-verify exclusion once DWM/native surface is shown on Windows
        if self._is_stealth_required() and not self._apply_and_verify_stealth():
            self.stop()
            return False

        self._timer.start(ANIM_FRAME_MS)
        self.update()
        return True

    def stop(self) -> None:
        """Immediately halt the wave timer, reset progress, and hide overlay."""
        if self._timer.isActive():
            self._timer.stop()
        self._active = False
        self._progress = 0.0
        self.hide()

    def _on_tick(self) -> None:
        if not self._active:
            self._timer.stop()
            return
        progress = self._elapsed.elapsed() / float(WAVE_DURATION_MS)
        if progress >= 1.0:
            self.stop()
            return
        self._progress = progress
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        _ = event
        if not self._active:
            return
        if self._is_stealth_required() and not self._stealth_result.applied:
            return

        eased = _ease_out_cubic(self._progress)
        fade_in = min(1.0, self._progress / 0.16) if self._progress < 0.16 else 1.0
        fade_out = max(0.0, (1.0 - eased) ** 1.35)
        envelope = fade_in * fade_out
        if envelope <= 0.01:
            return

        geom = self.geometry()
        origin_x = float(self._target_rect.x() - geom.x())
        origin_y = float(self._target_rect.y() - geom.y())
        base = QRectF(
            origin_x,
            origin_y,
            float(self._target_rect.width()),
            float(self._target_rect.height()),
        )
        expand = 2.0 + eased * float(WAVE_PADDING_PX - 14)
        wave_rect = base.adjusted(-expand, -expand, expand, expand)
        corner_radius = 14.0 + expand * 0.48

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Layer 1: Wide soft radial-style sky halo bloom
        bloom_color = QColor("#0EA5E9")
        bloom_color.setAlpha(int(round(68.0 * envelope)))
        bloom_pen = QPen(
            bloom_color,
            13.0 - 5.5 * eased,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(bloom_pen)
        painter.drawRoundedRect(wave_rect, corner_radius, corner_radius)

        # Layer 2: Trailing harmonic inner ripple
        inner_expand = max(1.0, expand * 0.56)
        inner_rect = base.adjusted(-inner_expand, -inner_expand, inner_expand, inner_expand)
        inner_radius = 14.0 + inner_expand * 0.45
        inner_color = QColor(self._color)
        inner_color.setAlpha(int(round(105.0 * envelope)))
        painter.setPen(QPen(inner_color, 1.4))
        painter.drawRoundedRect(inner_rect, inner_radius, inner_radius)

        # Layer 3: Primary crisp cyan -> ice-blue arc/ring ripple
        core_color = QColor("#E0F2FE")
        core_color.setAlpha(int(round(215.0 * envelope)))
        primary_pen = QPen(
            core_color,
            2.6 - 1.3 * eased,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(primary_pen)
        painter.drawRoundedRect(wave_rect, corner_radius, corner_radius)

        accent_color = QColor(self._color)
        accent_color.setAlpha(int(round(170.0 * envelope)))
        painter.setPen(QPen(accent_color, max(1.0, 4.2 - 2.2 * eased)))
        painter.drawRoundedRect(
            wave_rect.adjusted(-1.5, -1.5, 1.5, 1.5),
            corner_radius + 1.5,
            corner_radius + 1.5,
        )
        painter.end()


class RimGlowController(QObject):
    """Drives a 680ms rotating QConicalGradient rim trace or subtle ambient pulse on VayuHUD."""

    redraw_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._mode: Literal["idle", "summon", "ambient"] = "idle"
        self._progress: float = 0.0
        self._primary_color: QColor = QColor("#38BDF8")
        self._core_color: QColor = QColor("#E0F2FE")
        self._pending_ambient_hex: str | None = None
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(ANIM_FRAME_MS)
        self._timer.timeout.connect(self._on_tick)

    @property
    def is_active(self) -> bool:
        return self._mode != "idle"

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def progress(self) -> float:
        return self._progress

    def trigger_summon(self, color_hex: str = "#38BDF8") -> None:
        """Start the 680ms traveling neon border sweep around the HUD card."""
        self._mode = "summon"
        self._progress = 0.0
        self._primary_color = QColor(color_hex)
        self._core_color = QColor("#E0F2FE")
        self._elapsed.start()
        if not self._timer.isActive():
            self._timer.start(ANIM_FRAME_MS)
        self.redraw_requested.emit()

    def start_ambient(self, color_hex: str = "#38BDF8") -> None:
        """Pulse border gently during active voice listening or Click-to-Write mode."""
        if self._mode == "summon":
            self._pending_ambient_hex = color_hex
            return
        self._mode = "ambient"
        self._primary_color = QColor(color_hex)
        self._progress = 0.0
        self._elapsed.start()
        if not self._timer.isActive():
            self._timer.start(ANIM_FRAME_MS)
        self.redraw_requested.emit()

    def stop_ambient(self) -> None:
        """Stop ambient pulse cleanly without interrupting a summon sweep."""
        self._pending_ambient_hex = None
        if self._mode == "ambient":
            self.stop()

    def stop(self) -> None:
        """Halt rim glow immediately and return border to crisp 1px static frame."""
        if self._timer.isActive():
            self._timer.stop()
        self._mode = "idle"
        self._progress = 0.0
        self._pending_ambient_hex = None
        self.redraw_requested.emit()

    def _on_tick(self) -> None:
        if self._mode == "summon":
            progress = self._elapsed.elapsed() / float(RIM_DURATION_MS)
            if progress >= 1.0:
                pending = self._pending_ambient_hex
                self._pending_ambient_hex = None
                if pending:
                    self._mode = "idle"
                    self.start_ambient(pending)
                    return
                self.stop()
                return
            self._progress = progress
            self.redraw_requested.emit()
        elif self._mode == "ambient":
            self._progress = (self._elapsed.elapsed() % AMBIENT_RIM_CYCLE_MS) / float(
                AMBIENT_RIM_CYCLE_MS
            )
            self.redraw_requested.emit()
        else:
            self._timer.stop()

    def paint_rim(
        self,
        painter: QPainter,
        rect: QRect | QRectF,
        *,
        radius: float = 14.0,
    ) -> None:
        """Paint active conical gradient or ambient rim stroke along the rounded HUD perimeter."""
        if self._mode == "idle":
            return

        rim_rect = QRectF(rect).adjusted(1.0, 1.0, -1.0, -1.0)
        if rim_rect.width() <= 4.0 or rim_rect.height() <= 4.0:
            return

        path = QPainterPath()
        if radius > 0.5:
            path.addRoundedRect(rim_rect, radius, radius)
        else:
            path.addRect(rim_rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self._mode == "summon":
            eased = _ease_out_cubic(self._progress)
            if self._progress < 0.12:
                fade = min(1.0, self._progress / 0.12)
            elif self._progress > 0.65:
                fade = max(0.0, (1.0 - self._progress) / 0.35)
            else:
                fade = 1.0

            angle_deg = 90.0 - 360.0 * eased
            grad = QConicalGradient(rim_rect.center(), angle_deg)

            lead = QColor(self._core_color)
            lead.setAlpha(int(round(245.0 * fade)))
            cyan = QColor(self._primary_color)
            cyan.setAlpha(int(round(220.0 * fade)))
            deep = QColor("#0EA5E9")
            deep.setAlpha(int(round(125.0 * fade)))
            tail = QColor("#0EA5E9")
            tail.setAlpha(0)
            pre = QColor(self._primary_color)
            pre.setAlpha(int(round(150.0 * fade)))

            grad.setColorAt(0.00, lead)
            grad.setColorAt(0.10, cyan)
            grad.setColorAt(0.28, deep)
            grad.setColorAt(0.46, tail)
            grad.setColorAt(0.93, tail)
            grad.setColorAt(1.00, pre)

            halo_pen = QPen(QBrush(grad), 3.4)
            painter.setOpacity(0.42)
            painter.setPen(halo_pen)
            painter.drawPath(path)

            core_pen = QPen(QBrush(grad), 1.8)
            painter.setOpacity(1.0)
            painter.setPen(core_pen)
            painter.drawPath(path)
        else:
            pulse = 0.25 + 0.50 * (0.5 - 0.5 * math.cos(2.0 * math.pi * self._progress))
            angle_deg = 90.0 - 360.0 * self._progress
            grad = QConicalGradient(rim_rect.center(), angle_deg)
            bright = QColor(self._primary_color)
            bright.setAlpha(int(round(210.0 * pulse)))
            soft = QColor(self._primary_color)
            soft.setAlpha(int(round(70.0 * pulse)))
            grad.setColorAt(0.0, bright)
            grad.setColorAt(0.5, soft)
            grad.setColorAt(1.0, bright)
            painter.setPen(QPen(QBrush(grad), 1.6))
            painter.drawPath(path)

        painter.restore()
