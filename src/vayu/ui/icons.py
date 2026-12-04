"""Custom crisp QPainter vector icons and animated Vayu state orb widget."""

from __future__ import annotations

import math
from typing import Literal

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

from vayu.ui import theme

OrbState = Literal["ready", "listening", "thinking", "tool", "speaking", "confirm", "error"]


def render_vector_pixmap(
    name: str,
    color: str = theme.TEXT_SECONDARY,
    size: int = 18,
    *,
    dpr: float = 2.0,
) -> QPixmap:
    """Paint a crisp vector icon into a high-DPI `QPixmap` via `QPainter`."""
    px_size = max(16, int(round(size * dpr)))
    pixmap = QPixmap(px_size, px_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    s = float(size)
    c = QColor(color)
    pen = QPen(c, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "orb":
        center = QPointF(s / 2.0, s / 2.0)
        grad = QRadialGradient(center, s * 0.46)
        glow = QColor(color)
        glow.setAlpha(210)
        mid = QColor(color)
        mid.setAlpha(70)
        edge = QColor(color)
        edge.setAlpha(0)
        grad.setColorAt(0.0, glow)
        grad.setColorAt(0.55, mid)
        grad.setColorAt(1.0, edge)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(center, s * 0.45, s * 0.45)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(c, 1.6))
        painter.drawEllipse(center, s * 0.34, s * 0.34)
        painter.setBrush(c)
        painter.drawEllipse(center, s * 0.14, s * 0.14)

    elif name == "mic":
        cap_w = s * 0.28
        cap_h = s * 0.46
        cap_x = (s - cap_w) / 2.0
        cap_y = s * 0.14
        painter.drawRoundedRect(QRectF(cap_x, cap_y, cap_w, cap_h), cap_w / 2.0, cap_w / 2.0)
        arc_rect = QRectF(s * 0.24, s * 0.30, s * 0.52, s * 0.42)
        painter.drawArc(arc_rect, 180 * 16, 180 * 16)
        painter.drawLine(QPointF(s * 0.5, s * 0.72), QPointF(s * 0.5, s * 0.86))
        painter.drawLine(QPointF(s * 0.36, s * 0.86), QPointF(s * 0.64, s * 0.86))

    elif name == "waveform":
        heights = (0.28, 0.58, 0.76, 0.48, 0.32)
        xs = (0.20, 0.35, 0.50, 0.65, 0.80)
        for xf, hf in zip(xs, heights):
            y1 = s * (0.5 - hf / 2.0)
            y2 = s * (0.5 + hf / 2.0)
            painter.drawLine(QPointF(s * xf, y1), QPointF(s * xf, y2))

    elif name == "cursor":
        # Crisp monochrome vector pointer arrow (zero emoji)
        path = QPainterPath()
        path.moveTo(QPointF(s * 0.24, s * 0.16))
        path.lineTo(QPointF(s * 0.24, s * 0.76))
        path.lineTo(QPointF(s * 0.41, s * 0.60))
        path.lineTo(QPointF(s * 0.54, s * 0.85))
        path.lineTo(QPointF(s * 0.65, s * 0.80))
        path.lineTo(QPointF(s * 0.52, s * 0.55))
        path.lineTo(QPointF(s * 0.76, s * 0.55))
        path.closeSubpath()
        painter.setBrush(QColor(c.red(), c.green(), c.blue(), 42))
        painter.drawPath(path)

    elif name == "screen":
        painter.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.48), 2.5, 2.5)
        painter.drawLine(QPointF(s * 0.50, s * 0.68), QPointF(s * 0.50, s * 0.82))
        painter.drawLine(QPointF(s * 0.34, s * 0.82), QPointF(s * 0.66, s * 0.82))
        # Subtle viewfinder brackets
        painter.drawLine(QPointF(s * 0.34, s * 0.36), QPointF(s * 0.42, s * 0.36))
        painter.drawLine(QPointF(s * 0.34, s * 0.36), QPointF(s * 0.34, s * 0.44))
        painter.drawLine(QPointF(s * 0.66, s * 0.52), QPointF(s * 0.58, s * 0.52))
        painter.drawLine(QPointF(s * 0.66, s * 0.52), QPointF(s * 0.66, s * 0.44))

    elif name == "screen_hd":
        painter.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.48), 2.5, 2.5)
        painter.drawLine(QPointF(s * 0.50, s * 0.68), QPointF(s * 0.50, s * 0.82))
        painter.drawLine(QPointF(s * 0.34, s * 0.82), QPointF(s * 0.66, s * 0.82))
        painter.drawEllipse(QPointF(s * 0.50, s * 0.44), s * 0.12, s * 0.12)

    elif name == "brain":
        painter.drawEllipse(QPointF(s * 0.50, s * 0.50), s * 0.32, s * 0.32)
        nodes = (
            (0.50, 0.24),
            (0.28, 0.50),
            (0.72, 0.50),
            (0.38, 0.72),
            (0.62, 0.72),
        )
        painter.drawLine(QPointF(s * 0.50, s * 0.24), QPointF(s * 0.28, s * 0.50))
        painter.drawLine(QPointF(s * 0.50, s * 0.24), QPointF(s * 0.72, s * 0.50))
        painter.drawLine(QPointF(s * 0.28, s * 0.50), QPointF(s * 0.62, s * 0.72))
        painter.drawLine(QPointF(s * 0.72, s * 0.50), QPointF(s * 0.38, s * 0.72))
        painter.setBrush(c)
        for nx, ny in nodes:
            painter.drawEllipse(QPointF(s * nx, s * ny), 1.3, 1.3)

    elif name == "stop":
        painter.setBrush(QColor(c.red(), c.green(), c.blue(), 45))
        painter.drawRoundedRect(QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52), 3.0, 3.0)

    elif name == "memory":
        painter.drawEllipse(QRectF(s * 0.22, s * 0.18, s * 0.56, s * 0.18))
        painter.drawLine(QPointF(s * 0.22, s * 0.27), QPointF(s * 0.22, s * 0.72))
        painter.drawLine(QPointF(s * 0.78, s * 0.27), QPointF(s * 0.78, s * 0.72))
        painter.drawArc(QRectF(s * 0.22, s * 0.40, s * 0.56, s * 0.18), 180 * 16, 180 * 16)
        painter.drawArc(QRectF(s * 0.22, s * 0.63, s * 0.56, s * 0.18), 180 * 16, 180 * 16)

    elif name == "copy":
        painter.drawRoundedRect(QRectF(s * 0.34, s * 0.34, s * 0.44, s * 0.48), 2.0, 2.0)
        painter.drawLine(QPointF(s * 0.24, s * 0.64), QPointF(s * 0.24, s * 0.22))
        painter.drawLine(QPointF(s * 0.24, s * 0.22), QPointF(s * 0.62, s * 0.22))

    elif name == "check":
        painter.drawLine(QPointF(s * 0.22, s * 0.54), QPointF(s * 0.42, s * 0.74))
        painter.drawLine(QPointF(s * 0.42, s * 0.74), QPointF(s * 0.78, s * 0.30))

    elif name == "hide":
        painter.drawLine(QPointF(s * 0.26, s * 0.52), QPointF(s * 0.74, s * 0.52))
        painter.drawLine(QPointF(s * 0.36, s * 0.36), QPointF(s * 0.50, s * 0.24))
        painter.drawLine(QPointF(s * 0.50, s * 0.24), QPointF(s * 0.64, s * 0.36))

    elif name == "maximize":
        # Diagonal opposing expand brackets
        painter.drawLine(QPointF(s * 0.58, s * 0.22), QPointF(s * 0.78, s * 0.22))
        painter.drawLine(QPointF(s * 0.78, s * 0.22), QPointF(s * 0.78, s * 0.42))
        painter.drawLine(QPointF(s * 0.55, s * 0.45), QPointF(s * 0.78, s * 0.22))
        painter.drawLine(QPointF(s * 0.22, s * 0.58), QPointF(s * 0.22, s * 0.78))
        painter.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.42, s * 0.78))
        painter.drawLine(QPointF(s * 0.45, s * 0.55), QPointF(s * 0.22, s * 0.78))

    elif name == "restore":
        # Inward collapse brackets
        painter.drawLine(QPointF(s * 0.56, s * 0.24), QPointF(s * 0.56, s * 0.44))
        painter.drawLine(QPointF(s * 0.56, s * 0.44), QPointF(s * 0.76, s * 0.44))
        painter.drawLine(QPointF(s * 0.56, s * 0.44), QPointF(s * 0.78, s * 0.22))
        painter.drawLine(QPointF(s * 0.24, s * 0.56), QPointF(s * 0.44, s * 0.56))
        painter.drawLine(QPointF(s * 0.44, s * 0.56), QPointF(s * 0.44, s * 0.76))
        painter.drawLine(QPointF(s * 0.44, s * 0.56), QPointF(s * 0.22, s * 0.78))

    elif name == "help":
        # Crisp circle + '?' vector glyph (zero emoji / native font fallback)
        painter.drawEllipse(QPointF(s * 0.50, s * 0.50), s * 0.36, s * 0.36)
        path = QPainterPath()
        path.moveTo(QPointF(s * 0.38, s * 0.38))
        path.cubicTo(
            QPointF(s * 0.38, s * 0.24),
            QPointF(s * 0.62, s * 0.24),
            QPointF(s * 0.62, s * 0.37),
        )
        path.cubicTo(
            QPointF(s * 0.62, s * 0.46),
            QPointF(s * 0.50, s * 0.47),
            QPointF(s * 0.50, s * 0.56),
        )
        painter.drawPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(c)
        painter.drawEllipse(QPointF(s * 0.50, s * 0.69), s * 0.055, s * 0.055)

    elif name == "quick_answer":
        # Crisp monochrome lightning/spark eye glyph for one-press Quick Vision Answer (F9)
        path = QPainterPath()
        path.moveTo(QPointF(s * 0.56, s * 0.14))
        path.lineTo(QPointF(s * 0.28, s * 0.54))
        path.lineTo(QPointF(s * 0.48, s * 0.54))
        path.lineTo(QPointF(s * 0.42, s * 0.86))
        path.lineTo(QPointF(s * 0.72, s * 0.44))
        path.lineTo(QPointF(s * 0.52, s * 0.44))
        path.closeSubpath()
        painter.setBrush(QColor(c.red(), c.green(), c.blue(), 42))
        painter.drawPath(path)

    elif name == "quick_click":
        # Crisp monochrome crosshair target ring for one-press Quick Vision Click (F10)
        center = QPointF(s * 0.50, s * 0.50)
        painter.drawEllipse(center, s * 0.28, s * 0.28)
        painter.drawLine(QPointF(s * 0.50, s * 0.12), QPointF(s * 0.50, s * 0.30))
        painter.drawLine(QPointF(s * 0.50, s * 0.70), QPointF(s * 0.50, s * 0.88))
        painter.drawLine(QPointF(s * 0.12, s * 0.50), QPointF(s * 0.30, s * 0.50))
        painter.drawLine(QPointF(s * 0.70, s * 0.50), QPointF(s * 0.88, s * 0.50))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(c)
        painter.drawEllipse(center, s * 0.09, s * 0.09)

    painter.end()
    return pixmap


def render_vector_icon(name: str, color: str = theme.TEXT_SECONDARY, size: int = 18) -> QIcon:
    """Return a crisp vector `QIcon`."""
    return QIcon(render_vector_pixmap(name, color=color, size=size))


class VayuStateOrb(QWidget):
    """Animated concentric vector orb reflecting Vayu's real-time operational state."""

    _STATE_COLORS: dict[OrbState, str] = {
        "ready": theme.ACCENT_CYAN,
        "listening": theme.ACCENT_CYAN,
        "thinking": theme.STATUS_AMBER,
        "tool": theme.STATUS_AMBER,
        "speaking": theme.STATUS_EMERALD,
        "confirm": theme.STATUS_AMBER,
        "error": theme.STATUS_ROSE,
    }

    def __init__(self, parent: QWidget | None = None, size: int = 32) -> None:
        super().__init__(parent)
        self._state: OrbState = "ready"
        self._phase: float = 0.0
        self.setFixedSize(size, size)

        self._timer = QTimer(self)
        self._timer.setInterval(40)  # ~25 FPS lightweight software paint only while active
        self._timer.timeout.connect(self._advance_phase)

    @property
    def state(self) -> OrbState:
        return self._state

    def set_state(self, state: OrbState) -> None:
        """Update visual orb state cleanly and pause timer when idle."""
        if state == self._state:
            return
        self._state = state
        if state in ("listening", "thinking", "tool", "speaking", "confirm"):
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.0
        self.update()

    def _advance_phase(self) -> None:
        self._phase = (self._phase + 0.18) % (2.0 * math.pi)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        center = QPointF(w / 2.0, h / 2.0)
        base_hex = self._STATE_COLORS.get(self._state, theme.ACCENT_CYAN)
        base_color = QColor(base_hex)

        pulse = 0.5 + 0.5 * math.sin(self._phase)
        outer_r = min(w, h) * (0.42 if self._state == "ready" else (0.39 + 0.07 * pulse))

        grad = QRadialGradient(center, outer_r)
        c_center = QColor(base_color)
        c_center.setAlpha(155 if self._state != "ready" else 90)
        c_edge = QColor(base_color)
        c_edge.setAlpha(0)
        grad.setColorAt(0.0, c_center)
        grad.setColorAt(0.65, QColor(base_color.red(), base_color.green(), base_color.blue(), 40))
        grad.setColorAt(1.0, c_edge)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(center, outer_r, outer_r)

        ring_r = min(w, h) * 0.31
        ring_pen = QPen(base_color, 1.6)
        if self._state in ("thinking", "tool"):
            # Subtle base track + rotating bright arc
            track_color = QColor(base_color)
            track_color.setAlpha(60)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(track_color, 1.6))
            painter.drawEllipse(center, ring_r, ring_r)

            painter.setPen(QPen(base_color, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            rect = QRectF(center.x() - ring_r, center.y() - ring_r, ring_r * 2.0, ring_r * 2.0)
            start_deg = int(math.degrees(self._phase * 2.0) * 16)
            painter.drawArc(rect, -start_deg, 110 * 16)
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(ring_pen)
            painter.drawEllipse(center, ring_r, ring_r)

        if self._state == "speaking":
            ripple_r = ring_r * (1.0 + 0.28 * pulse)
            ripple_color = QColor(base_color)
            ripple_color.setAlpha(int(140 * (1.0 - pulse)))
            painter.setPen(QPen(ripple_color, 1.2))
            painter.drawEllipse(center, ripple_r, ripple_r)

        core_r = min(w, h) * (0.12 if self._state == "ready" else 0.13 + 0.02 * pulse)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(base_color)
        painter.drawEllipse(center, core_r, core_r)
        painter.end()
