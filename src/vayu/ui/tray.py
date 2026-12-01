"""Windows System Tray icon and context menu for Vayu background daemon."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

from vayu.ui import theme
from vayu.ui.controller import VayuUIController
from vayu.ui.hotkeys import format_hotkey_label
from vayu.ui.hud import VayuHUD
from vayu.ui.icons import render_vector_icon


class VayuTrayIcon(QSystemTrayIcon):
    """System Tray daemon icon offering quick access, hotkeys reminder, and clean exit."""

    quit_requested = Signal()

    def __init__(
        self,
        hud: VayuHUD,
        controller: VayuUIController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(render_vector_icon("orb", theme.ACCENT_CYAN, size=32), parent)
        self.hud = hud
        self.controller = controller
        self.setToolTip("Vayu — Local Desktop AI")

        menu = QMenu()
        menu.setStyleSheet(
            f"""
            QMenu {{
                background-color: {theme.BG_PRIMARY};
                color: {theme.TEXT_PRIMARY};
                border: 1px solid {theme.BORDER_SUBTLE};
                border-radius: 8px;
                padding: 4px;
                font-family: "{theme.FONT_UI}";
                font-size: 12.5px;
            }}
            QMenu::item {{
                padding: 6px 14px;
                border-radius: 5px;
            }}
            QMenu::item:selected {{
                background-color: {theme.BG_HOVER};
                color: {theme.ACCENT_CYAN};
            }}
            QMenu::separator {{
                height: 1px;
                background: {theme.BORDER_SUBTLE};
                margin: 4px 8px;
            }}
            """
        )

        show_label = f"Show / Hide Vayu ({format_hotkey_label(controller.settings.HUD_HOTKEY)})"
        self._toggle_action = QAction(show_label, menu)
        self._toggle_action.triggered.connect(self.hud.toggle_visibility)
        menu.addAction(self._toggle_action)

        ptt_label = f"Push-to-Talk ({format_hotkey_label(controller.settings.HUD_PTT_HOTKEY)})"
        self._ptt_action = QAction(ptt_label, menu)
        self._ptt_action.triggered.connect(self._on_ptt)
        menu.addAction(self._ptt_action)

        self._hands_free_action = QAction("Toggle Hands-Free Voice", menu)
        self._hands_free_action.setCheckable(True)
        self._hands_free_action.triggered.connect(self.controller.toggle_hands_free)
        menu.addAction(self._hands_free_action)

        self._screen_action = QAction("Capture Screen", menu)
        self._screen_action.triggered.connect(lambda: (self.hud.show_and_focus(), self.controller.capture_screen_async(hd=False)))
        menu.addAction(self._screen_action)

        self._vram_action = QAction("Refresh VRAM Status", menu)
        self._vram_action.triggered.connect(self.controller.refresh_vram_async)
        menu.addAction(self._vram_action)

        self._browser_action = QAction("Close Managed Browser", menu)
        self._browser_action.triggered.connect(self.controller.close_browser)
        menu.addAction(self._browser_action)

        menu.addSeparator()
        self._quit_action = QAction("Quit Vayu", menu)
        self._quit_action.triggered.connect(self.quit_requested.emit)
        menu.addAction(self._quit_action)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)
        self.controller.hands_free_changed.connect(self._hands_free_action.setChecked)

    def _on_ptt(self) -> None:
        self.hud.show_and_focus()
        self.controller.start_ptt_async()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.hud.toggle_visibility()
