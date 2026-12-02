"""Unit tests for Phase 9.1 WinRT OCR, UIAutomation, 0-1000 click grid, and click grounding."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from vayu.core.agent import _SIDE_EFFECT_TOOLS, _vision_requires_tools
from vayu.core.prompts import build_system_prompt
from vayu.tools.builtin import build_default_registry
from vayu.tools.screen_grounding import (
    _run_uia_control_script,
    _run_winrt_ocr_script,
    click_screen_text,
    click_ui_element,
    find_text_on_screen,
    find_ui_control,
)
from vayu.vision.capture import capture_by_mode, draw_click_grid
from vayu.vision.router import VisionRouter


def test_find_and_click_screen_text_skips_hud_and_clicks_exact_center(tmp_path: Path) -> None:
    dummy_png = tmp_path / "screen.png"
    dummy_png.write_bytes(b"png")

    ocr_lines = [
        # Inside VayuHUD rect (top-center 620..1300, 10..88) -> must be ignored!
        {
            "text": "Eastern Ganga Dynasty",
            "words": [
                {"text": "Eastern", "x": 700, "y": 25, "w": 60, "h": 18},
                {"text": "Ganga", "x": 766, "y": 25, "w": 55, "h": 18},
                {"text": "Dynasty", "x": 826, "y": 25, "w": 65, "h": 18},
            ],
        },
        # Actual webpage MCQ option below HUD
        {
            "text": "B) Eastern Ganga Dynasty",
            "words": [
                {"text": "B)", "x": 200, "y": 540, "w": 22, "h": 20},
                {"text": "Eastern", "x": 230, "y": 540, "w": 60, "h": 20},
                {"text": "Ganga", "x": 296, "y": 540, "w": 54, "h": 20},
                {"text": "Dynasty", "x": 356, "y": 540, "w": 64, "h": 20},
            ],
        },
    ]

    matches = find_text_on_screen(
        "Eastern Ganga Dynasty",
        capture_png_fn=lambda _m: (dummy_png, (0, 0, 1920, 1080)),
        ocr_runner_fn=lambda _p: ocr_lines,
        own_rects_fn=lambda: [(620, 10, 1300, 88)],
    )
    assert len(matches) == 1
    hit = matches[0]
    # Center should target "Eastern Ganga Dynasty" words [230..420, 540..560], skipping "B)" and HUD hit!
    assert hit["cx"] == (230 + (356 + 64)) // 2  # 325
    assert hit["cy"] == 550

    clicked: list[dict[str, Any]] = []
    msg = click_screen_text(
        "Eastern Ganga Dynasty",
        find_text_fn=lambda _q: matches,
        click_fn=lambda **kw: clicked.append(kw) or "Executed virtual left click at pixel (325, 550).",
    )
    assert "Eastern Ganga Dynasty" in msg
    assert clicked == [{"action": "click", "x": 325, "y": 550, "button": "left", "coord_space": "pixel"}]

    # Missing text returns honest Error with closest detected snippets instead of claiming Done
    miss = click_screen_text(
        "Nonexistent Option Z",
        find_text_fn=lambda q: [] if q else [{"text": "B) Eastern Ganga Dynasty"}],
    )
    assert miss.startswith("Error:")
    assert "Done: Clicked" not in miss


def test_find_and_click_ui_element_locates_close_button_and_validates_scripts(tmp_path: Path) -> None:
    elements = [
        {"name": "Close", "automation_id": "Close", "control_type": "Button", "window_title": "VayuHUD", "x": 1270, "y": 12, "w": 24, "h": 24, "cx": 1282, "cy": 24},
        {"name": "Close", "automation_id": "Close", "control_type": "Button", "window_title": "Windows PowerShell", "x": 1460, "y": 40, "w": 46, "h": 30, "cx": 1483, "cy": 55},
        {"name": "Maximize", "automation_id": "Maximize", "control_type": "Button", "window_title": "Windows PowerShell", "x": 1414, "y": 40, "w": 46, "h": 30, "cx": 1437, "cy": 55},
    ]

    hits = find_ui_control(
        "Close",
        window_title="PowerShell",
        uia_runner_fn=lambda _n, _w: elements,
        own_rects_fn=lambda: [(620, 10, 1300, 88)],
    )
    assert len(hits) == 1
    assert hits[0]["window_title"] == "Windows PowerShell"
    assert (hits[0]["cx"], hits[0]["cy"]) == (1483, 55)

    clicked: list[dict[str, Any]] = []
    ok_msg = click_ui_element(
        "Close",
        window_title="PowerShell",
        find_ui_fn=lambda _n, _w: hits,
        click_fn=lambda **kw: clicked.append(kw) or "Clicked left at pixel (1483, 55).",
    )
    assert "Windows PowerShell" in ok_msg
    assert clicked == [{"action": "click", "x": 1483, "y": 55, "button": "left", "coord_space": "pixel"}]

    miss_msg = click_ui_element("Close", window_title="NonExistentApp", find_ui_fn=lambda *_a: [])
    assert miss_msg.startswith("Error:")

    # Verify PowerShell runners use hidden flags (shell=False, CREATE_NO_WINDOW)
    ps_calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        ps_calls.append({"cmd": cmd, "kw": kw})
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "lines": [], "elements": []}), stderr="")

    _run_winrt_ocr_script(tmp_path / "shot.png", run_fn=fake_run)
    _run_uia_control_script("Close", "PowerShell", run_fn=fake_run)
    for call in ps_calls:
        assert call["cmd"][0] == "powershell.exe"
        assert "-WindowStyle" in call["cmd"] and "Hidden" in call["cmd"]
        assert call["kw"].get("shell") is False


def test_vision_router_click_grid_and_pillow_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    router = VisionRouter()
    for p in (
        "see the mcq in screen and click on the correct option",
        "click again its not clicked",
        "click the cross icon of terminal",
    ):
        assert router.detect(p) == "screen"
        assert router.needs_click_grid(p) is True
        assert _vision_requires_tools(p) is True

    # Non-click & click-to-write prompts stay clean
    assert router.needs_click_grid("write this where I click") is False
    assert router.detect("write this where I click") is None
    assert router.needs_click_grid("what is on my screen") is False
    assert router.detect("what is on my screen") == "screen"

    # Grid overlay preserves non-grid captures untouched while rendering 1280px labeled grid when enabled
    raw_img = Image.new("RGB", (1920, 1080), (240, 240, 240))

    class _FakeShot:
        def __init__(self, img: Image.Image) -> None:
            self.size = img.size
            self.bgra = img.convert("RGBA").tobytes("raw", "BGRA")

    class _FakeMSS:
        monitors = [
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def grab(self, _reg: dict[str, int]) -> _FakeShot:
            return _FakeShot(raw_img)

    monkeypatch.setattr("vayu.vision.capture._create_mss", lambda: _FakeMSS())

    plain = capture_by_mode("screen", max_width=960, click_grid=False)
    assert plain.width == 960
    plain_pil = Image.open(io.BytesIO(base64.b64decode(plain.base64_jpeg)))
    assert plain_pil.getpixel((192, 192))[2] >= 230  # unperturbed bright gray

    grid_cap = capture_by_mode("screen", max_width=960, click_grid=True)
    assert grid_cap.width == 1280
    assert grid_cap.height == 720
    grid_pil = Image.open(io.BytesIO(base64.b64decode(grid_cap.base64_jpeg)))
    # Top pill/line along x = round(100/1000 * 1279) = 128 deviates cleanly from solid (240,240,240)
    assert grid_pil.getpixel((128, 360)) != (240, 240, 240)

    # Direct helper check
    gridded = draw_click_grid(Image.new("RGB", (1000, 500), (20, 20, 20)))
    assert gridded.size == (1000, 500)


def test_grounding_tools_registered_side_effect_norm1000_default_and_prompt() -> None:
    reg = build_default_registry()
    assert "click_screen_text" in reg
    assert "click_ui_element" in reg
    assert "click_screen_text" in _SIDE_EFFECT_TOOLS
    assert "click_ui_element" in _SIDE_EFFECT_TOOLS

    mouse_spec = reg.get_spec("mouse_action")
    assert mouse_spec is not None
    assert "coord_space" in mouse_spec.parameters["properties"]

    prompt = build_system_prompt()
    assert "click_screen_text" in prompt
    assert "click_ui_element" in prompt
    assert "norm1000" in prompt
