"""Single-instance Qt software-rendered HUD + Windows System Tray daemon launcher."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from vayu.config import Settings, get_settings
from vayu.ui.controller import VayuUIController
from vayu.ui.hotkeys import GlobalHotkeyManager, format_hotkey_label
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
    if command.strip().upper() == "QUIT":
        sock.waitForReadyRead(min(timeout_ms, 200))
    sock.disconnectFromServer()
    return True


def restart_existing_instance(
    *,
    server_name: str = DEFAULT_IPC_NAME,
    wait_timeout_sec: float = 2.5,
) -> bool:
    """Ask a running Vayu HUD daemon to QUIT cleanly and wait up to `wait_timeout_sec`."""
    if not try_activate_existing_instance("QUIT", server_name=server_name):
        return False

    deadline = time.monotonic() + max(0.2, float(wait_timeout_sec))
    while time.monotonic() < deadline:
        probe = QLocalSocket()
        probe.connectToServer(server_name)
        still_alive = probe.waitForConnected(60)
        if still_alive:
            probe.disconnectFromServer()
            time.sleep(0.05)
        else:
            time.sleep(0.08)
            break
    QLocalServer.removeServer(server_name)
    return True


def start_ipc_server(
    ipc_name: str,
    hud: VayuHUD,
    controller: VayuUIController,
    quit_callback: Callable[[], None],
    parent: QObject | None = None,
) -> QLocalServer:
    """Start single-instance `QLocalServer` handling `SHOW`, `PTT`, and `QUIT` commands."""
    QLocalServer.removeServer(ipc_name)
    ipc_server = QLocalServer(parent)
    ipc_server.listen(ipc_name)

    def _on_ipc_connection() -> None:
        client = ipc_server.nextPendingConnection()
        if client is None:
            return
        if client.bytesAvailable() > 0 or client.waitForReadyRead(120):
            cmd = bytes(client.readAll()).decode("utf-8", errors="ignore").strip().upper()
            if cmd == "QUIT":
                client.write(b"BYE\n")
                client.waitForBytesWritten(80)
                client.close()
                client.deleteLater()
                quit_callback()
                return
            hud.capture_external_foreground()
            if hud.is_no_activate_mode:
                hud.show_passive()
            else:
                hud.show_and_focus()
            if cmd == "PTT":
                controller.start_ptt_async()
        client.close()
        client.deleteLater()

    ipc_server.newConnection.connect(_on_ipc_connection)
    return ipc_server


def create_tray_icon(
    hud: VayuHUD,
    controller: VayuUIController,
    settings: Settings,
) -> VayuTrayIcon | None:
    """Create and show tray icon unless `HUD_HIDE_TRAY` or unavailable OS tray."""
    if bool(settings.HUD_HIDE_TRAY) or not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    tray = VayuTrayIcon(hud, controller)
    tray.show()
    return tray


def register_hud_hotkeys(
    hotkeys: GlobalHotkeyManager,
    hud: VayuHUD,
    controller: VayuUIController,
    quit_callback: Callable[[], None],
) -> None:
    """Register global Windows hotkeys for the active profile (`single_key` or `legacy`)."""
    cfg = controller.settings
    profile = str(getattr(cfg, "HOTKEY_PROFILE", "single_key")).strip().lower()

    hotkeys.set_ghost_typing_check(lambda: bool(hud.is_ghost_typing_active))
    try:
        hotkeys.ghost_key_event.connect(
            hud.handle_ghost_hook_key, Qt.ConnectionType.UniqueConnection
        )
    except RuntimeError:
        pass

    if profile == "legacy":
        hotkeys.register(
            cfg.HUD_HOTKEY,
            lambda: (hud.capture_external_foreground(), hud.toggle_visibility()),
            label="Show / Hide HUD",
        )
        hotkeys.register(
            cfg.HUD_PTT_HOTKEY,
            lambda: (
                hud.capture_external_foreground(),
                hud.show_and_focus(),
                controller.start_ptt_async(),
            ),
            label="Push-to-Talk",
        )
        hotkeys.register(
            cfg.HUD_VISION_HOTKEY,
            lambda: (
                hud.capture_external_foreground(),
                hud.show_passive(),
                controller.capture_screen_async(hd=False),
            ),
            label="Passive Vision",
        )
        hotkeys.register(cfg.HUD_CLICK_THROUGH_HOTKEY, hud.toggle_click_through, label="Pass-Through")
        hotkeys.register(cfg.HUD_PANIC_HOTKEY, hud.panic_hide, label="Panic Hide")
        hotkeys.register(cfg.HUD_OPACITY_UP_HOTKEY, lambda: hud.step_opacity(0.1), label="Opacity +")
        hotkeys.register(cfg.HUD_OPACITY_DOWN_HOTKEY, lambda: hud.step_opacity(-0.1), label="Opacity -")
        hotkeys.register(cfg.HUD_QUIT_HOTKEY, quit_callback, label="Quit Vayu")
    else:
        hotkeys.enable_ll_hook(True)
        hotkeys.register(
            cfg.HOTKEY_TOGGLE_HUD,
            lambda: (hud.capture_external_foreground(), hud.toggle_visibility()),
            label="Show / Hide HUD",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_QUICK_VISION,
            lambda: (
                hud.capture_external_foreground(),
                hud.show_passive(),
                controller.quick_vision_answer_async(),
            ),
            label="Quick Vision Answer",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_QUICK_CLICK,
            lambda: (
                hud.capture_external_foreground(),
                hud.show_passive(),
                controller.quick_vision_click_async(),
            ),
            label="Quick Vision Click",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_PTT,
            lambda: (
                hud.capture_external_foreground(),
                hud.show_passive(),
                controller.start_ptt_async(),
            ),
            label="Push-to-Talk",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_PASS_THROUGH,
            hud.toggle_click_through,
            label="Pass-Through",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_PANIC_HIDE,
            hud.panic_hide,
            label="Panic Hide",
            allow_unmodified=True,
        )
        hotkeys.register(
            cfg.HOTKEY_QUIT,
            quit_callback,
            label="Quit Vayu",
            allow_unmodified=True,
        )
    hud.set_hotkey_diagnostics(registered=hotkeys.registered, failed=hotkeys.failed)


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
    restart: bool = False,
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

    if restart:
        restart_existing_instance(server_name=ipc_name, wait_timeout_sec=2.5)

    # Single-instance check: wake running tray daemon instead of spawning duplicate process
    cmd_signal = "PTT" if start_ptt else "SHOW"
    if try_activate_existing_instance(cmd_signal, server_name=ipc_name):
        return 0

    controller = VayuUIController(settings=cfg)
    hud = VayuHUD(controller)
    tray = create_tray_icon(hud, controller, cfg)
    use_ll = str(getattr(cfg, "HOTKEY_PROFILE", "single_key")).strip().lower() != "legacy"
    hotkeys = GlobalHotkeyManager(app, use_ll_hook=use_ll)

    cleaned_up = False
    ipc_server: QLocalServer | None = None

    def _cleanup() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        hotkeys.unregister_all()
        if ipc_server is not None:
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

    ipc_server = start_ipc_server(ipc_name, hud, controller, _quit_daemon, parent=app)
    register_hud_hotkeys(hotkeys, hud, controller, _quit_daemon)
    if tray is not None:
        tray.setToolTip(f"Vayu — {hotkeys.format_diagnostics()}")
        tray.quit_requested.connect(_quit_daemon)
        if hotkeys.failed:
            tray.showMessage(
                "Vayu Hotkey Conflict",
                ", ".join(f"{format_hotkey_label(k)} ({v})" for k, v in hotkeys.failed.items()),
            )
    app.aboutToQuit.connect(_cleanup)

    minimized = bool(cfg.HUD_START_MINIMIZED) if start_minimized is None else bool(start_minimized)
    if minimized:
        hud.hide_to_tray()
    elif hud.is_no_activate_mode:
        hud.show_passive()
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
