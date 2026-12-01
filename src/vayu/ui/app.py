"""Single-instance Qt software-rendered HUD + Windows System Tray daemon launcher."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from vayu.config import Settings, get_settings
from vayu.ui.controller import VayuUIController
from vayu.ui.hotkeys import GlobalHotkeyManager
from vayu.ui.hud import VayuHUD
from vayu.ui.tray import VayuTrayIcon

DEFAULT_IPC_NAME = "vayu_hud_daemon_v1"


def try_activate_existing_instance(
    command: str = "SHOW",
    *,
    server_name: str = DEFAULT_IPC_NAME,
    timeout_ms: int = 180,
) -> bool:
    """Signal an existing running HUD daemon if present; return True if handled."""
    sock = QLocalSocket()
    sock.connectToServer(server_name)
    if not sock.waitForConnected(timeout_ms):
        return False
    payload = f"{command.strip().upper()}\n".encode("utf-8")
    sock.write(payload)
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


def configure_zero_vram_qt() -> None:
    """Force CPU software rendering so Qt allocates zero VRAM on the 6 GB RTX 4050."""
    os.environ.setdefault("QT_OPENGL", "software")
    os.environ.setdefault("QSG_RHI_BACKEND", "software")
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseSoftwareOpenGL, True)


def run_hud_app(
    *,
    settings: Settings | None = None,
    start_minimized: bool | None = None,
    start_ptt: bool = False,
    ipc_name: str = DEFAULT_IPC_NAME,
) -> int:
    """Launch the Vayu floating HUD, global hotkeys, and system tray daemon."""
    cfg = settings or get_settings()
    configure_zero_vram_qt()

    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Vayu")

    # Single-instance check: wake running tray daemon instead of spawning duplicate process
    cmd_signal = "PTT" if start_ptt else "SHOW"
    if try_activate_existing_instance(cmd_signal, server_name=ipc_name):
        return 0

    QLocalServer.removeServer(ipc_name)
    ipc_server = QLocalServer(app)
    ipc_server.listen(ipc_name)

    controller = VayuUIController(settings=cfg)
    hud = VayuHUD(controller)
    tray: VayuTrayIcon | None = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = VayuTrayIcon(hud, controller)
        tray.show()

    hotkeys = GlobalHotkeyManager(app)
    hotkeys.register(cfg.HUD_HOTKEY, hud.toggle_visibility)
    hotkeys.register(cfg.HUD_PTT_HOTKEY, lambda: (hud.show_and_focus(), controller.start_ptt_async()))

    def _on_ipc_connection() -> None:
        client = ipc_server.nextPendingConnection()
        if client is None:
            return
        if client.waitForReadyRead(120):
            cmd = bytes(client.readAll()).decode("utf-8", errors="ignore").strip().upper()
            hud.show_and_focus()
            if cmd == "PTT":
                controller.start_ptt_async()
        client.close()
        client.deleteLater()

    ipc_server.newConnection.connect(_on_ipc_connection)

    cleaned_up = False

    def _cleanup() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        hotkeys.unregister_all()
        try:
            ipc_server.close()
        except Exception:
            pass
        if tray is not None:
            tray.hide()
        controller.shutdown()

    def _quit_daemon() -> None:
        _cleanup()
        app.quit()

    if tray is not None:
        tray.quit_requested.connect(_quit_daemon)
    app.aboutToQuit.connect(_cleanup)

    minimized = bool(cfg.HUD_START_MINIMIZED) if start_minimized is None else bool(start_minimized)
    if minimized and tray is not None:
        hud.hide_to_tray()
    else:
        hud.show_and_focus()

    controller.warmup_async()
    if start_ptt:
        controller.start_ptt_async()

    try:
        return app.exec() if owns_app else 0
    except KeyboardInterrupt:
        _cleanup()
        return 0
    finally:
        _cleanup()
