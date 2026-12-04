"""Always-on-top, low-RAM floating Spotlight/Raycast-style Windows 11 HUD for Vayu."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
import weakref
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
)
from shiboken6 import isValid as _qt_is_valid
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from vayu.tools.desktop_control import (
    capture_current_external_window,
    register_own_hwnd,
)
from vayu.ui import theme
from vayu.ui.animations import RimGlowController, VayuWaveOverlay
from vayu.ui.controller import VayuUIController
from vayu.ui.cursor_overlay import VayuCursorOverlay
from vayu.ui.flow_layout import FlowLayout
from vayu.ui.hotkeys import format_hotkey_label
from vayu.ui.icons import VayuStateOrb, render_vector_icon
from vayu.ui.markdown_blocks import (
    CodeBlockCard,
    markdown_prose_to_html,
    parse_response_blocks,
    soft_break_long_tokens,
)
from vayu.ui.stealth import (
    MA_NOACTIVATE,
    StealthResult,
    WM_MOUSEACTIVATE,
    apply_stealth_to_widget,
    apply_stealth_window_styles,
    enforce_topmost,
    show_window_no_activate,
)


class _TurnDisplayWidget(QWidget):
    """Progressive single conversation turn: user bubble, status pills, thinking & response cards."""

    def __init__(self, user_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._raw_assistant = ""
        self._raw_thinking = ""
        self._segment_widgets: list[tuple[str, str, QWidget]] = []  # (kind, lang, widget)
        self._render_dirty = False
        self._max_content_w: int = theme.HUD_WIDTH - 48

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(35)
        self._render_timer.timeout.connect(self._flush_render)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 8)
        root.setSpacing(6)

        # User right-aligned slate bubble
        user_row = QHBoxLayout()
        user_row.setContentsMargins(24, 0, 0, 0)
        user_row.addStretch(1)
        self._user_bubble = QFrame(self)
        self._user_bubble.setObjectName("VayuUserBubble")
        self._user_bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        ub_layout = QHBoxLayout(self._user_bubble)
        ub_layout.setContentsMargins(10, 6, 10, 6)
        self._user_lbl = QLabel(soft_break_long_tokens(user_text), self._user_bubble)
        self._user_lbl.setObjectName("VayuUserText")
        self._user_lbl.setWordWrap(True)
        self._user_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ub_layout.addWidget(self._user_lbl)
        user_row.addWidget(self._user_bubble)
        root.addLayout(user_row)

        # Wrapping inline badge container (Fast-Path / Tool / Vision)
        self._pills_widget = QWidget(self)
        self._pills_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._pills_layout = FlowLayout(self._pills_widget, margin=0, h_spacing=6, v_spacing=4)
        self._pills_widget.hide()
        root.addWidget(self._pills_widget)

        # Optional deep thinking note
        self._thinking_lbl = QLabel("", self)
        self._thinking_lbl.setObjectName("VayuThinkingLabel")
        self._thinking_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._thinking_lbl.setWordWrap(True)
        self._thinking_lbl.hide()
        root.addWidget(self._thinking_lbl)

        # Dynamic assistant response stack (prose QLabels + CodeBlockCards)
        self._resp_widget = QWidget(self)
        self._resp_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._resp_layout = QVBoxLayout(self._resp_widget)
        self._resp_layout.setContentsMargins(0, 0, 0, 0)
        self._resp_layout.setSpacing(6)
        root.addWidget(self._resp_widget)
        self.set_max_content_width(self._max_content_w)

    def set_max_content_width(self, width: int) -> None:
        w = max(160, int(width))
        self._max_content_w = w
        self.setMaximumWidth(w)
        self._user_bubble.setMaximumWidth(max(120, w - 24))
        self._user_lbl.setMaximumWidth(max(100, w - 46))
        self._pills_widget.setMaximumWidth(w)
        self._thinking_lbl.setMaximumWidth(w)
        self._resp_widget.setMaximumWidth(w)
        for _kind, _lang, seg_w in self._segment_widgets:
            seg_w.setMaximumWidth(w)
        for pill in self._pills_widget.findChildren(QLabel):
            pill.setMaximumWidth(max(120, w - 4))
        self._pills_layout.invalidate()
        self._pills_widget.updateGeometry()

    @property
    def assistant_text(self) -> str:
        return self._raw_assistant

    def add_pill(self, text: str, accent: str) -> None:
        pill = QLabel(soft_break_long_tokens(text), self._pills_widget)
        pill.setWordWrap(True)
        pill.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        pill.setMaximumWidth(max(120, self._max_content_w - 4))
        pill.setStyleSheet(
            f"background-color: {theme.BG_ELEVATED}; color: {accent}; "
            f"border: 1px solid {accent}; border-radius: 6px; "
            f"font-size: 11px; font-weight: 600; padding: 2px 7px;"
        )
        self._pills_layout.addWidget(pill)
        self._pills_widget.show()
        self._pills_layout.invalidate()
        self._pills_widget.updateGeometry()

    def append_thinking(self, delta: str) -> None:
        self._raw_thinking += delta
        preview = " ".join(self._raw_thinking.split())
        if len(preview) > 220:
            preview = "..." + preview[-217:]
        self._thinking_lbl.setText(f"Thinking: {soft_break_long_tokens(preview)}")
        self._thinking_lbl.show()

    def append_content(self, delta: str) -> None:
        self._raw_assistant += delta
        self._render_dirty = True
        if not self._render_timer.isActive():
            self._render_timer.start()

    def finalize(self) -> None:
        if self._render_timer.isActive():
            self._render_timer.stop()
        if self._render_dirty or (self._raw_assistant and not self._segment_widgets):
            self._flush_render()

    def _flush_render(self) -> None:
        self._render_dirty = False
        segments = parse_response_blocks(self._raw_assistant)
        if not segments:
            return

        # Reconcile existing segment widgets incrementally to minimize churn while streaming
        for idx, seg in enumerate(segments):
            if idx < len(self._segment_widgets):
                existing_kind, existing_lang, widget = self._segment_widgets[idx]
                if existing_kind == seg.kind:
                    if seg.kind == "prose" and isinstance(widget, QLabel):
                        widget.setText(markdown_prose_to_html(seg.text))
                        widget.setMaximumWidth(self._max_content_w)
                        continue
                    if seg.kind == "code" and isinstance(widget, CodeBlockCard):
                        widget.set_code(seg.text, seg.language or existing_lang)
                        widget.setMaximumWidth(self._max_content_w)
                        self._segment_widgets[idx] = ("code", seg.language, widget)
                        continue
                # Type changed (rare); rebuild tail cleanly from idx onward
                self._clear_segments_from(idx)

            if seg.kind == "prose":
                lbl = QLabel(markdown_prose_to_html(seg.text), self._resp_widget)
                lbl.setObjectName("VayuProseLabel")
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                lbl.setMaximumWidth(self._max_content_w)
                lbl.setWordWrap(True)
                lbl.setTextFormat(Qt.TextFormat.RichText)
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self._resp_layout.addWidget(lbl)
                self._segment_widgets.append(("prose", "", lbl))
            else:
                card = CodeBlockCard(seg.text, language=seg.language or "Code", parent=self._resp_widget)
                card.setMaximumWidth(self._max_content_w)
                self._resp_layout.addWidget(card)
                self._segment_widgets.append(("code", seg.language, card))

        if len(self._segment_widgets) > len(segments):
            self._clear_segments_from(len(segments))

    def _clear_segments_from(self, start_idx: int) -> None:
        while len(self._segment_widgets) > start_idx:
            _, _, widget = self._segment_widgets.pop()
            self._resp_layout.removeWidget(widget)
            widget.deleteLater()


class _SuppressNativeTooltipFilter(QObject):
    """Intercept all native Qt `ToolTip` popups on HUD widgets and drive inline hover hints."""

    def __init__(self, hud: VayuHUD) -> None:
        super().__init__(hud)
        self._hud_ref: weakref.ref[VayuHUD] = weakref.ref(hud)
        self._watched: weakref.WeakSet[QObject] = weakref.WeakSet()

    def mark_watched(self, obj: QObject) -> None:
        self._watched.add(obj)

    def is_watched(self, obj: QObject) -> bool:
        return obj in self._watched

    def _is_hud_widget(self, hud: VayuHUD, obj: QObject) -> bool:
        if obj is hud:
            return True
        if isinstance(obj, QWidget):
            return obj.window() is hud or hud.isAncestorOf(obj)
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        try:
            hud = self._hud_ref()
            if hud is None or not _qt_is_valid(hud) or not _qt_is_valid(watched):
                return False
            if not self._is_hud_widget(hud, watched):
                return False
            ev_type = event.type()
            if ev_type == QEvent.Type.ToolTip:
                return True
            if ev_type == QEvent.Type.MouseButtonPress:
                if watched is getattr(hud, "_input", None) and hud.is_no_activate_mode:
                    hud.set_ghost_typing_active(not hud.is_ghost_typing_active)
                    return True
                if hud.is_ghost_typing_active:
                    hud.set_ghost_typing_active(False)
            if ev_type == QEvent.Type.ChildAdded:
                child = event.child() if hasattr(event, "child") else None
                if isinstance(child, QWidget) and _qt_is_valid(child) and child not in self._watched:
                    hud._install_filter_on_tree(child)
            elif ev_type == QEvent.Type.Enter and isinstance(watched, QWidget):
                hint = watched.property("vayu_hint")
                if isinstance(hint, str) and hint:
                    hud._show_inline_hint(hint, source=watched)
            elif ev_type == QEvent.Type.Leave and isinstance(watched, QWidget):
                if watched.property("vayu_hint"):
                    hud._clear_inline_hint(source=watched)
            return False
        except RuntimeError:
            return False


class _HudRimFrame(QFrame):
    """Rounded HUD container that paints stealth-protected luminous rim glow along its perimeter."""

    def __init__(self, rim_glow: RimGlowController, parent: QWidget) -> None:
        super().__init__(parent)
        self._rim_glow = rim_glow

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._rim_glow.is_active:
            painter = QPainter(self)
            is_full = self.property("fullscreen") == "true"
            is_opaque = self.property("opaque_fallback") == "true"
            radius = 0.0 if (is_full or is_opaque) else float(theme.HUD_CORNER_RADIUS)
            self._rim_glow.paint_rim(painter, self.rect(), radius=radius)
            painter.end()


class VayuHUD(QWidget):
    """Frameless floating dark HUD with progressive disclosure and luminous stealth summon."""

    def __init__(
        self,
        controller: VayuUIController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._deep_think_active = False
        self._is_speaking = False
        self._pending_confirm_id: str | None = None
        self._turns: list[_TurnDisplayWidget] = []
        self._drag_offset: QPoint | None = None
        self._user_dragged = False
        self._user_repositioned = False
        self._last_drag_pos: QPoint | None = None
        self._was_visible_before_capture = False
        self._is_fullscreen = False
        self._is_shortcuts_open = False
        self._compact_geometry: QRect | None = None
        self._click_banner_active = False
        self._ghost_typing_active = False
        self._active_inline_hint = ""
        self._hovered_hint_ref: weakref.ref[QWidget] | None = None
        self._shortcut_dots: list[tuple[tuple[str, ...], QLabel]] = []
        self._hotkey_diagnostics: dict[str, dict[str, str]] = {
            "registered": {},
            "failed": {},
        }

        self.setObjectName("VayuHudRoot")
        self.setWindowTitle(str(self.controller.settings.HUD_STEALTH_WINDOW_TITLE))
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if self._is_no_activate_mode():
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if self._is_no_activate_mode():
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowOpacity(float(self.controller.settings.HUD_OPACITY))

        self._stealth_result: StealthResult = StealthResult(applied=False)
        self._click_through: bool = False
        keepalive_ms = max(
            0, int(getattr(self.controller.settings, "HUD_TOPMOST_KEEPALIVE_MS", 180))
        )
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(keepalive_ms if keepalive_ms > 0 else 180)
        self._topmost_timer.timeout.connect(self._on_topmost_tick)

        self._rim_glow = RimGlowController(self)
        self._wave_overlay = VayuWaveOverlay()
        self._cursor_overlay = VayuCursorOverlay()
        self._opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._opacity_anim.setDuration(220)
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim = QPropertyAnimation(self, b"pos", self)
        self._pos_anim.setDuration(220)
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.setFixedWidth(theme.HUD_WIDTH)
        self.setStyleSheet(theme.build_hud_stylesheet())

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._container = _HudRimFrame(self._rim_glow, self)
        self._container.setObjectName("VayuHudContainer")
        self._rim_glow.redraw_requested.connect(self._container.update)
        outer.addWidget(self._container)

        main_layout = QVBoxLayout(self._container)
        main_layout.setContentsMargins(14, 6, 12, 6)
        main_layout.setSpacing(4)
        self._main_layout = main_layout

        # --- Compact Top Bar ---
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 1, 0, 1)
        top_bar.setSpacing(4)

        self._orb = VayuStateOrb(self._container, size=28)
        top_bar.addWidget(self._orb)

        cfg = self.controller.settings
        is_single = str(getattr(cfg, "HOTKEY_PROFILE", "single_key")).strip().lower() != "legacy"
        ptt_hint = format_hotkey_label(cfg.HOTKEY_PTT if is_single else cfg.HUD_PTT_HOTKEY)
        vision_hint = format_hotkey_label(
            cfg.HOTKEY_QUICK_VISION if is_single else cfg.HUD_VISION_HOTKEY
        )
        click_hint = format_hotkey_label(cfg.HOTKEY_QUICK_CLICK)
        hide_hint = format_hotkey_label(cfg.HOTKEY_TOGGLE_HUD if is_single else cfg.HUD_HOTKEY)

        self._input = QLineEdit(self._container)
        self._input.setObjectName("VayuCommandInput")
        self._input.setProperty("ghost_typing", "false")
        if self._is_no_activate_mode():
            self._input.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._input.setPlaceholderText(
                f"Click to Ghost-Type, {ptt_hint} voice, {vision_hint} answer, {click_hint} click..."
            )
        else:
            self._input.setPlaceholderText(f"Ask Vayu, run a command, or press {ptt_hint} to speak...")
        self._input.returnPressed.connect(self._on_input_submit)
        top_bar.addWidget(self._input, 1)

        self._ptt_btn = self._make_icon_btn(
            "mic",
            f"Push-to-Talk · {ptt_hint}",
            theme.ACCENT_CYAN,
        )
        self._ptt_btn.clicked.connect(self.controller.start_ptt_async)
        top_bar.addWidget(self._ptt_btn)

        self._hands_free_btn = self._make_icon_btn(
            "waveform",
            "Hands-Free Wake Word · Toggle",
            theme.TEXT_SECONDARY,
            checkable=True,
        )
        self._hands_free_btn.clicked.connect(self.controller.toggle_hands_free)
        top_bar.addWidget(self._hands_free_btn)

        self._quick_vision_btn = self._make_icon_btn(
            "quick_answer",
            f"Quick Answer · {vision_hint} (Zero Focus Loss)",
            theme.ACCENT_CYAN,
        )
        self._quick_vision_btn.clicked.connect(self.controller.quick_vision_answer_async)
        top_bar.addWidget(self._quick_vision_btn)

        self._quick_click_btn = self._make_icon_btn(
            "quick_click",
            f"Quick Click · {click_hint} (Auto-Select Option)",
            theme.TEXT_SECONDARY,
        )
        self._quick_click_btn.clicked.connect(self.controller.quick_vision_click_async)
        top_bar.addWidget(self._quick_click_btn)

        self._screen_btn = self._make_icon_btn(
            "screen",
            f"Screen Vision · {vision_hint} (Shift = HD)",
            theme.TEXT_SECONDARY,
        )
        self._screen_btn.clicked.connect(self._on_screen_btn_clicked)
        top_bar.addWidget(self._screen_btn)

        self._cursor_btn = self._make_icon_btn(
            "cursor",
            "Cursor: Vayu (Virtual Stealth) · Click to switch to Real",
            theme.ACCENT_CYAN,
        )
        self._cursor_btn.clicked.connect(self.controller.toggle_cursor_mode)
        top_bar.addWidget(self._cursor_btn)

        self._deep_btn = self._make_icon_btn(
            "brain",
            "Deep Think Mode · /deep",
            theme.TEXT_SECONDARY,
            checkable=True,
        )
        self._deep_btn.clicked.connect(self._on_toggle_deep)
        top_bar.addWidget(self._deep_btn)

        self._stop_btn = self._make_icon_btn(
            "stop",
            "Stop Speech · Esc",
            theme.TEXT_MUTED,
        )
        self._stop_btn.clicked.connect(self.controller.stop_speaking)
        top_bar.addWidget(self._stop_btn)

        self._help_btn = self._make_icon_btn(
            "help",
            "Shortcuts Panel · F1",
            theme.TEXT_SECONDARY,
            checkable=True,
        )
        self._help_btn.clicked.connect(self.toggle_shortcuts)
        top_bar.addWidget(self._help_btn)

        self._fullscreen_btn = self._make_icon_btn(
            "maximize",
            "Full Screen · F11",
            theme.TEXT_SECONDARY,
        )
        self._fullscreen_btn.clicked.connect(self.toggle_fullscreen)
        top_bar.addWidget(self._fullscreen_btn)

        self._hide_btn = self._make_icon_btn(
            "hide",
            f"Hide HUD · {hide_hint}",
            theme.TEXT_SECONDARY,
        )
        self._hide_btn.clicked.connect(self.hide_to_tray)
        top_bar.addWidget(self._hide_btn)

        main_layout.addLayout(top_bar)

        self._click_banner = QLabel("", self._container)
        self._click_banner.setObjectName("VayuClickBanner")
        self._click_banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._click_banner.setWordWrap(True)
        self._click_banner.hide()
        main_layout.addWidget(self._click_banner)

        self._fullscreen_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        self._fullscreen_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._fullscreen_shortcut.activated.connect(self.toggle_fullscreen)

        self._shortcuts_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F1), self)
        self._shortcuts_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcuts_shortcut.activated.connect(self.toggle_shortcuts)

        # --- Expandable Conversation Section ---
        self._body_divider = QFrame(self._container)
        self._body_divider.setObjectName("VayuDivider")
        self._body_divider.hide()
        main_layout.addWidget(self._body_divider)

        self._scroll = QScrollArea(self._container)
        self._scroll.setObjectName("VayuBodyScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._body_content = QWidget(self._scroll)
        self._body_content.setObjectName("VayuBodyContent")
        self._body_content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._body_layout = QVBoxLayout(self._body_content)
        self._body_layout.setContentsMargins(2, 4, 6, 4)
        self._body_layout.setSpacing(6)
        self._body_layout.addStretch(1)
        self._scroll.setWidget(self._body_content)
        self._scroll.hide()
        main_layout.addWidget(self._scroll, 1)

        # --- Embedded Shortcuts Drawer (100% inside stealth HWND, default collapsed) ---
        self._shortcuts_card = self._build_shortcuts_card()
        self._shortcuts_card.hide()
        main_layout.addWidget(self._shortcuts_card)

        # --- Modal-Free Inline Confirmation Card ---
        self._confirm_card = QFrame(self._container)
        self._confirm_card.setObjectName("VayuConfirmCard")
        c_layout = QVBoxLayout(self._confirm_card)
        c_layout.setContentsMargins(12, 9, 12, 9)
        c_layout.setSpacing(6)

        self._confirm_title = QLabel("", self._confirm_card)
        self._confirm_title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-weight: 600; font-size: 12.5px;"
        )
        c_layout.addWidget(self._confirm_title)

        self._confirm_details = QLabel("", self._confirm_card)
        self._confirm_details.setWordWrap(True)
        self._confirm_details.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px;")
        c_layout.addWidget(self._confirm_details)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._confirm_cancel_btn = QPushButton("Cancel (Esc)", self._confirm_card)
        self._confirm_cancel_btn.setObjectName("VayuCancelBtn")
        self._confirm_cancel_btn.clicked.connect(lambda: self._resolve_active_confirm(False))
        btn_row.addWidget(self._confirm_cancel_btn)

        self._confirm_ok_btn = QPushButton("Confirm (Enter)", self._confirm_card)
        self._confirm_ok_btn.setObjectName("VayuConfirmBtn")
        self._confirm_ok_btn.clicked.connect(lambda: self._resolve_active_confirm(True))
        btn_row.addWidget(self._confirm_ok_btn)
        c_layout.addLayout(btn_row)

        self._confirm_card.hide()
        main_layout.addWidget(self._confirm_card)

        # --- Dedicated Non-Overlapping 18px Inline Hover Hint Row (0px layout jump) ---
        self._hint_strip = QWidget(self._container)
        self._hint_strip.setObjectName("VayuHintStrip")
        self._hint_strip.setFixedHeight(18)
        self._hint_strip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        h_layout = QHBoxLayout(self._hint_strip)
        h_layout.setContentsMargins(2, 0, 2, 0)
        h_layout.setSpacing(6)

        self._hint_dot = QLabel("●", self._hint_strip)
        self._hint_dot.setStyleSheet(f"color: {theme.ACCENT_CYAN}; font-size: 8px;")
        self._hint_dot.setFixedWidth(10)
        self._hint_dot.setVisible(False)

        self._hint_label = QLabel("", self._hint_strip)
        self._hint_label.setObjectName("VayuInlineHint")
        self._hint_label.setWordWrap(False)
        self._hint_label.setMinimumWidth(0)
        self._hint_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._inline_hint_label = self._hint_label

        h_layout.addWidget(self._hint_dot)
        h_layout.addWidget(self._hint_label, 1)
        main_layout.addWidget(self._hint_strip)

        # --- 1-Line Bottom Telemetry Strip (never covered on hover) ---
        self._footer_widget = QWidget(self._container)
        self._footer_widget.setFixedHeight(22)
        footer_outer = QHBoxLayout(self._footer_widget)
        footer_outer.setContentsMargins(0, 0, 0, 0)
        footer_outer.setSpacing(6)

        self._telemetry_page = QWidget(self._footer_widget)
        f_layout = QHBoxLayout(self._telemetry_page)
        f_layout.setContentsMargins(0, 0, 0, 0)
        f_layout.setSpacing(6)

        self._model_pill = self._make_telemetry_pill(
            f"Model: {self.controller.settings.MODEL_NAME}",
            hint="Active Ollama Model · Local RTX 4050",
        )
        self._gpu_pill = self._make_telemetry_pill(
            "GPU: warming...",
            theme.STATUS_AMBER,
            hint="VRAM Residency · Ollama /api/ps",
        )
        self._speed_pill = self._make_telemetry_pill(
            "Ready",
            hint="Inference Speed & Hotkey Status",
        )
        voice_label = "Voice: Silent" if self.controller.is_silent_stealth else "Voice: Off"
        self._voice_pill = self._make_telemetry_pill(
            voice_label,
            hint="Voice Input / TTS Output State",
        )
        stealth_on = bool(self.controller.settings.HUD_STEALTH_CAPTURE)
        self._stealth_pill = self._make_telemetry_pill(
            "Stealth: Pending" if stealth_on else "Stealth: Off",
            theme.TEXT_SECONDARY,
            hint=(
                "Stealth ON · Excluded From Screen Capture"
                if stealth_on
                else "Stealth Off · Capture Exclusion Disabled"
            ),
        )
        self._passthrough_pill = self._make_telemetry_pill(
            "Pass-Through",
            theme.ACCENT_CYAN,
            hint=f"Pass-Through ON · {format_hotkey_label(self.controller.settings.HUD_CLICK_THROUGH_HOTKEY)}",
        )
        self._passthrough_pill.hide()

        self._cursor_pill = QPushButton("Cursor: Vayu", self._telemetry_page)
        self._cursor_pill.setObjectName("VayuCursorPill")
        self._cursor_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cursor_pill.clicked.connect(self.controller.toggle_cursor_mode)
        self._sync_cursor_mode_ui(self.controller.cursor_mode)

        f_layout.addWidget(self._model_pill)
        f_layout.addWidget(self._gpu_pill)
        f_layout.addWidget(self._speed_pill)
        f_layout.addWidget(self._voice_pill)
        f_layout.addWidget(self._stealth_pill)
        f_layout.addWidget(self._cursor_pill)
        f_layout.addWidget(self._passthrough_pill)
        f_layout.addStretch(1)

        footer_outer.addWidget(self._telemetry_page, 1)

        self._clear_btn = QPushButton("Clear", self._footer_widget)
        self._clear_btn.setObjectName("VayuClearBtn")
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_inline_hint_prop(self._clear_btn, "Clear Conversation History")
        self._clear_btn.clicked.connect(self.controller.clear_history)
        self._clear_btn.hide()
        footer_outer.addWidget(self._clear_btn)

        main_layout.addWidget(self._footer_widget)

        self._tooltip_filter = _SuppressNativeTooltipFilter(self)
        self._install_zero_leak_filters()
        self._sync_drag_cursor()
        self._wire_signals()
        self._sync_hud_height(expanded=False)
        self._position_for_show(fresh_show=True)

    def _is_no_activate_mode(self) -> bool:
        s = self.controller.settings
        return bool(getattr(s, "HUD_NO_ACTIVATE_MODE", False)) or bool(
            getattr(s, "HUD_NO_ACTIVATE_ON_SHOW", False)
        )

    @property
    def is_no_activate_mode(self) -> bool:
        return self._is_no_activate_mode()

    @property
    def is_ghost_typing_active(self) -> bool:
        return self._ghost_typing_active

    def set_ghost_typing_active(self, active: bool) -> bool:
        """Toggle focus-free keyboard capture into `VayuHUD` prompt input without activation."""
        next_state = bool(active)
        if self._ghost_typing_active == next_state:
            return self._ghost_typing_active
        self._ghost_typing_active = next_state
        self._input.setProperty("ghost_typing", "true" if next_state else "false")
        self._input.style().unpolish(self._input)
        self._input.style().polish(self._input)
        self._input.update()
        if next_state:
            self._show_inline_hint(
                "Ghost Typing ON · Type command, Enter sends, Esc exits",
                source=self._input,
            )
        else:
            self._clear_inline_hint(source=self._input)
        return self._ghost_typing_active

    def handle_ghost_hook_key(self, kind: str, text: str = "") -> None:
        """Route a swallowed `WH_KEYBOARD_LL` key into `_input` when Ghost Typing is active."""
        if not self._ghost_typing_active:
            return
        if kind == "char" and text:
            self._input.insert(text)
        elif kind == "backspace":
            self._input.backspace()
        elif kind == "enter":
            self._on_input_submit()
        elif kind == "esc":
            self.set_ghost_typing_active(False)

    def nativeEvent(self, eventType, message):  # noqa: N802
        if sys.platform == "win32" and self._is_no_activate_mode():
            try:
                ev = bytes(eventType)
            except Exception:
                ev = b""
            if ev in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                try:
                    msg = wintypes.MSG.from_address(int(message))
                    if int(msg.message) == WM_MOUSEACTIVATE:
                        return True, MA_NOACTIVATE
                except Exception:
                    pass
        return super().nativeEvent(eventType, message)

    @property
    def is_expanded(self) -> bool:
        return (not self._scroll.isHidden()) or (not self._confirm_card.isHidden())

    @property
    def is_fullscreen(self) -> bool:
        return self._is_fullscreen

    @property
    def is_shortcuts_open(self) -> bool:
        return self._is_shortcuts_open

    @property
    def is_inline_hint_visible(self) -> bool:
        return bool(self._active_inline_hint)

    @property
    def turns(self) -> list[_TurnDisplayWidget]:
        return self._turns

    def _set_inline_hint_prop(self, widget: QWidget, hint: str) -> None:
        widget.setProperty("vayu_hint", hint)

    def _render_hint_text(self, hint: str) -> str:
        avail_w = self._hint_label.width()
        if avail_w <= 40:
            avail_w = max(240, theme.HUD_WIDTH - 48)
        metrics = QFontMetrics(self._hint_label.font())
        return metrics.elidedText(hint, Qt.TextElideMode.ElideRight, avail_w)

    def _show_inline_hint(self, hint: str, source: QWidget | None = None) -> None:
        self._active_inline_hint = str(hint or "")
        self._hovered_hint_ref = weakref.ref(source) if source is not None else None
        if not self._active_inline_hint:
            self._hint_dot.setVisible(False)
            self._hint_label.setText("")
            return
        is_real_cursor_src = (
            source in (getattr(self, "_cursor_btn", None), getattr(self, "_cursor_pill", None))
            and str(getattr(self.controller, "cursor_mode", "virtual")).strip().lower() == "real"
        )
        dot_color = theme.STATUS_AMBER if is_real_cursor_src else theme.ACCENT_CYAN
        self._hint_dot.setStyleSheet(f"color: {dot_color}; font-size: 8px;")
        self._hint_dot.setVisible(True)
        self._hint_label.setText(self._render_hint_text(self._active_inline_hint))

    def _clear_inline_hint(self, source: QWidget | None = None) -> None:
        if source is not None and self._hovered_hint_ref is not None:
            cur = self._hovered_hint_ref()
            if cur is not None and cur is not source:
                return
        self._active_inline_hint = ""
        self._hovered_hint_ref = None
        self._hint_dot.setVisible(False)
        self._hint_label.setText("")

    def _install_filter_on_tree(self, root: QWidget) -> None:
        flt = getattr(self, "_tooltip_filter", None)
        no_act = self._is_no_activate_mode()
        if flt is None or not _qt_is_valid(flt) or not _qt_is_valid(root):
            return
        if no_act and isinstance(root, (QPushButton, QLineEdit)):
            root.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if not flt.is_watched(root):
            flt.mark_watched(root)
            root.installEventFilter(flt)
        for child in root.findChildren(QWidget):
            if _qt_is_valid(child):
                if no_act and isinstance(child, (QPushButton, QLineEdit)):
                    child.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                if not flt.is_watched(child):
                    flt.mark_watched(child)
                    child.installEventFilter(flt)

    def _install_zero_leak_filters(self) -> None:
        self._install_filter_on_tree(self)
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        flt = self._tooltip_filter
        if app is not None:
            app.removeEventFilter(flt)
            app.installEventFilter(flt)

            def _detach_on_destroy(_obj: Any = None, _flt: Any = flt) -> None:
                cur_app = QApplication.instance()
                if cur_app is not None and _qt_is_valid(_flt):
                    cur_app.removeEventFilter(_flt)

            self.destroyed.connect(_detach_on_destroy)

    def _build_shortcuts_card(self) -> QFrame:
        card = QFrame(self._container)
        card.setObjectName("VayuShortcutsCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(12, 9, 12, 9)
        c_layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Keyboard Shortcuts", card)
        title.setObjectName("VayuShortcutsTitle")
        subtitle = QLabel("Stealth-protected · Active status dot", card)
        subtitle.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px;")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(subtitle)
        c_layout.addLayout(header)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(5)

        s = self.controller.settings
        profile = str(getattr(s, "HOTKEY_PROFILE", "single_key")).strip().lower()
        if profile == "legacy":
            entries: list[tuple[str, str, tuple[str, ...]]] = [
                (format_hotkey_label(s.HUD_HOTKEY), "Show / Hide HUD", (s.HUD_HOTKEY,)),
                (format_hotkey_label(s.HUD_PTT_HOTKEY), "Push-to-Talk", (s.HUD_PTT_HOTKEY,)),
                (format_hotkey_label(s.HUD_VISION_HOTKEY), "Passive Screen Vision", (s.HUD_VISION_HOTKEY,)),
                (
                    format_hotkey_label(s.HUD_CLICK_THROUGH_HOTKEY),
                    "Click-Through Pass-Through",
                    (s.HUD_CLICK_THROUGH_HOTKEY,),
                ),
                (
                    "Ctrl+Alt+Up / Down",
                    "Opacity Up / Down",
                    (s.HUD_OPACITY_UP_HOTKEY, s.HUD_OPACITY_DOWN_HOTKEY),
                ),
                (format_hotkey_label(s.HUD_PANIC_HOTKEY), "Panic Hide", (s.HUD_PANIC_HOTKEY,)),
                (format_hotkey_label(s.HUD_QUIT_HOTKEY), "Quit Vayu", (s.HUD_QUIT_HOTKEY,)),
                ("F11", "Full-Screen Workspace", ()),
                ("Esc", "Stop Speech / Hide", ()),
            ]
        else:
            entries = [
                (format_hotkey_label(s.HOTKEY_TOGGLE_HUD), "Show / Hide HUD", (s.HOTKEY_TOGGLE_HUD,)),
                (
                    format_hotkey_label(s.HOTKEY_QUICK_VISION),
                    "Quick Answer (Vision)",
                    (s.HOTKEY_QUICK_VISION,),
                ),
                (
                    format_hotkey_label(s.HOTKEY_QUICK_CLICK),
                    "Quick Click Option",
                    (s.HOTKEY_QUICK_CLICK,),
                ),
                (format_hotkey_label(s.HOTKEY_PTT), "Push-to-Talk", (s.HOTKEY_PTT,)),
                (
                    format_hotkey_label(s.HOTKEY_PASS_THROUGH),
                    "Click-Through Pass-Through",
                    (s.HOTKEY_PASS_THROUGH,),
                ),
                (format_hotkey_label(s.HOTKEY_PANIC_HIDE), "Panic Hide", (s.HOTKEY_PANIC_HIDE,)),
                (format_hotkey_label(s.HOTKEY_QUIT), "Quit Vayu", (s.HOTKEY_QUIT,)),
                ("F1 / F11", "Shortcuts / Full-Screen", ()),
                ("Esc", "Stop Speech / Exit Type", ()),
            ]

        self._shortcut_dots.clear()
        for idx, (key_text, desc_text, config_keys) in enumerate(entries):
            row_widget = QWidget(card)
            r_layout = QHBoxLayout(row_widget)
            r_layout.setContentsMargins(0, 0, 0, 0)
            r_layout.setSpacing(6)

            dot = QLabel("", row_widget)
            dot.setFixedSize(7, 7)
            dot.setStyleSheet(f"background-color: {theme.STATUS_EMERALD}; border-radius: 3px;")
            self._shortcut_dots.append((config_keys, dot))

            keycap = QLabel(key_text, row_widget)
            keycap.setObjectName("VayuKeycapPill")

            desc = QLabel(desc_text, row_widget)
            desc.setObjectName("VayuShortcutDesc")

            r_layout.addWidget(dot)
            r_layout.addWidget(keycap)
            r_layout.addWidget(desc, 1)
            grid.addWidget(row_widget, idx // 2, idx % 2)

        c_layout.addLayout(grid)
        return card

    def _refresh_shortcut_dots(self) -> None:
        failed = self._hotkey_diagnostics.get("failed", {})
        for keys, dot in self._shortcut_dots:
            conflicted = bool(keys) and any(k in failed for k in keys)
            color = theme.STATUS_AMBER if conflicted else theme.STATUS_EMERALD
            dot.setStyleSheet(f"background-color: {color}; border-radius: 3px;")

    def toggle_shortcuts(self) -> bool:
        """Toggle embedded stealth-protected Shortcuts Drawer cleanly inside HUD."""
        self._is_shortcuts_open = not self._is_shortcuts_open
        self._shortcuts_card.setVisible(self._is_shortcuts_open)
        self._help_btn.setChecked(self._is_shortcuts_open)
        self._help_btn.setProperty("active", "true" if self._is_shortcuts_open else "false")
        color = theme.ACCENT_CYAN if self._is_shortcuts_open else theme.TEXT_SECONDARY
        self._help_btn.setIcon(render_vector_icon("help", color=color, size=17))
        self._help_btn.style().unpolish(self._help_btn)
        self._help_btn.style().polish(self._help_btn)
        self._sync_hud_height(expanded=bool(self._turns) or (not self._confirm_card.isHidden()))
        return self._is_shortcuts_open

    def _make_icon_btn(
        self,
        icon_name: str,
        hint: str,
        color: str,
        *,
        checkable: bool = False,
    ) -> QPushButton:
        btn = QPushButton(self._container)
        btn.setObjectName("VayuIconButton")
        btn.setIcon(render_vector_icon(icon_name, color=color, size=16))
        btn.setIconSize(QSize(16, 16))
        btn.setFixedSize(28, 28)
        self._set_inline_hint_prop(btn, hint)
        btn.setCheckable(checkable)
        if self._is_no_activate_mode():
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _make_telemetry_pill(
        self,
        text: str,
        color: str = theme.TEXT_SECONDARY,
        *,
        hint: str = "",
    ) -> QLabel:
        lbl = QLabel(text, self._telemetry_page)
        lbl.setObjectName("VayuTelemetryPill")
        lbl.setStyleSheet(
            f"background-color: {theme.BG_ELEVATED}; color: {color}; "
            f"border: 1px solid {theme.BORDER_SUBTLE}; border-radius: 6px; "
            f"font-size: 11px; padding: 2px 7px;"
        )
        if hint:
            self._set_inline_hint_prop(lbl, hint)
        return lbl

    def _wire_signals(self) -> None:
        self.controller.warmup_completed.connect(self._on_warmup_completed)
        self.controller.vram_updated.connect(self._on_vram_updated)
        self.controller.state_changed.connect(self._on_state_changed)
        self.controller.user_submitted.connect(self._on_user_submitted)
        self.controller.thinking_delta.connect(self._on_thinking_delta)
        self.controller.stream_delta.connect(self._on_stream_delta)
        self.controller.tool_event.connect(self._on_tool_event)
        self.controller.vision_event.connect(self._on_vision_event)
        self.controller.turn_finished.connect(self._on_turn_finished)
        self.controller.confirmation_requested.connect(self._on_confirmation_requested)
        self.controller.hide_for_capture_requested.connect(self._on_hide_for_capture)
        self.controller.restore_after_capture_requested.connect(self._on_restore_after_capture)
        self.controller.speech_state_changed.connect(self._on_speech_state_changed)
        self.controller.hands_free_changed.connect(self._on_hands_free_changed)
        self.controller.history_cleared.connect(self._on_history_cleared)
        self.controller.status_note.connect(self._on_status_note)
        self.controller.click_to_write_status.connect(self._on_click_to_write_status)
        self.controller.cursor_mode_changed.connect(self._on_cursor_mode_changed)
        self.controller.cursor_overlay_event.connect(self._on_cursor_overlay_event)
        self.controller.error_occurred.connect(self._on_error)

    def _sync_cursor_mode_ui(self, mode: str) -> None:
        is_virtual = str(mode).strip().lower() != "real"
        color = theme.ACCENT_CYAN if is_virtual else theme.STATUS_AMBER
        border_hover = theme.ACCENT_CYAN if is_virtual else theme.STATUS_AMBER

        if hasattr(self, "_cursor_btn"):
            btn_hint = (
                "Cursor: Vayu (Virtual Stealth) · Click to switch to Real"
                if is_virtual
                else "Cursor: Real (Controls Hardware Mouse) · Click to switch to Vayu"
            )
            self._cursor_btn.setProperty("cursor_mode", "virtual" if is_virtual else "real")
            self._cursor_btn.setIcon(render_vector_icon("cursor", color=color, size=17))
            self._set_inline_hint_prop(self._cursor_btn, btn_hint)
            self._cursor_btn.style().unpolish(self._cursor_btn)
            self._cursor_btn.style().polish(self._cursor_btn)

        label = "Cursor: Vayu" if is_virtual else "Cursor: Real"
        pill_hint = (
            "Stealth Virtual Cursor · Click to switch Virtual / Real"
            if is_virtual
            else "Real Hardware Cursor · Click to switch to Vayu Virtual Cursor"
        )
        self._cursor_pill.setText(label)
        self._cursor_pill.setStyleSheet(
            f"QPushButton#VayuCursorPill {{ background-color: {theme.BG_ELEVATED}; color: {color}; "
            f"border: 1px solid {theme.BORDER_SUBTLE}; border-radius: 6px; "
            f"font-size: 11px; padding: 2px 7px; }}"
            f"QPushButton#VayuCursorPill:hover {{ background-color: {theme.BG_HOVER}; "
            f"border: 1px solid {border_hover}; }}"
        )
        self._set_inline_hint_prop(self._cursor_pill, pill_hint)

        hovered = self._hovered_hint_ref() if self._hovered_hint_ref is not None else None
        if hovered in (getattr(self, "_cursor_btn", None), self._cursor_pill):
            refreshed = str(hovered.property("vayu_hint") or "")
            if refreshed:
                self._show_inline_hint(refreshed, source=hovered)

    def _sync_cursor_pill(self, mode: str) -> None:
        self._sync_cursor_mode_ui(mode)

    def _on_cursor_mode_changed(self, mode: str) -> None:
        self._sync_cursor_mode_ui(mode)

    def _on_cursor_overlay_event(self, kind: str, x: int, y: int, visible: bool) -> None:
        if not visible or kind == "hide":
            self._cursor_overlay.hide_immediately()
        elif kind == "click":
            self._cursor_overlay.trigger_click(x, y)
        else:
            self._cursor_overlay.show_at(x, y)

    def _set_pill_style(self, pill: QLabel, text: str, color: str) -> None:
        pill.setText(text)
        pill.setStyleSheet(
            f"background-color: {theme.BG_ELEVATED}; color: {color}; "
            f"border: 1px solid {theme.BORDER_SUBTLE}; border-radius: 6px; "
            f"font-size: 11px; padding: 2px 7px;"
        )

    def _resolve_active_screen(self):
        screen = (
            QGuiApplication.screenAt(QCursor.pos())
            if self.controller.settings.HUD_FOLLOW_CURSOR_SCREEN
            else None
        )
        return screen or QGuiApplication.primaryScreen()

    def _is_drag_allowed(self) -> bool:
        return (
            bool(getattr(self.controller.settings, "HUD_DRAGGABLE", True))
            and not self._is_fullscreen
            and not self._click_through
        )

    def _sync_drag_cursor(self) -> None:
        cursor = Qt.CursorShape.OpenHandCursor if self._is_drag_allowed() else Qt.CursorShape.ArrowCursor
        self.setCursor(cursor)
        if hasattr(self, "_container"):
            self._container.setCursor(cursor)
        if hasattr(self, "_orb"):
            self._orb.setCursor(cursor)

    def _clamp_pos_to_screen(self, pos: QPoint, *, keep_fully_inside: bool = False) -> QPoint:
        screen = (
            QGuiApplication.screenAt(pos + QPoint(max(1, self.width() // 2), 20))
            or self._resolve_active_screen()
        )
        if screen is None:
            return QPoint(pos)
        avail = screen.availableGeometry()
        w = max(self.width(), theme.HUD_WIDTH)
        h = max(self.height(), 94)
        if keep_fully_inside:
            min_x = avail.x()
            max_x = avail.x() + max(0, avail.width() - w)
            min_y = avail.y()
            max_y = avail.y() + max(0, avail.height() - h)
        else:
            grab_w = min(120, max(48, w // 4))
            min_x = avail.x() - w + grab_w
            max_x = avail.x() + avail.width() - grab_w
            min_y = avail.y()
            max_y = avail.y() + max(0, avail.height() - 48)
        return QPoint(max(min_x, min(pos.x(), max_x)), max(min_y, min(pos.y(), max_y)))

    def _compute_spawn_position(self, mode: str | None = None) -> QPoint:
        screen = self._resolve_active_screen()
        if screen is None:
            return self.pos()
        avail = screen.availableGeometry()
        w = max(self.width(), theme.HUD_WIDTH)
        h = max(self.height(), 94)
        pos_mode = (
            mode
            if mode is not None
            else str(getattr(self.controller.settings, "HUD_OPEN_POSITION", "center"))
        ).strip().lower()
        top_margin = max(0, int(getattr(self.controller.settings, "HUD_TOP_MARGIN_PX", 10)))
        if pos_mode == "top_center":
            return QPoint(avail.x() + max(0, (avail.width() - w) // 2), avail.y() + top_margin)
        if pos_mode == "remember" and self._last_drag_pos is not None:
            return self._clamp_pos_to_screen(self._last_drag_pos, keep_fully_inside=False)
        return QPoint(
            avail.x() + max(0, (avail.width() - w) // 2),
            avail.y() + max(0, (avail.height() - h) // 2),
        )

    def _position_top_center(self) -> None:
        self.move(self._compute_spawn_position("top_center"))

    def _position_for_show(self, *, fresh_show: bool = True) -> QPoint:
        pos_mode = str(getattr(self.controller.settings, "HUD_OPEN_POSITION", "center")).strip().lower()
        reset_on_show = bool(getattr(self.controller.settings, "HUD_RESET_POSITION_ON_SHOW", True))
        if pos_mode == "remember":
            target = self._compute_spawn_position("remember")
        elif fresh_show and (reset_on_show or not self._user_repositioned):
            self._user_dragged = False
            self._user_repositioned = False
            target = self._compute_spawn_position(pos_mode)
        elif self._user_repositioned and self._last_drag_pos is not None:
            target = self._clamp_pos_to_screen(self._last_drag_pos, keep_fully_inside=False)
        else:
            target = self._compute_spawn_position(pos_mode) if fresh_show else self.pos()
        self.move(target)
        return target

    def _sync_opaque_fallback_style(self) -> None:
        fallback = not self.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        flag = "true" if fallback else "false"
        for widget in (self, self._container):
            if widget.property("opaque_fallback") != flag:
                widget.setProperty("opaque_fallback", flag)
                widget.style().unpolish(widget)
                widget.style().polish(widget)

    def _update_stealth_badge(self) -> None:
        if not self.controller.settings.HUD_STEALTH_CAPTURE:
            self._set_pill_style(self._stealth_pill, "Stealth: Off", theme.TEXT_SECONDARY)
            self._set_inline_hint_prop(
                self._stealth_pill, "Stealth Off · Capture Exclusion Disabled"
            )
        elif self._stealth_result.applied:
            self._set_pill_style(self._stealth_pill, "Stealth: ON", theme.STATUS_EMERALD)
            self._set_inline_hint_prop(
                self._stealth_pill, "Stealth ON · Excluded From Screen Capture"
            )
        else:
            self._set_pill_style(self._stealth_pill, "Stealth: Off", theme.STATUS_AMBER)
            err = int(getattr(self._stealth_result, "last_error", 0) or 0)
            detail = f"Win32 Error {err}" if err else "Offscreen / Unavailable"
            self._set_inline_hint_prop(self._stealth_pill, f"Stealth Unavailable · {detail}")
        self._passthrough_pill.setVisible(self._click_through)

    def _apply_native_stealth(self, *, force_no_activate: bool | None = None) -> StealthResult:
        settings = self.controller.settings
        no_activate = (
            self._is_no_activate_mode()
            if force_no_activate is None
            else bool(force_no_activate or self._is_no_activate_mode())
        )
        opacity = getattr(self, "_hud_opacity", float(settings.HUD_OPACITY))
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            register_own_hwnd(int(self.winId()))
        result = apply_stealth_to_widget(
            self,
            exclude_capture=bool(settings.HUD_STEALTH_CAPTURE),
            click_through=self._click_through,
            no_activate=no_activate,
            opacity=opacity,
        )
        self._stealth_result = result
        self.controller.set_stealth_verified(bool(result.applied))
        self._sync_opaque_fallback_style()
        self._update_stealth_badge()
        return result

    def capture_external_foreground(self) -> tuple[int, str]:
        """Record the active non-Vayu foreground window before showing or focusing HUD."""
        own_hwnd = (
            int(self.winId())
            if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
            else 0
        )
        if own_hwnd:
            register_own_hwnd(own_hwnd)
        return capture_current_external_window(own_hwnd=own_hwnd)

    def set_hotkey_diagnostics(
        self,
        *,
        registered: dict[str, str],
        failed: dict[str, str],
    ) -> None:
        """Surface global hotkey registration status and conflicts via zero-leak HUD telemetry."""
        self._hotkey_diagnostics = {
            "registered": dict(registered),
            "failed": dict(failed),
        }
        self._hotkey_conflict_summary = ""
        lines: list[str] = []
        if registered:
            lines.append(
                "Registered hotkeys: "
                + ", ".join(f"{format_hotkey_label(k)} ({v})" for k, v in registered.items())
            )
        if failed:
            conflict_items = ", ".join(
                f"{format_hotkey_label(k)}: {reason}" for k, reason in failed.items()
            )
            lines.append(f"Hotkey conflicts: {conflict_items}")
            self._hotkey_conflict_summary = f"Hotkey conflict: {', '.join(failed)}"[:48]
            self._set_pill_style(
                self._speed_pill,
                self._hotkey_conflict_summary,
                theme.STATUS_AMBER,
            )
        summary_hint = " · ".join(lines) if lines else "Inference Speed & Hotkey Status"
        self._set_inline_hint_prop(self._speed_pill, summary_hint)
        self._update_stealth_badge()
        self._refresh_shortcut_dots()

    def _start_topmost_keepalive(self) -> None:
        keepalive_ms = max(
            0, int(getattr(self.controller.settings, "HUD_TOPMOST_KEEPALIVE_MS", 180))
        )
        if keepalive_ms <= 0:
            self._topmost_timer.stop()
            return
        if self._topmost_timer.interval() != keepalive_ms:
            self._topmost_timer.setInterval(keepalive_ms)
        if not self._topmost_timer.isActive():
            self._topmost_timer.start()

    def _on_topmost_tick(self) -> None:
        keepalive_ms = max(
            0, int(getattr(self.controller.settings, "HUD_TOPMOST_KEEPALIVE_MS", 180))
        )
        if not self.isVisible() or keepalive_ms <= 0:
            self._topmost_timer.stop()
            return
        enforce_topmost(int(self.winId()), no_activate=True)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_native_stealth()
        self._start_topmost_keepalive()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        self._topmost_timer.stop()
        super().hideEvent(event)

    def _sync_body_content_width(self) -> None:
        if not hasattr(self, "_scroll") or not hasattr(self, "_body_content"):
            return
        vw = self._scroll.viewport().width()
        if vw <= 40:
            vw = max(200, self.width() - 36)
        self._body_content.setMinimumWidth(0)
        self._body_content.setMaximumWidth(vw)
        turn_w = max(140, vw - 10)
        for turn in self._turns:
            turn.set_max_content_width(turn_w)
        bar = self._scroll.horizontalScrollBar()
        if bar is not None:
            bar.setValue(0)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_body_content_width()

    def _sync_hud_height(self, *, expanded: bool) -> None:
        if self._is_fullscreen:
            self._body_divider.show()
            self._scroll.show()
            self._hint_strip.show()
            self._footer_widget.show()
            self._sync_body_content_width()
            return

        click_h = (self._click_banner.sizeHint().height() + 8) if self._click_banner_active else 0
        shortcuts_h = (
            (self._shortcuts_card.sizeHint().height() + 6) if self._is_shortcuts_open else 0
        )
        self._hint_strip.show()
        self._footer_widget.show()
        if not expanded:
            self._body_divider.hide()
            self._scroll.hide()
            self.setFixedHeight(94 + click_h + shortcuts_h)
            return

        self._body_divider.show()
        self._scroll.show()
        self._sync_body_content_width()

        self._body_content.adjustSize()
        content_h = self._body_content.sizeHint().height()
        confirm_h = (
            self._confirm_card.sizeHint().height() + 10
            if not self._confirm_card.isHidden()
            else 0
        )
        chrome_h = 128
        target_h = max(
            224 + click_h + shortcuts_h,
            min(
                theme.HUD_MAX_HEIGHT + shortcuts_h,
                chrome_h + confirm_h + content_h + click_h + shortcuts_h + 16,
            ),
        )
        self.setFixedHeight(target_h)

    def toggle_fullscreen(self) -> bool:
        """Toggle opt-in Full-Screen Workspace mode centered <=960px with stealth kept ON."""
        if not self._is_fullscreen:
            self._compact_geometry = self.geometry()
            self._is_fullscreen = True
            self._stop_summon_animations(restore_opacity=True)
            self._wave_overlay.stop()
            screen = self._resolve_active_screen()
            geom = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 720)
            side_pad = max(14, (geom.width() - theme.HUD_FULLSCREEN_MAX_CONTENT_WIDTH) // 2)
            self._main_layout.setContentsMargins(side_pad, 24, side_pad, 20)
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setFixedSize(max(theme.HUD_WIDTH, geom.width()), max(420, geom.height()))
            self.move(geom.x(), geom.y())
            self._container.setProperty("fullscreen", "true")
            self._container.style().unpolish(self._container)
            self._container.style().polish(self._container)
            self._body_divider.show()
            self._scroll.show()
            self._hint_strip.show()
            self._footer_widget.show()
            self._fullscreen_btn.setIcon(
                render_vector_icon("restore", color=theme.TEXT_SECONDARY, size=17)
            )
            self._set_inline_hint_prop(self._fullscreen_btn, "Exit Full Screen (F11)")
            self._sync_drag_cursor()
            self._apply_native_stealth()
            return True

        self._is_fullscreen = False
        self._container.setProperty("fullscreen", "false")
        self._container.style().unpolish(self._container)
        self._container.style().polish(self._container)
        self._main_layout.setContentsMargins(14, 6, 12, 6)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self.setFixedWidth(theme.HUD_WIDTH)
        self._sync_hud_height(expanded=bool(self._turns))
        saved = self._compact_geometry
        if saved is not None and saved.width() > 0:
            self.move(saved.x(), saved.y())
        else:
            self._position_for_show(fresh_show=True)
        self._fullscreen_btn.setIcon(
            render_vector_icon("maximize", color=theme.TEXT_SECONDARY, size=17)
        )
        self._set_inline_hint_prop(self._fullscreen_btn, "Full-Screen Workspace (F11)")
        self._sync_drag_cursor()
        self._apply_native_stealth()
        return False

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _stop_summon_animations(self, *, restore_opacity: bool = False) -> None:
        if self._opacity_anim.state() == QPropertyAnimation.State.Running:
            self._opacity_anim.stop()
        if self._pos_anim.state() == QPropertyAnimation.State.Running:
            self._pos_anim.stop()
        if restore_opacity:
            target_opacity = float(getattr(self, "_hud_opacity", self.controller.settings.HUD_OPACITY))
            self.setWindowOpacity(max(0.25, min(1.0, target_opacity)))

    def _present_hud(self, *, no_activate: bool) -> None:
        was_visible = self.isVisible()
        eff_no_activate = bool(no_activate or self._is_no_activate_mode())
        self.capture_external_foreground()
        if bool(self.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus) != eff_no_activate:
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, eff_no_activate)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, eff_no_activate)

        if eff_no_activate:
            apply_stealth_window_styles(
                int(self.winId()),
                click_through=self._click_through,
                no_activate=True,
            )

        if was_visible:
            self.show()
            if eff_no_activate:
                show_window_no_activate(int(self.winId()))
            else:
                self.raise_()
            self._apply_native_stealth(force_no_activate=eff_no_activate)
            if not eff_no_activate:
                self.activateWindow()
                self._input.setFocus()
            self._start_topmost_keepalive()
            self.controller.set_hud_visible(True)
            return

        target_pos = self.pos() if self._is_fullscreen else self._position_for_show(fresh_show=True)
        target_opacity = max(
            0.25,
            min(1.0, float(getattr(self, "_hud_opacity", self.controller.settings.HUD_OPACITY))),
        )
        anim_on = (
            bool(getattr(self.controller.settings, "HUD_ANIMATION_ENABLED", True))
            and not self._is_fullscreen
        )
        wave_on = anim_on and bool(getattr(self.controller.settings, "HUD_ANIMATION_WAVE_ENABLED", True))
        self._stop_summon_animations(restore_opacity=False)

        if anim_on:
            start_pos = QPoint(target_pos.x(), target_pos.y() + 14)
            self.move(start_pos)
            self.setWindowOpacity(0.0)
            self.show()
            if eff_no_activate:
                show_window_no_activate(int(self.winId()))
            else:
                self.raise_()
            self._apply_native_stealth(force_no_activate=eff_no_activate)
            self.setWindowOpacity(0.0)
            self._opacity_anim.setStartValue(0.0)
            self._opacity_anim.setEndValue(target_opacity)
            self._pos_anim.setStartValue(start_pos)
            self._pos_anim.setEndValue(target_pos)
            self._opacity_anim.start()
            self._pos_anim.start()
            self._rim_glow.trigger_summon()
            if wave_on:
                self._wave_overlay.trigger_pulse(QRect(target_pos, self.size()))
        else:
            self._rim_glow.stop()
            self._wave_overlay.stop()
            self.move(target_pos)
            self.setWindowOpacity(target_opacity)
            self.show()
            if eff_no_activate:
                show_window_no_activate(
                    int(self.winId()),
                    x=target_pos.x(),
                    y=target_pos.y(),
                    width=self.width(),
                    height=self.height(),
                )
            else:
                self.raise_()
            self._apply_native_stealth(force_no_activate=eff_no_activate)

        if not eff_no_activate:
            self.activateWindow()
            self._input.setFocus()
        self._start_topmost_keepalive()
        self.controller.set_hud_visible(True)

    def show_passive(self) -> None:
        """Show HUD without stealing Win32 keyboard focus (`WS_EX_NOACTIVATE`)."""
        self._present_hud(no_activate=True)

    def show_and_focus(self, *, focus: bool | None = None) -> None:
        """Show HUD centered/positioned; preserves zero OS focus loss when Ghost Mode is enabled."""
        if self._is_no_activate_mode():
            self._present_hud(no_activate=True)
            return
        should_focus = True if focus is None else bool(focus)
        self._present_hud(no_activate=not should_focus)

    def hide_to_tray(self) -> None:
        """Collapse out of the way cleanly into the Windows System Tray or hidden state."""
        self.set_ghost_typing_active(False)
        if hasattr(self, "_topmost_timer"):
            self._topmost_timer.stop()
        self._stop_summon_animations(restore_opacity=True)
        self._rim_glow.stop()
        self._wave_overlay.stop()
        self.hide()
        self.controller.set_hud_visible(False)

    def toggle_visibility(self) -> None:
        """Show/focus HUD if hidden or unfocused; hide cleanly when already visible."""
        if not self.isVisible():
            self.show_and_focus()
        elif self._is_no_activate_mode() or self.isActiveWindow():
            self.hide_to_tray()
        else:
            self.show_and_focus()

    def toggle_click_through(self) -> bool:
        """Toggle Win32 `WS_EX_TRANSPARENT` pass-through mouse events on the HUD."""
        self._click_through = not self._click_through
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._click_through)
        apply_stealth_window_styles(
            int(self.winId()),
            click_through=self._click_through,
            no_activate=self._is_no_activate_mode(),
        )
        self._sync_drag_cursor()
        self._update_stealth_badge()
        self._speed_pill.setText(
            "Pass-Through: ON" if self._click_through else "Pass-Through: Off"
        )
        return self._click_through

    def step_opacity(self, delta: float) -> float:
        """Adjust HUD opacity within `[0.25, 0.98]` and sync layered alpha attributes."""
        self._stop_summon_animations(restore_opacity=False)
        current = float(getattr(self, "_hud_opacity", self.controller.settings.HUD_OPACITY))
        updated = round(max(0.25, min(0.98, current + float(delta))), 2)
        self._hud_opacity = updated
        self.setWindowOpacity(updated)
        if not self.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            from vayu.ui.stealth import enable_compatible_rounded_layered_style

            enable_compatible_rounded_layered_style(self, opacity=updated)
        self._speed_pill.setText(f"Opacity: {int(round(updated * 100))}%")
        return updated

    def panic_hide(self) -> None:
        """Instant panic hide: abort animations, overlays, active cursor, HUD, and voice/TTS."""
        self._stop_summon_animations(restore_opacity=True)
        self._rim_glow.stop()
        self._wave_overlay.stop()
        self._cursor_overlay.hide_immediately()
        self.controller.abort_cursor()
        self.hide_to_tray()
        self.controller.abort_all_voice()

    def _on_input_submit(self) -> None:
        text = self._input.text().strip()
        if not text:
            return
        self._input.clear()
        self.controller.submit_prompt_async(text, think=self._deep_think_active)

    def _on_screen_btn_clicked(self) -> None:
        from PySide6.QtWidgets import QApplication

        mods = QApplication.keyboardModifiers()
        hd = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        self.controller.capture_screen_async(hd=hd)

    def _on_toggle_deep(self, checked: bool) -> None:
        self._deep_think_active = bool(checked)
        self._deep_btn.setProperty("active", "true" if checked else "false")
        icon_color = theme.ACCENT_CYAN if checked else theme.TEXT_SECONDARY
        self._deep_btn.setIcon(render_vector_icon("brain", color=icon_color, size=17))
        self._deep_btn.style().unpolish(self._deep_btn)
        self._deep_btn.style().polish(self._deep_btn)

    def _on_warmup_completed(self, residency: Any, error_msg: str) -> None:
        if error_msg:
            badge = (
                "Ollama Offline"
                if error_msg.lower().startswith(("ollama offline", "ollama unreachable"))
                else "GPU: offline"
            )
            self._set_pill_style(self._gpu_pill, badge, theme.STATUS_ROSE)
            self._speed_pill.setText(error_msg[:45])
        elif residency is not None:
            conflict = getattr(self, "_hotkey_conflict_summary", "")
            if conflict:
                self._set_pill_style(self._speed_pill, conflict, theme.STATUS_AMBER)
            else:
                self._speed_pill.setText("Ready")

    def _on_vram_updated(self, residency: Any) -> None:
        if residency is None or getattr(residency, "error", None):
            return
        if not residency.loaded:
            label = "GPU: idle"
            color = theme.TEXT_SECONDARY
        elif residency.is_fully_on_gpu:
            label = f"GPU: {residency.vram_percent:.0f}%"
            color = theme.STATUS_EMERALD
        else:
            label = f"GPU: {residency.vram_percent:.0f}% (spill)"
            color = theme.STATUS_AMBER
        self._set_pill_style(self._gpu_pill, label, color)

    def _on_state_changed(self, state: str) -> None:
        valid = {"ready", "listening", "thinking", "tool", "speaking", "confirm", "error"}
        self._orb.set_state(state if state in valid else "ready")  # type: ignore[arg-type]
        if state == "listening":
            self._voice_pill.setText("Voice: Listening")
            if bool(getattr(self.controller.settings, "HUD_ANIMATION_ENABLED", True)):
                self._rim_glow.start_ambient(theme.ACCENT_CYAN)
        else:
            if state in ("ready", "error") and not self._click_banner_active:
                self._rim_glow.stop_ambient()
            if state == "speaking" and not self.controller.is_silent_stealth:
                self._voice_pill.setText("Voice: Speaking")
            elif not self.controller.is_hands_free_active:
                if self.controller.is_silent_stealth:
                    self._voice_pill.setText("Voice: Silent")
                else:
                    self._voice_pill.setText(
                        "Voice: Speak ON" if self.controller.speak_replies else "Voice: Off"
                    )

    def _on_user_submitted(self, user_text: str) -> None:
        turn = _TurnDisplayWidget(user_text, parent=self._body_content)
        idx = max(0, self._body_layout.count() - 1)
        self._body_layout.insertWidget(idx, turn)
        self._turns.append(turn)
        self._clear_btn.show()
        self._sync_hud_height(expanded=True)
        QTimer.singleShot(10, self._scroll_to_bottom)

    def _current_turn(self) -> _TurnDisplayWidget | None:
        return self._turns[-1] if self._turns else None

    def _on_thinking_delta(self, delta: str) -> None:
        turn = self._current_turn()
        if turn is not None:
            turn.append_thinking(delta)
            self._sync_hud_height(expanded=True)

    def _on_stream_delta(self, delta: str) -> None:
        turn = self._current_turn()
        if turn is not None:
            turn.append_content(delta)
            if not self.is_expanded:
                self._sync_hud_height(expanded=True)
            QTimer.singleShot(
                45,
                lambda: (
                    self._sync_hud_height(expanded=bool(self._turns))
                    if self._turns
                    else None,
                    self._scroll_to_bottom(),
                ),
            )

    def _on_tool_event(self, tool_name: str, summary: str, is_fast_path: bool, success: bool) -> None:
        turn = self._current_turn()
        if turn is not None:
            if is_fast_path:
                turn.add_pill(f"Fast-Path · {summary}", theme.STATUS_EMERALD)
            elif success:
                turn.add_pill(f"Tool · {tool_name}", theme.STATUS_AMBER)
            else:
                turn.add_pill(f"Blocked · {tool_name}", theme.STATUS_ROSE)
            self._sync_hud_height(expanded=True)

    def _on_vision_event(self, source: str, summary: str) -> None:
        turn = self._current_turn()
        if turn is not None:
            compact = summary.replace("Captured ", "")
            turn.add_pill(f"Vision · {compact}", theme.ACCENT_CYAN)
            self._sync_hud_height(expanded=True)

    def _on_turn_finished(self, metrics: dict[str, Any]) -> None:
        turn = self._current_turn()
        if turn is not None:
            turn.finalize()
        self._sync_hud_height(expanded=True)
        QTimer.singleShot(15, self._scroll_to_bottom)

        if metrics.get("used_fast_path"):
            ms = float(metrics.get("latency_ms", 0.0))
            self._speed_pill.setText(f"Fast-Path: {ms:.1f}ms")
        else:
            ttft = float(metrics.get("ttft_ms", 0.0))
            tok_s = float(metrics.get("tokens_per_sec", 0.0))
            self._speed_pill.setText(f"TTFT: {ttft:.0f}ms · {tok_s:.0f} tok/s")

    def _on_confirmation_requested(
        self,
        req_id: str,
        title: str,
        details: str,
        is_destructive: bool,
    ) -> None:
        self._pending_confirm_id = req_id
        self._confirm_title.setText(title)
        self._confirm_details.setText(details)
        flag = "true" if is_destructive else "false"
        self._confirm_card.setProperty("destructive", flag)
        self._confirm_ok_btn.setProperty("destructive", flag)
        for w in (self._confirm_card, self._confirm_ok_btn):
            w.style().unpolish(w)
            w.style().polish(w)
        self._confirm_card.show()
        self._sync_hud_height(expanded=True)
        self.show_and_focus()
        if not self._is_no_activate_mode():
            self._confirm_ok_btn.setFocus()

    def _resolve_active_confirm(self, allowed: bool) -> None:
        req_id = self._pending_confirm_id
        if req_id is None:
            return
        self._pending_confirm_id = None
        self._confirm_card.hide()
        self._sync_hud_height(expanded=bool(self._turns))
        self.controller.resolve_confirmation(req_id, allowed)
        if not self._is_no_activate_mode():
            self._input.setFocus()

    def _on_hide_for_capture(self) -> None:
        self._was_visible_before_capture = self.isVisible()
        self._stop_summon_animations(restore_opacity=True)
        self._wave_overlay.stop()
        if self._was_visible_before_capture:
            self.hide()
            from PySide6.QtWidgets import QApplication

            QApplication.processEvents()
        self.controller.acknowledge_hidden_for_capture()

    def _on_restore_after_capture(self) -> None:
        if self._was_visible_before_capture:
            if self._is_no_activate_mode():
                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                self.show()
                show_window_no_activate(int(self.winId()))
            else:
                self.show()
                self.raise_()
        self._was_visible_before_capture = False

    def _on_speech_state_changed(self, speaking: bool) -> None:
        self._is_speaking = bool(speaking)
        self._stop_btn.setProperty("speaking", "true" if speaking else "false")
        color = theme.STATUS_ROSE if speaking else theme.TEXT_MUTED
        self._stop_btn.setIcon(render_vector_icon("stop", color=color, size=17))
        self._stop_btn.style().unpolish(self._stop_btn)
        self._stop_btn.style().polish(self._stop_btn)

    def _on_hands_free_changed(self, active: bool) -> None:
        self._hands_free_btn.setChecked(bool(active))
        self._hands_free_btn.setProperty("active", "true" if active else "false")
        color = theme.ACCENT_CYAN if active else theme.TEXT_SECONDARY
        self._hands_free_btn.setIcon(render_vector_icon("waveform", color=color, size=17))
        self._hands_free_btn.style().unpolish(self._hands_free_btn)
        self._hands_free_btn.style().polish(self._hands_free_btn)
        off_label = (
            "Voice: Silent"
            if self.controller.is_silent_stealth
            else ("Voice: Speak ON" if self.controller.speak_replies else "Voice: Off")
        )
        self._voice_pill.setText("Voice: Hands-Free" if active else off_label)

    def _on_history_cleared(self) -> None:
        for turn in self._turns:
            self._body_layout.removeWidget(turn)
            turn.deleteLater()
        self._turns.clear()
        self._clear_btn.hide()
        self._speed_pill.setText("Cleared")
        self._sync_hud_height(expanded=False)

    @staticmethod
    def _compact_status_pill_text(message: str, *, is_error: bool = False) -> str:
        raw = " ".join(str(message or "").split())
        low = raw.lower()
        if is_error:
            if any(k in low for k in ("microphone", "portaudio", "mme error", "wasapi", "audio input")):
                return "Mic Error"
            if any(k in low for k in ("context", "status code: 400", "too long", "num_ctx")):
                return "Context Compacted"
            if any(k in low for k in ("xml syntax", "</parameter>", "status code: 500")):
                return "Tool Retry"
            if any(k in low for k in ("offline", "connection refused", "unreachable")):
                return "Ollama Offline"
        if any(k in low for k in ("context compacted", "compacted")):
            return "Context Compacted"
        if len(raw) <= 24:
            return raw or ("Error" if is_error else "Ready")
        cut = raw[:21].rsplit(" ", 1)[0].strip()
        return (cut or raw[:21]) + "..."

    def _on_status_note(self, text: str) -> None:
        self._speed_pill.setText(self._compact_status_pill_text(text, is_error=False))
        self._set_inline_hint_prop(self._speed_pill, text)

    def _on_click_to_write_status(self, message: str, active: bool) -> None:
        self._click_banner_active = bool(active)
        if active:
            self._click_banner.setText(message or "Click anywhere to write... (Esc to cancel)")
            self._click_banner.show()
            self._set_pill_style(
                self._speed_pill,
                "Click to Write",
                theme.STATUS_AMBER,
            )
            self._set_inline_hint_prop(
                self._speed_pill, message or "Click anywhere to write... (Esc to cancel)"
            )
            if bool(getattr(self.controller.settings, "HUD_ANIMATION_ENABLED", True)):
                self._rim_glow.start_ambient(theme.STATUS_AMBER)
        else:
            self._click_banner.hide()
            self._click_banner.setText("")
            self._set_pill_style(self._speed_pill, "Ready", theme.TEXT_SECONDARY)
            self._rim_glow.stop_ambient()
        self._sync_hud_height(expanded=bool(self._turns))

    def _on_error(self, message: str) -> None:
        turn = self._current_turn()
        if turn is None:
            self._on_user_submitted("System Notice")
            turn = self._current_turn()
        if turn is not None:
            turn.append_content(f"\nError: {message}")
            turn.finalize()
        self._speed_pill.setText(self._compact_status_pill_text(message, is_error=True))
        self._set_inline_hint_prop(self._speed_pill, f"Error: {message}")
        self._sync_hud_height(expanded=True)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_F1:
            self.toggle_shortcuts()
            event.accept()
            return
        if key == Qt.Key.Key_F11:
            self.toggle_fullscreen()
            event.accept()
            return

        if self._pending_confirm_id is not None:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._resolve_active_confirm(True)
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                self._resolve_active_confirm(False)
                event.accept()
                return

        if key == Qt.Key.Key_Escape:
            if self._is_speaking:
                self.controller.stop_speaking()
            elif self._is_shortcuts_open:
                self.toggle_shortcuts()
            elif self._is_fullscreen:
                self.toggle_fullscreen()
            else:
                self.hide_to_tray()
            event.accept()
            return

        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        from PySide6.QtWidgets import QApplication

        if hasattr(self, "set_ghost_typing_active"):
            self.set_ghost_typing_active(False)
        if hasattr(self, "_topmost_timer"):
            self._topmost_timer.stop()
        self._stop_summon_animations(restore_opacity=False)
        if hasattr(self, "_rim_glow"):
            self._rim_glow.stop()
        if hasattr(self, "_wave_overlay"):
            self._wave_overlay.stop()
            self._wave_overlay.close()
        if hasattr(self, "_cursor_overlay"):
            self._cursor_overlay.hide_immediately()
            self._cursor_overlay.close()
        app = QApplication.instance()
        if app is not None and hasattr(self, "_tooltip_filter"):
            app.removeEventFilter(self._tooltip_filter)
        super().closeEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._is_drag_allowed() and event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is not self._input and self._ghost_typing_active:
                self.set_ghost_typing_active(False)
            if isinstance(child, (QLineEdit, QPushButton)):
                super().mousePressEvent(event)
                return
            self._stop_summon_animations(restore_opacity=True)
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self._ghost_typing_active:
            self.set_ghost_typing_active(False)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            self._is_drag_allowed()
            and self._drag_offset is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
        ):
            raw_pos = event.globalPosition().toPoint() - self._drag_offset
            clamped = self._clamp_pos_to_screen(raw_pos, keep_fully_inside=False)
            self.move(clamped)
            self._user_dragged = True
            self._user_repositioned = True
            self._last_drag_pos = QPoint(clamped)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_offset = None
        self._sync_drag_cursor()
        super().mouseReleaseEvent(event)
