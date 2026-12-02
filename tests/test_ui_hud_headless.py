"""Headless Qt UI tests (`QT_QPA_PLATFORM=offscreen`) for `VayuHUD` & `VayuUIController`."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.diagnostics import GpuResidencyStatus
from vayu.tools import build_default_registry
from vayu.ui.app import configure_zero_vram_qt
from vayu.ui.controller import VayuUIController
from vayu.ui.hud import VayuHUD
from vayu.ui.markdown_blocks import CodeBlockCard


@pytest.fixture(scope="module")
def qt_app():
    configure_zero_vram_qt()
    app = QApplication.instance() or QApplication([])
    return app


def _pump_until(app: QApplication, predicate, *, timeout_sec: float = 4.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.015)
    app.processEvents()
    assert predicate(), "Timed out waiting for Qt UI condition."


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "ui_test_mem.db"),
        DEFAULT_THINK=False,
        HUD_SPEAK_REPLIES=False,
    )


def test_hud_compact_to_expanded_code_card_copy_and_clear(
    qt_app: QApplication,
    tmp_path: Path,
) -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "content": "Here is C++:\n```cpp\nint solve() { return 42; }\n```\nO(1) time."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 10, "eval_duration": 100_000_000, "prompt_eval_count": 20},
        ]
    )

    cfg = _make_settings(tmp_path)
    brain = VayuBrain(settings=cfg, client=mock_client)
    registry = build_default_registry(cfg)
    controller = VayuUIController(
        settings=cfg,
        brain=brain,
        registry=registry,
        check_health_fn=lambda h, m: SimpleNamespace(reachable=True, model_present=True, error=None),
        check_vram_fn=lambda h, m: GpuResidencyStatus(
            model="qwen3.5:4b",
            loaded=True,
            size_bytes=3_000_000_000,
            size_vram_bytes=3_000_000_000,
            vram_percent=100.0,
        ),
    )
    hud = VayuHUD(controller)
    hud.show()
    qt_app.processEvents()

    try:
        # Compact idle initially
        assert hud.is_expanded is False
        assert hud.height() < 100

        done_flag = False

        def _on_done(_metrics):
            nonlocal done_flag
            done_flag = True

        controller.turn_finished.connect(_on_done)
        controller.submit_prompt_async("give me solve function")
        _pump_until(qt_app, lambda: done_flag)

        assert hud.is_expanded is True
        assert hud.height() >= 200
        assert len(hud.turns) == 1

        turn_widget = hud.turns[0]
        code_cards = turn_widget.findChildren(CodeBlockCard)
        assert len(code_cards) == 1
        assert code_cards[0].raw_code == "int solve() { return 42; }"

        # Verify 1-click Copy updates clipboard and button label
        code_cards[0]._copy_btn.click()
        qt_app.processEvents()
        assert QApplication.clipboard().text() == "int solve() { return 42; }"
        assert "Copied" in code_cards[0]._copy_btn.text()

        # Verify Clear collapses back to compact idle height
        hud._clear_btn.click()
        qt_app.processEvents()
        assert hud.turns == []
        assert hud.is_expanded is False
        assert hud.height() < 100
    finally:
        hud.close()
        controller.shutdown()


def test_hud_inline_confirmation_accept_and_cancel_non_blocking(
    qt_app: QApplication,
    tmp_path: Path,
) -> None:
    sent_calls: list[tuple[str, str]] = []
    cfg = _make_settings(tmp_path)
    registry = build_default_registry(cfg)
    registry.register(
        name="send_whatsapp_message",
        description="Mock WhatsApp",
        parameters={
            "type": "object",
            "properties": {"contact": {"type": "string"}, "message": {"type": "string"}},
            "required": ["contact", "message"],
        },
        handler=lambda contact, message, send=True: sent_calls.append((contact, message)) or "Sent",
        requires_confirmation=True,
    )

    def _turn_stream():
        return [
            iter(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "send_whatsapp_message", "arguments": {"contact": "Mom", "message": "Reached"}}}
                            ],
                        },
                        "done": False,
                    },
                    {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
                ]
            ),
            iter(
                [
                    {"message": {"role": "assistant", "content": "Handled."}, "done": False},
                    {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2, "eval_duration": 20_000_000},
                ]
            ),
        ]

    mock_client = MagicMock()
    mock_client.chat.side_effect = _turn_stream() + _turn_stream()

    brain = VayuBrain(settings=cfg, client=mock_client)
    agent = VayuAgent(brain=brain, registry=registry)
    controller = VayuUIController(
        settings=cfg,
        brain=brain,
        registry=registry,
        agent=agent,
        check_vram_fn=lambda h, m: GpuResidencyStatus(
            model="qwen3.5:4b",
            loaded=True,
            size_bytes=3_000_000_000,
            size_vram_bytes=3_000_000_000,
            vram_percent=100.0,
        ),
    )
    hud = VayuHUD(controller)
    hud.show()
    qt_app.processEvents()

    try:
        # 1. Accept via inline Confirm button
        done_count = 0
        controller.turn_finished.connect(lambda _m: None)

        def _inc_done(_m):
            nonlocal done_count
            done_count += 1

        controller.turn_finished.connect(_inc_done)
        controller.submit_prompt_async("message Mom saying Reached")
        _pump_until(qt_app, lambda: hud._pending_confirm_id is not None)
        assert not hud._confirm_card.isHidden()
        assert "Mom" in hud._confirm_details.text()

        hud._confirm_ok_btn.click()
        _pump_until(qt_app, lambda: done_count == 1)
        assert sent_calls == [("Mom", "Reached")]
        assert hud._confirm_card.isHidden()

        # 2. Cancel via inline Cancel button
        controller.submit_prompt_async("message Mom saying Reached")
        _pump_until(qt_app, lambda: hud._pending_confirm_id is not None)
        hud._confirm_cancel_btn.click()
        _pump_until(qt_app, lambda: done_count == 2)
        assert sent_calls == [("Mom", "Reached")]  # NOT executed second time
    finally:
        hud.close()
        controller.shutdown()


def test_hud_zero_vram_config_attribute_and_toggle_visibility(
    qt_app: QApplication,
    tmp_path: Path,
) -> None:
    cfg = _make_settings(tmp_path)
    controller = VayuUIController(
        settings=cfg,
        check_vram_fn=lambda h, m: GpuResidencyStatus(
            model="qwen3.5:4b",
            loaded=True,
            size_bytes=3_000_000_000,
            size_vram_bytes=3_000_000_000,
            vram_percent=100.0,
        ),
    )
    hud = VayuHUD(controller)
    hud.show()
    qt_app.processEvents()
    try:
        assert qt_app.testAttribute(Qt.ApplicationAttribute.AA_UseSoftwareOpenGL) is True
        assert controller.hud_visible is True
        hud.hide_to_tray()
        assert controller.hud_visible is False
        assert hud.isHidden() is True
    finally:
        hud.close()
        controller.shutdown()


class _Phase75FakeTTS:
    available = True
    fallback_reason = None
    is_speaking = False

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.stopped = 0

    def preload(self) -> bool:
        return True

    def set_first_audio_callback(self, callback: Any) -> None:
        _ = callback

    def speak_async(self, text: str) -> None:
        self.spoken.append(text)

    def wait_until_done(self, timeout: float | None = None) -> bool:
        _ = timeout
        return True

    def stop(self) -> None:
        self.stopped += 1

    def shutdown(self) -> None:
        self.stopped += 1


class _Phase75FakeSTT:
    is_loaded = True

    def preload(self) -> None:
        pass

    def transcribe(self, audio: Any) -> Any:
        from vayu.voice.stt import TranscriptionResult

        _ = audio
        return TranscriptionResult(text="hello stealth", language="en", latency_ms=5.0)


class _Phase75FakeAgent:
    def __init__(self, *, emit_vision: bool = False) -> None:
        from vayu.core.agent import VisionRouter

        self.vision_router = VisionRouter()
        self._emit_vision = emit_vision

    def run_turn(
        self,
        user_text: str,
        *,
        vision_mode: Any = None,
        think: bool = False,
        confirm_callback: Any = None,
        voice_mode: bool = False,
    ):
        from vayu.core.types import AgentEvent, TurnMetrics

        _ = (user_text, think, confirm_callback, voice_mode)
        if self._emit_vision or vision_mode in ("screen", "screen_hd"):
            yield AgentEvent(
                type="vision_capture",
                text="Captured screen 960x540",
                vision_source="screen",
            )
        yield AgentEvent(type="content", text="Silent reply OK.")
        yield AgentEvent(
            type="done",
            metrics=TurnMetrics(ttft_ms=12.0, total_ms=25.0, tokens_per_sec=90.0),
        )


def test_hud_phase75_stealth_title_clickthrough_opacity_and_panic(qt_app: Any, tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    from vayu.config import Settings
    from vayu.ui.app import create_tray_icon
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        HUD_STEALTH_WINDOW_TITLE="",
        HUD_HIDE_TRAY=True,
        HUD_OPACITY=0.96,
        HUD_SILENT_STEALTH=True,
        HUD_NO_ACTIVATE_ON_SHOW=True,
    )
    fake_tts = _Phase75FakeTTS()
    chimes: list[str] = []
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=fake_tts,  # type: ignore[arg-type]
        play_chime_fn=chimes.append,
    )
    hud = VayuHUD(controller)

    # Blank native title and tray hidden
    assert hud.windowTitle() == ""
    assert create_tray_icon(hud, controller, settings) is None
    assert controller.speak_replies is False
    assert "Silent" in hud._voice_pill.text()

    # No-activate passive show
    hud.show_and_focus()
    qt_app.processEvents()
    assert hud.isVisible() is True
    assert hud.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True

    # Click-through toggle
    assert hud.toggle_click_through() is True
    assert hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
    assert hud._passthrough_pill.isHidden() is False
    assert hud.toggle_click_through() is False
    assert hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is False
    assert hud._passthrough_pill.isHidden() is True

    # Opacity bounds [0.25, 0.98]
    assert hud.step_opacity(-2.0) == 0.25
    assert hud.windowOpacity() == pytest.approx(0.25, abs=0.02)
    assert hud.step_opacity(2.0) == 0.98
    assert hud.windowOpacity() == pytest.approx(0.98, abs=0.02)

    # Panic hide: instant hide + abort active TTS/voice
    hud.panic_hide()
    assert hud.isVisible() is False
    assert controller.hud_visible is False
    assert fake_tts.stopped >= 1
    assert controller._speech_cancelled.is_set()
    assert controller._hands_free_stop.is_set()
    controller._play_chime_fn("wake")
    assert chimes == []

    controller.shutdown()
    hud.close()


def test_hud_silent_stealth_and_stealth_verified_capture_bypass(qt_app: Any, tmp_path: Path) -> None:
    import time

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.voice.session import VoiceSession

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        HUD_SILENT_STEALTH=True,
    )
    fake_tts = _Phase75FakeTTS()
    chimes: list[str] = []
    agent = _Phase75FakeAgent(emit_vision=True)

    controller = VayuUIController(
        settings=settings,
        agent=agent,  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=fake_tts,  # type: ignore[arg-type]
        play_chime_fn=chimes.append,
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    controller.set_hud_visible(True)

    hide_requests: list[int] = []
    streamed: list[str] = []
    controller.hide_for_capture_requested.connect(
        lambda: (hide_requests.append(1), controller.acknowledge_hidden_for_capture())
    )
    controller.stream_delta.connect(streamed.append)

    # With stealth_verified=True, /screen skips the 150ms HUD hide/restore flicker
    controller.set_stealth_verified(True)
    controller._run_turn_blocking("look at my screen", vision_mode="screen", speak=True)
    qt_app.processEvents()
    assert hide_requests == []
    assert "".join(streamed) == "Silent reply OK."
    assert fake_tts.spoken == []

    # Without stealth_verified, /screen hides HUD briefly to capture cleanly
    controller.set_stealth_verified(False)
    controller._run_turn_blocking("look at my screen", vision_mode="screen", speak=False)
    qt_app.processEvents()
    assert len(hide_requests) == 1

    # VoiceSession respects HUD_SILENT_STEALTH=True (no chimes, no TTS, text intact)
    session = VoiceSession(
        agent=agent,  # type: ignore[arg-type]
        settings=settings,
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=fake_tts,  # type: ignore[arg-type]
        play_chime_fn=chimes.append,
    )
    session.play_chime_fn("wake")
    summary = session.process_text_command("test silent voice")
    assert chimes == []
    assert fake_tts.spoken == []
    assert summary.response_text == "Silent reply OK."
    assert summary.sentences_spoken == 0
    _ = time.perf_counter()

    controller.shutdown()


def test_hud_phase8_hotkey_diagnostics_capture_order_and_ipc_quit(
    qt_app: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes
    import sys

    from vayu.config import Settings
    from vayu.core.diagnostics import GpuResidencyStatus
    from vayu.ui.app import register_hud_hotkeys, start_ipc_server, try_activate_existing_instance
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hotkeys import GlobalHotkeyManager
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)

    if sys.platform == "win32":
        monkeypatch.setattr(
            ctypes.windll.user32,
            "RegisterHotKey",
            lambda _hwnd, _hid, _mod, vk: 0 if vk == ord("S") else 1,
        )
        monkeypatch.setattr(
            ctypes.windll.user32,
            "UnregisterHotKey",
            lambda _hwnd, _hid: 1,
        )

    mgr = GlobalHotkeyManager()
    monkeypatch.setattr(mgr, "install", lambda: None)

    quit_calls: list[bool] = []
    register_hud_hotkeys(mgr, hud, controller, lambda: quit_calls.append(True))

    if sys.platform == "win32":
        assert settings.HUD_VISION_HOTKEY in mgr.failed
        assert "Hotkey conflict:" in hud._speed_pill.text()
        assert "Passive Vision" in hud.toolTip() or "Hotkey conflicts:" in hud.toolTip()
        # Conflict remains visible even after GPU warmup completes
        hud._on_warmup_completed(
            GpuResidencyStatus(
                model=settings.MODEL_NAME,
                loaded=True,
                size_bytes=100,
                size_vram_bytes=100,
            ),
            "",
        )
        assert "Hotkey conflict:" in hud._speed_pill.text()

    # Verify hotkey callbacks snapshot non-Vayu foreground BEFORE showing HUD
    call_order: list[str] = []
    monkeypatch.setattr(hud, "capture_external_foreground", lambda: call_order.append("capture") or (1, "Ext"))
    monkeypatch.setattr(hud, "toggle_visibility", lambda: call_order.append("toggle"))
    hud_id = next(hid for hid, (combo, _cb) in mgr._callbacks.items() if combo == settings.HUD_HOTKEY)
    mgr._dispatch_id(hud_id)
    assert call_order == ["capture", "toggle"]

    # Verify QLocalServer handles "QUIT" cleanly across processes for --restart
    import os
    import subprocess

    ipc_name = f"vayu_test_quit_{tmp_path.name}"
    server = start_ipc_server(ipc_name, hud, controller, lambda: quit_calls.append(True), parent=qt_app)
    child_env = os.environ.copy()
    child_env["QT_QPA_PLATFORM"] = "offscreen"
    child_code = (
        "from PySide6.QtCore import QCoreApplication; "
        "from vayu.ui.app import try_activate_existing_instance; "
        "app = QCoreApplication(['ipc-test']); "
        f"print(try_activate_existing_instance('QUIT', server_name={ipc_name!r}, timeout_ms=500))"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=child_env,
    )
    try:
        _pump_until(qt_app, lambda: bool(quit_calls), timeout_sec=12.0)
        out, _ = proc.communicate(timeout=10.0)
        assert "True" in out
        assert quit_calls == [True]
    finally:
        if proc.poll() is None:
            proc.kill()
        server.close()
        mgr.unregister_all()
        controller.shutdown()
        hud.close()


def test_hud_phase85_fullscreen_opt_in_click_banner_and_ollama_offline(
    qt_app: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vayu.config import Settings
    from vayu.ui import theme
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    hud.show()
    qt_app.processEvents()

    try:
        # 1. Must NEVER start full-screen by default
        assert hud.is_fullscreen is False
        assert hud.width() == theme.HUD_WIDTH
        compact_rect = hud.geometry()

        stealth_calls: list[int] = []
        orig_apply = hud._apply_native_stealth

        def _spy_stealth(*args: Any, **kwargs: Any):
            stealth_calls.append(1)
            return orig_apply(*args, **kwargs)

        monkeypatch.setattr(hud, "_apply_native_stealth", _spy_stealth)

        # 2. Enter Full-Screen -> monitor geometry + centered <=960px content + re-applies stealth
        assert hud.toggle_fullscreen() is True
        qt_app.processEvents()
        assert hud.is_fullscreen is True
        screen = hud._resolve_active_screen()
        assert screen is not None
        avail = screen.availableGeometry()
        assert hud.width() >= theme.HUD_WIDTH
        assert hud.height() >= 420
        if avail.width() > theme.HUD_FULLSCREEN_MAX_CONTENT_WIDTH:
            margins = hud._main_layout.contentsMargins()
            assert margins.left() >= (avail.width() - theme.HUD_FULLSCREEN_MAX_CONTENT_WIDTH) // 2
        assert hud._container.property("fullscreen") == "true"
        assert "Exit Full Screen" in hud._fullscreen_btn.toolTip()
        assert len(stealth_calls) >= 1

        # 3. Exit Full-Screen -> restores exact compact 680px floating geometry & re-applies stealth
        assert hud.toggle_fullscreen() is False
        qt_app.processEvents()
        assert hud.is_fullscreen is False
        assert hud.width() == theme.HUD_WIDTH
        assert hud.geometry().x() == compact_rect.x()
        assert hud._container.property("fullscreen") == "false"
        assert len(stealth_calls) >= 2

        # 4. Amber Click-to-Write banner & Ollama Offline badge
        hud._on_click_to_write_status("Click anywhere to write... (Esc to cancel)", True)
        assert hud._click_banner.isHidden() is False
        assert "Esc to cancel" in hud._click_banner.text()
        hud._on_click_to_write_status("", False)
        assert hud._click_banner.isHidden() is True

        hud._on_warmup_completed(None, "Ollama Offline (connection refused)")
        assert hud._gpu_pill.text() == "Ollama Offline"
    finally:
        controller.shutdown()
        hud.close()
