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
                text="Captured screen 1280x720",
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
        HOTKEY_PROFILE="legacy",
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
        speed_hint = str(hud._speed_pill.property("vayu_hint") or "")
        assert "Passive Vision" in speed_hint or "Hotkey conflicts:" in speed_hint
        assert hud.toolTip() == ""
        assert hud._speed_pill.toolTip() == ""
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
        assert "Exit Full Screen" in str(hud._fullscreen_btn.property("vayu_hint") or "")
        assert hud._fullscreen_btn.toolTip() == ""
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


def test_hud_phase86_zero_tooltips_inline_hints_and_shortcuts_drawer(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QLabel, QWidget

    from vayu.config import Settings
    from vayu.ui import theme
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD
    from vayu.ui.markdown_blocks import CodeBlockCard

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        HOTKEY_PROFILE="legacy",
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
        # 1. Collapsed by default: shortcuts closed, compact bar keeps footer visible with no inline hint active
        assert hud.is_shortcuts_open is False
        assert hud._shortcuts_card.isHidden() is True
        assert hud.height() < 100
        assert hud._footer_widget.isHidden() is False
        assert hud.is_inline_hint_visible is False
        assert hud._clear_btn.isHidden() is True

        # 2. Zero native Qt toolTip strings anywhere on HUD or child widgets
        assert hud.toolTip() == ""
        for widget in hud.findChildren(QWidget):
            assert widget.toolTip() == ""

        # 3. Dynamically render a code card and verify ToolTip events are hard-blocked everywhere
        hud._on_user_submitted("show code")
        hud._on_stream_delta("```python\nx = 1\n```")
        hud._on_turn_finished({"used_fast_path": False, "latency_ms": 12.0})
        qt_app.processEvents()

        code_cards = hud.findChildren(CodeBlockCard)
        assert len(code_cards) == 1
        assert hud._clear_btn.isHidden() is False

        for target in (
            hud,
            hud._ptt_btn,
            hud._screen_btn,
            hud._help_btn,
            hud._stealth_pill,
            code_cards[0],
        ):
            assert target.toolTip() == ""
            assert QApplication.sendEvent(target, QEvent(QEvent.Type.ToolTip)) is True

        # Clear history back to compact bar before checking 0px inline hint jump
        hud._on_history_cleared()
        qt_app.processEvents()
        assert hud._clear_btn.isHidden() is True
        assert hud.height() < 100
        compact_h = hud.height()

        # 4. Inline hover hints show inside footer bar with zero layout height jump
        QApplication.sendEvent(hud._ptt_btn, QEvent(QEvent.Type.Enter))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is True
        assert "Push-to-Talk" in hud._inline_hint_label.text()
        assert hud.height() == compact_h

        QApplication.sendEvent(hud._ptt_btn, QEvent(QEvent.Type.Leave))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is False
        assert hud._inline_hint_label.text() == ""
        assert hud.height() == compact_h

        QApplication.sendEvent(hud._stealth_pill, QEvent(QEvent.Type.Enter))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is True
        assert "Stealth" in hud._inline_hint_label.text()
        assert hud.height() == compact_h

        QApplication.sendEvent(hud._stealth_pill, QEvent(QEvent.Type.Leave))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is False

        # 5. Embedded Shortcuts Drawer opens/closes via ? button, F1, and Esc + updates status dots
        hud._help_btn.click()
        qt_app.processEvents()
        assert hud.is_shortcuts_open is True
        assert hud._shortcuts_card.isHidden() is False
        assert hud.height() > compact_h
        drawer_labels = [lbl.text() for lbl in hud._shortcuts_card.findChildren(QLabel)]
        joined = "\n".join(drawer_labels)
        for expected in (
            "Show / Hide HUD",
            "Push-to-Talk",
            "Passive Screen Vision",
            "Click-Through Pass-Through",
            "Opacity Up / Down",
            "Panic Hide",
            "Quit Vayu",
            "Full-Screen Workspace",
            "Stop Speech / Hide",
        ):
            assert expected in joined

        # Conflict diagnostics flip Vision dot to Amber while leaving HUD dot Emerald
        hud.set_hotkey_diagnostics(
            registered={settings.HUD_HOTKEY: "Show / Hide HUD"},
            failed={settings.HUD_VISION_HOTKEY: "Already registered"},
        )
        qt_app.processEvents()
        hud_dot = next(dot for keys, dot in hud._shortcut_dots if settings.HUD_HOTKEY in keys)
        vision_dot = next(dot for keys, dot in hud._shortcut_dots if settings.HUD_VISION_HOTKEY in keys)
        assert theme.STATUS_EMERALD in hud_dot.styleSheet()
        assert theme.STATUS_AMBER in vision_dot.styleSheet()

        # Esc closes drawer without hiding HUD and restores compact height
        esc_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        hud.keyPressEvent(esc_ev)
        qt_app.processEvents()
        assert hud.is_shortcuts_open is False
        assert hud.isVisible() is True
        assert hud.height() == compact_h

        # F1 toggles Shortcuts Drawer open and closed cleanly
        f1_open = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F1, Qt.KeyboardModifier.NoModifier)
        hud.keyPressEvent(f1_open)
        qt_app.processEvents()
        assert hud.is_shortcuts_open is True

        f1_close = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F1, Qt.KeyboardModifier.NoModifier)
        hud.keyPressEvent(f1_close)
        qt_app.processEvents()
        assert hud.is_shortcuts_open is False
        assert hud.height() == compact_h
    finally:
        controller.shutdown()
        hud.close()


def test_hud_phase87_centered_spawn_free_drag_reset_and_remember(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QEvent, QPoint, QPointF, QPropertyAnimation, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QWidget

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    # 1. Default HUD_OPEN_POSITION="center", HUD_DRAGGABLE=True, HUD_RESET_POSITION_ON_SHOW=True
    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        HUD_OPEN_POSITION="center",
        HUD_DRAGGABLE=True,
        HUD_RESET_POSITION_ON_SHOW=True,
        HUD_ANIMATION_ENABLED=True,
        HUD_ANIMATION_WAVE_ENABLED=True,
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    try:
        hud.show_and_focus()
        _pump_until(
            qt_app,
            lambda: hud._pos_anim.state() != QPropertyAnimation.State.Running,
            timeout_sec=1.5,
        )
        screen = hud._resolve_active_screen()
        assert screen is not None
        avail = screen.availableGeometry()
        expected_center = QPoint(
            avail.x() + (avail.width() - hud.width()) // 2,
            avail.y() + (avail.height() - hud.height()) // 2,
        )
        assert hud.pos() == expected_center

        # Clicking over interactive _input or button must NOT start a drag
        input_pt = QPointF(hud._input.geometry().center())
        press_input = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            input_pt,
            QPointF(hud.mapToGlobal(input_pt.toPoint())),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        hud.mousePressEvent(press_input)
        assert hud._drag_offset is None

        # Grabbing non-interactive bar moves HUD smoothly and preserves position while open
        grab_local = QPointF(hud._orb.geometry().center())
        start_global = QPointF(hud.mapToGlobal(grab_local.toPoint()))
        hud.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                grab_local,
                start_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert hud._drag_offset is not None
        hud.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                grab_local,
                start_global + QPointF(90.0, 55.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                grab_local,
                start_global + QPointF(90.0, 55.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        dragged_pos = hud.pos()
        assert dragged_pos != expected_center
        assert hud._user_dragged is True
        assert hud._user_repositioned is True

        # Expanding turns while open must keep dragged top-left anchor stable
        hud._on_user_submitted("drag test")
        qt_app.processEvents()
        assert hud.pos() == dragged_pos

        # Re-summon from hidden with HUD_RESET_POSITION_ON_SHOW=True re-centers cleanly
        hud._on_history_cleared()
        hud.hide_to_tray()
        hud.show_and_focus()
        _pump_until(
            qt_app,
            lambda: hud._pos_anim.state() != QPropertyAnimation.State.Running,
            timeout_sec=1.5,
        )
        assert hud.pos() == expected_center

        # Drag must be ignored when click-through or fullscreen is active
        hud.toggle_click_through()
        pos_before_blocked = hud.pos()
        g_pt = QPointF(hud.mapToGlobal(grab_local.toPoint()))
        hud.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                grab_local,
                g_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                grab_local,
                g_pt + QPointF(70.0, 40.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert hud.pos() == pos_before_blocked
        hud.toggle_click_through()

        assert hud.toggle_fullscreen() is True
        fs_pos = hud.pos()
        hud.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                grab_local,
                g_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                grab_local,
                g_pt + QPointF(50.0, 50.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert hud.pos() == fs_pos
        assert hud.toggle_fullscreen() is False

        # HUD_DRAGGABLE=False blocks drag cleanly
        settings.HUD_DRAGGABLE = False
        hud._sync_drag_cursor()
        assert hud.cursor().shape() == Qt.CursorShape.ArrowCursor
        no_drag_pos = hud.pos()
        hud.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                grab_local,
                g_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                grab_local,
                g_pt + QPointF(40.0, 40.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert hud.pos() == no_drag_pos
    finally:
        controller.shutdown()
        hud.close()

    # 2. HUD_OPEN_POSITION="remember" preserves dragged position across hide/show
    remember_settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem2.db"),
        HUD_OPEN_POSITION="remember",
        HUD_ANIMATION_ENABLED=False,
    )
    ctrl_rem = VayuUIController(
        settings=remember_settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud_rem = VayuHUD(ctrl_rem)
    try:
        hud_rem.show_and_focus()
        grab = QPointF(hud_rem._orb.geometry().center())
        sg = QPointF(hud_rem.mapToGlobal(grab.toPoint()))
        hud_rem.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                grab,
                sg,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud_rem.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                grab,
                sg + QPointF(65.0, -45.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        hud_rem.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                grab,
                sg + QPointF(65.0, -45.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        saved_spot = hud_rem.pos()
        hud_rem.hide_to_tray()
        hud_rem.show_and_focus()
        assert hud_rem.pos() == saved_spot
    finally:
        ctrl_rem.shutdown()
        hud_rem.close()

    # 3. Default Settings() uses HUD_OPEN_POSITION="top_center" & HUD_TOP_MARGIN_PX=10
    top_settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem3.db"),
        HUD_ANIMATION_ENABLED=True,
        HUD_ANIMATION_WAVE_ENABLED=True,
    )
    assert top_settings.HUD_OPEN_POSITION == "top_center"
    assert top_settings.HUD_TOP_MARGIN_PX == 10
    ctrl_top = VayuUIController(
        settings=top_settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud_top = VayuHUD(ctrl_top)
    try:
        hud_top.show_and_focus()
        _pump_until(
            qt_app,
            lambda: hud_top._pos_anim.state() != QPropertyAnimation.State.Running,
            timeout_sec=1.5,
        )
        scr = hud_top._resolve_active_screen()
        assert scr is not None
        avail_top = scr.availableGeometry()
        assert hud_top.x() == avail_top.x() + (avail_top.width() - hud_top.width()) // 2
        assert hud_top.y() == avail_top.y() + 10
        assert hud_top._wave_overlay.y() >= avail_top.y()
        for w in hud_top.findChildren(QWidget):
            assert w.toolTip() == ""
    finally:
        ctrl_top.shutdown()
        hud_top.close()


def test_hud_phase87_summon_animation_panic_hide_and_reduced_motion(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QPropertyAnimation
    from PySide6.QtWidgets import QWidget

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    fake_tts = _Phase75FakeTTS()
    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem_anim.db"),
        HUD_ANIMATION_ENABLED=True,
        HUD_ANIMATION_WAVE_ENABLED=True,
        HUD_OPACITY=0.96,
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=fake_tts,  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    try:
        hud.show_and_focus()
        assert hud.isVisible() is True
        assert hud._opacity_anim.state() == QPropertyAnimation.State.Running
        assert hud._pos_anim.state() == QPropertyAnimation.State.Running
        assert hud._rim_glow.is_active is True
        assert hud._wave_overlay.is_active is True
        assert hud._wave_overlay.isVisible() is True
        assert hud._wave_overlay.toolTip() == ""

        # Panic hide cancels all animations and hides both HUD & wave overlay immediately
        hud.panic_hide()
        assert hud.isVisible() is False
        assert hud._opacity_anim.state() != QPropertyAnimation.State.Running
        assert hud._pos_anim.state() != QPropertyAnimation.State.Running
        assert hud._rim_glow.is_active is False
        assert hud._wave_overlay.is_active is False
        assert hud._wave_overlay.isVisible() is False
        assert fake_tts.stopped >= 1
    finally:
        controller.shutdown()
        hud.close()

    # Reduced motion (HUD_ANIMATION_ENABLED=False) skips animations & wave overlay cleanly
    rm_settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem_rm.db"),
        HUD_ANIMATION_ENABLED=False,
        HUD_ANIMATION_WAVE_ENABLED=True,
        HUD_OPACITY=0.92,
    )
    ctrl_rm = VayuUIController(
        settings=rm_settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud_rm = VayuHUD(ctrl_rm)
    try:
        hud_rm.show_and_focus()
        assert hud_rm.isVisible() is True
        assert hud_rm._opacity_anim.state() != QPropertyAnimation.State.Running
        assert hud_rm._pos_anim.state() != QPropertyAnimation.State.Running
        assert hud_rm._rim_glow.is_active is False
        assert hud_rm._wave_overlay.is_active is False
        assert hud_rm._wave_overlay.isVisible() is False
        assert hud_rm.windowOpacity() == pytest.approx(0.92, abs=0.02)
        assert hud_rm.toolTip() == ""
        for w in hud_rm.findChildren(QWidget):
            assert w.toolTip() == ""
    finally:
        ctrl_rm.shutdown()
        hud_rm.close()


def test_hud_phase9_cursor_mode_pill_and_panic_hide(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem_p9.db"),
        HUD_ANIMATION_ENABLED=False,
    )
    assert settings.HUD_OPEN_POSITION == "top_center"
    assert settings.HUD_TOP_MARGIN_PX == 10
    assert settings.CURSOR_MODE == "virtual"

    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    try:
        hud.show_and_focus()
        scr = hud._resolve_active_screen()
        assert scr is not None
        assert hud.y() == scr.availableGeometry().y() + 10

        # Cursor mode footer pill starts as "Cursor: Vayu" and toggles cleanly via click
        assert hud._cursor_pill.text() == "Cursor: Vayu"
        assert hud._cursor_pill.toolTip() == ""
        assert QApplication.sendEvent(hud._cursor_pill, QEvent(QEvent.Type.ToolTip)) is True
        assert "Virtual" in str(hud._cursor_pill.property("vayu_hint") or "")

        hud._cursor_pill.click()
        qt_app.processEvents()
        assert controller.cursor_mode == "real"
        assert hud._cursor_pill.text() == "Cursor: Real"

        hud._cursor_pill.click()
        qt_app.processEvents()
        assert controller.cursor_mode == "virtual"
        assert hud._cursor_pill.text() == "Cursor: Vayu"

        # Virtual cursor overlay shows cleanly and hides immediately on panic_hide()
        controller._on_cursor_overlay_event("click", 320, 240, True)
        qt_app.processEvents()
        assert hud._cursor_overlay.isVisible() is True
        assert hud._cursor_overlay.toolTip() == ""

        hud.panic_hide()
        qt_app.processEvents()
        assert hud._cursor_overlay.isVisible() is False
        assert hud.isVisible() is False

        for w in hud.findChildren(QWidget):
            assert w.toolTip() == ""
    finally:
        controller.shutdown()
        hud.close()


def test_hud_phase92_toolbar_cursor_toggle_and_non_overlapping_hint_row(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        _env_file=None,
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem_p92.db"),
        HUD_ANIMATION_ENABLED=False,
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    hud.show_and_focus()
    qt_app.processEvents()

    try:
        compact_h = hud.height()
        assert compact_h < 100
        assert hud._hint_strip.isVisible() is True
        assert hud._hint_strip.height() == 18
        assert hud._telemetry_page.isVisible() is True
        assert hud._cursor_btn.isVisible() is True
        assert hud._cursor_btn.toolTip() == ""
        assert hud._cursor_btn.property("cursor_mode") == "virtual"
        assert "Virtual Stealth" in str(hud._cursor_btn.property("vayu_hint") or "")
        assert hud._cursor_pill.text() == "Cursor: Vayu"

        # Dedicated 18px hint row sits strictly above the bottom telemetry strip (non-overlapping)
        hint_in_container = hud._hint_strip.geometry()
        footer_in_container = hud._footer_widget.geometry()
        assert hint_in_container.bottom() < footer_in_container.top()
        assert hint_in_container.intersects(footer_in_container) is False
        assert hud._hint_label is hud._inline_hint_label

        # Add one turn so Clear button is also visible and verify hover never hides or covers footer widgets
        hud._on_user_submitted("hello")
        qt_app.processEvents()
        expanded_h = hud.height()
        assert hud._clear_btn.isVisible() is True

        # Hover top toolbar cursor toggle -> updates _hint_label, zero height jump, footer stays visible
        QApplication.sendEvent(hud._cursor_btn, QEvent(QEvent.Type.Enter))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is True
        assert "Cursor: Vayu" in hud._hint_label.text()
        assert hud._telemetry_page.isVisible() is True
        assert hud._cursor_pill.isVisible() is True
        assert hud._clear_btn.isVisible() is True
        assert hud.height() == expanded_h

        # Clicking top toolbar cursor toggle flips virtual -> real and syncs both _cursor_btn & _cursor_pill
        hud._cursor_btn.click()
        qt_app.processEvents()
        assert controller.cursor_mode == "real"
        assert hud._cursor_btn.property("cursor_mode") == "real"
        assert hud._cursor_pill.text() == "Cursor: Real"
        assert "Real" in hud._hint_label.text()
        QApplication.sendEvent(hud._cursor_btn, QEvent(QEvent.Type.Leave))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is False

        # Hover bottom cursor pill -> pill & sibling footer controls stay visible, uncovered, & clickable
        QApplication.sendEvent(hud._cursor_pill, QEvent(QEvent.Type.Enter))
        qt_app.processEvents()
        assert hud.is_inline_hint_visible is True
        assert "Hardware Cursor" in hud._hint_label.text()
        assert hud._telemetry_page.isVisible() is True
        assert hud._cursor_pill.isVisible() is True
        assert hud._stealth_pill.isVisible() is True
        assert hud._clear_btn.isVisible() is True
        assert hud.height() == expanded_h

        # Clicking bottom pill directly while hovering toggles back to virtual
        hud._cursor_pill.click()
        qt_app.processEvents()
        assert controller.cursor_mode == "virtual"
        assert hud._cursor_btn.property("cursor_mode") == "virtual"
        assert hud._cursor_pill.text() == "Cursor: Vayu"
        QApplication.sendEvent(hud._cursor_pill, QEvent(QEvent.Type.Leave))
        qt_app.processEvents()

        # Hover Clear button -> updates _hint_label while keeping Clear & footer pills visible
        QApplication.sendEvent(hud._clear_btn, QEvent(QEvent.Type.Enter))
        qt_app.processEvents()
        assert "Clear Conversation History" in hud._hint_label.text()
        assert hud._clear_btn.isVisible() is True
        assert hud._telemetry_page.isVisible() is True
        QApplication.sendEvent(hud._clear_btn, QEvent(QEvent.Type.Leave))
        qt_app.processEvents()

        # Zero native QToolTip strings anywhere across all VayuHUD children
        assert hud.toolTip() == ""
        for w in hud.findChildren(QWidget):
            assert w.toolTip() == ""
    finally:
        controller.shutdown()
        hud.close()


def test_hud_phase94_zero_horizontal_overflow_wrapping_pills_and_compact_errors(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtWidgets import QLabel, QWidget

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.flow_layout import FlowLayout
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        _env_file=None,
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem_p94.db"),
        HUD_ANIMATION_ENABLED=False,
    )
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    hud = VayuHUD(controller)
    hud.show_and_focus()
    qt_app.processEvents()

    try:
        # Submit a 250-char unspaced string + append 7 tool/vision pills + 250-char unspaced error
        long_unspaced_user = "https://example.com/" + ("superlongtoken_" * 16)
        hud._on_user_submitted(long_unspaced_user)
        for i in range(7):
            hud._on_tool_event(f"tool_badge_{i}", f"step_{i}", False, True)
        long_err = "Microphone capture failed: " + ("PortAudioError_MME_error_1_" * 10)
        hud._on_error(long_err)
        qt_app.processEvents()

        # 1. Scrollbar horizontal maximum is strictly 0 and no child exceeds viewport width
        vp_w = hud._scroll.viewport().width()
        assert vp_w > 0
        assert hud._scroll.horizontalScrollBar().maximum() == 0
        assert hud._body_content.width() <= vp_w
        turn = hud.turns[0]
        assert isinstance(turn._pills_layout, FlowLayout)
        pills = [
            w for w in turn._pills_widget.findChildren(QLabel)
            if w.parent() is turn._pills_widget
        ]
        assert len(pills) == 7
        distinct_rows = {p.geometry().y() for p in pills}
        assert len(distinct_rows) >= 2  # wrapped onto multiple rows inside container!
        for w in turn.findChildren(QWidget):
            if w.isVisible() and w.parent() is turn:
                assert w.width() <= vp_w

        # 2. Footer error pill displays concise non-clipped status badge
        assert hud._speed_pill.text() == "Mic Error"
        assert "Microphone" in str(hud._speed_pill.property("vayu_hint") or "")
    finally:
        controller.shutdown()
        hud.close()


def test_hud_phase95_ghost_buttons_shortcuts_and_topmost_lifecycle(
    qt_app: Any,
    tmp_path: Path,
) -> None:
    from PySide6.QtWidgets import QLabel

    from vayu.config import Settings
    from vayu.ui.controller import VayuUIController
    from vayu.ui.hud import VayuHUD

    settings = Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        HUD_ANIMATION_ENABLED=False,
    )
    submitted: list[tuple[str, Any]] = []
    controller = VayuUIController(
        settings=settings,
        agent=_Phase75FakeAgent(),  # type: ignore[arg-type]
        stt=_Phase75FakeSTT(),  # type: ignore[arg-type]
        tts=_Phase75FakeTTS(),  # type: ignore[arg-type]
        check_vram_fn=lambda *_a: None,  # type: ignore[return-value]
    )
    controller.submit_prompt_async = lambda text, **kw: submitted.append((text, kw.get("vision_mode")))  # type: ignore[method-assign]
    hud = VayuHUD(controller)
    try:
        assert hud.is_no_activate_mode is True
        assert settings.HOTKEY_PROFILE == "single_key"
        assert hud._topmost_timer.interval() == 180

        hud.show_and_focus()
        qt_app.processEvents()
        assert hud._topmost_timer.isActive() is True

        # Top toolbar Quick Answer (F9) and Quick Click (F10) icon buttons work with zero tooltips
        assert hud._quick_vision_btn.toolTip() == ""
        assert hud._quick_click_btn.toolTip() == ""
        hud._quick_vision_btn.click()
        hud._quick_click_btn.click()
        assert len(submitted) == 2
        assert submitted[0][1] == "screen"
        assert "click_target_id" in submitted[1][0]

        # Embedded shortcuts card displays single-key bindings dynamically
        hud.toggle_shortcuts()
        qt_app.processEvents()
        drawer_text = "\n".join(lbl.text() for lbl in hud._shortcuts_card.findChildren(QLabel))
        for expected in ("F8", "F9", "F10", "F7", "F6", "Pause", "ScrollLock"):
            assert expected in drawer_text

        hud.hide_to_tray()
        qt_app.processEvents()
        assert hud._topmost_timer.isActive() is False
    finally:
        controller.shutdown()
        hud.close()
