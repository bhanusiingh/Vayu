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
