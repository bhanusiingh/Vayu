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
        if "AvailableRecognizerLanguages" in call["cmd"][-1]:
            assert "TryCreateFromLanguage" in call["cmd"][-1]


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
    assert "read_selected_text" in prompt

    read_sel_spec = reg.get_spec("read_selected_text")
    assert read_sel_spec is not None
    assert "select the correct answer" in read_sel_spec.description


def test_dark_mode_upscale_rescale_wrapped_multiline_hud_exclusion_and_fallbacks(tmp_path: Path) -> None:
    # 1. Dark PNG (mean_luma < 135) must trigger inverted + 2x upscaled PNG and divide OCR coords by scale
    dark_png = tmp_path / "dark_quiz.png"
    Image.new("RGB", (640, 260), (0x30, 0x31, 0x34)).save(dark_png)

    observed_inputs: list[tuple[tuple[int, int], float]] = []

    def fake_dark_ocr(path: Path) -> list[dict[str, Any]]:
        from PIL import ImageStat

        with Image.open(path) as im:
            mean_l = float(ImageStat.Stat(im.convert("L")).mean[0])
            observed_inputs.append((im.size, mean_l))
        # Return coords in 2x upscaled space (1280x520) -> must divide by 2.0 back to physical pixels
        return [
            # Inside HUD box (top 200..440, 10..60 in 1x -> 400..880, 20..120 in 2x) -> excluded!
            {
                "text": "Just-in-Time (JIT) compiler",
                "words": [
                    {"text": "Just-in-Time", "x": 420, "y": 30, "w": 160, "h": 28},
                    {"text": "(JIT)", "x": 590, "y": 30, "w": 60, "h": 28},
                    {"text": "compiler", "x": 660, "y": 30, "w": 110, "h": 28},
                ],
            },
            # Real dark-mode Brave MCQ 1-line hyphenated option (at 1x y=80, x=24..274)
            {
                "text": "B. Just-in-Time (JIT) compiler",
                "words": [
                    {"text": "B.", "x": 48, "y": 160, "w": 28, "h": 30},
                    {"text": "Just-in-Time", "x": 86, "y": 160, "w": 180, "h": 30},
                    {"text": "(JIT)", "x": 278, "y": 160, "w": 64, "h": 30},
                    {"text": "compiler", "x": 354, "y": 160, "w": 140, "h": 30},
                ],
            },
            # Wrapped 2-line MCQ option (line A at 1x y=130, line B at 1x y=156)
            {
                "text": "B. Value types are typically allocated on the stack",
                "words": [
                    {"text": "B.", "x": 48, "y": 260, "w": 28, "h": 28},
                    {"text": "Value", "x": 86, "y": 260, "w": 76, "h": 28},
                    {"text": "types", "x": 170, "y": 260, "w": 74, "h": 28},
                    {"text": "are", "x": 252, "y": 260, "w": 46, "h": 28},
                    {"text": "typically", "x": 306, "y": 260, "w": 110, "h": 28},
                    {"text": "allocated", "x": 424, "y": 260, "w": 120, "h": 28},
                    {"text": "on", "x": 552, "y": 260, "w": 36, "h": 28},
                    {"text": "the", "x": 596, "y": 260, "w": 46, "h": 28},
                    {"text": "stack", "x": 650, "y": 260, "w": 74, "h": 28},
                ],
            },
            {
                "text": "unless boxed or captured by a closure.",
                "words": [
                    {"text": "unless", "x": 96, "y": 312, "w": 84, "h": 28},
                    {"text": "boxed", "x": 188, "y": 312, "w": 80, "h": 28},
                    {"text": "or", "x": 276, "y": 312, "w": 30, "h": 28},
                    {"text": "captured", "x": 314, "y": 312, "w": 114, "h": 28},
                    {"text": "by", "x": 436, "y": 312, "w": 34, "h": 28},
                    {"text": "a", "x": 478, "y": 312, "w": 20, "h": 28},
                    {"text": "closure.", "x": 506, "y": 312, "w": 100, "h": 28},
                ],
            },
        ]

    # Verify dark invert + 2x upscale triggered, HUD hit excluded, hyphenated tokens match, and coords scaled by 1/2
    jit_hits = find_text_on_screen(
        "just in time jit compiler",
        capture_png_fn=lambda _m: (dark_png, (0, 0, 640, 260)),
        ocr_runner_fn=fake_dark_ocr,
        own_rects_fn=lambda: [(200, 10, 440, 60)],
    )
    assert observed_inputs and observed_inputs[0][0] == (1280, 520)
    assert observed_inputs[0][1] > 180.0  # inverted from dark background!
    assert len(jit_hits) == 1
    assert jit_hits[0]["cy"] == 87 or 85 <= jit_hits[0]["cy"] <= 90  # 1x y=[80..95] -> ~87, NOT HUD y=15..30!
    assert 140 <= jit_hits[0]["cx"] <= 150  # 1x x=[43..247] -> 145

    # Verify cross-line wrapped MCQ match clicks the center of the FIRST matched line!
    wrapped_hits = find_text_on_screen(
        "allocated on the stack unless boxed",
        capture_png_fn=lambda _m: (dark_png, (0, 0, 640, 260)),
        ocr_runner_fn=fake_dark_ocr,
        own_rects_fn=lambda: [(200, 10, 440, 60)],
    )
    assert len(wrapped_hits) >= 1
    w_hit = wrapped_hits[0]
    assert 135 <= w_hit["cy"] <= 140  # strictly first matched line y=130..144, NOT spanning down into line 2!
    assert 280 <= w_hit["cx"] <= 295  # first-line words "allocated on the stack" x=212..362 -> ~287

    # Anchor prefix / long paragraph query fallback (>6 words with trailing variation)
    long_hits = find_text_on_screen(
        "Value types are typically allocated on the stack completely outside",
        capture_png_fn=lambda _m: (dark_png, (0, 0, 640, 260)),
        ocr_runner_fn=fake_dark_ocr,
        own_rects_fn=lambda: [(200, 10, 440, 60)],
    )
    assert len(long_hits) >= 1
    assert 135 <= long_hits[0]["cy"] <= 140

    # UIA automatic fallback when OCR misses, and 10-line diagnostic fallback when both miss
    uia_clicked: list[dict[str, Any]] = []
    uia_msg = click_screen_text(
        "Submit Quiz",
        find_text_fn=lambda _q: [],
        find_ui_fn=lambda name, _w: [{"name": name, "control_type": "Button", "window_title": "Brave", "cx": 420, "cy": 220}],
        click_fn=lambda **kw: uia_clicked.append(kw) or "Clicked left at pixel (420, 220).",
    )
    assert "Matched UI fallback control" in uia_msg
    assert uia_clicked == [{"action": "click", "x": 420, "y": 220, "button": "left", "coord_space": "pixel"}]

    sample_lines = [{"text": f"Option {i}", "cx": 100 + i, "cy": 50 + i * 20} for i in range(12)]
    miss_msg = click_screen_text(
        "Completely Missing Answer",
        find_text_fn=lambda q: [] if q else sample_lines,
        find_ui_fn=lambda *_a: [],
    )
    assert miss_msg.startswith("Error:")
    assert "@ (" in miss_msg
    assert miss_msg.count("Option ") == 10  # top 10 distinct non-Vayu OCR lines!


def test_phase94_scan_screen_targets_click_target_id_scoping_and_xml_500_fallback() -> None:
    from unittest.mock import MagicMock

    import ollama

    from vayu.config import Settings
    from vayu.core.agent import _SCOPED_SCREEN_ACTION_TOOL_NAMES, VayuAgent
    from vayu.core.brain import VayuBrain
    from vayu.tools.desktop_control import VK_CONTROL, VK_RETURN, VK_V
    from vayu.tools.screen_grounding import (
        click_target_id,
        format_screen_targets_note,
        scan_screen_targets,
    )
    from vayu.vision.capture import CapturedImage
    from vayu.vision.router import VisionRouter

    # 1. scan_screen_targets combines OCR + UIA, deduplicates within 28px, excludes HUD, numbers 1..N
    ocr_lines = [
        {"text": "VayuHUD Header", "x": 650, "y": 20, "w": 120, "h": 18, "cx": 710, "cy": 29},
        {"text": "Search for products", "x": 400, "y": 110, "w": 180, "h": 24, "cx": 490, "cy": 122},
        {"text": "B. Stack allocation", "x": 200, "y": 420, "w": 220, "h": 24, "cx": 310, "cy": 432},
    ]
    uia_items = [
        # Duplicate within 28px of OCR "Search for products" (490, 122) vs (495, 125) -> deduped cleanly
        {"name": "Search Box", "control_type": "Edit", "x": 380, "y": 105, "w": 220, "h": 34, "cx": 495, "cy": 125},
        {"name": "Submit", "control_type": "Button", "x": 200, "y": 500, "w": 90, "h": 32, "cx": 245, "cy": 516},
        {"name": "OuterPanel", "control_type": "Pane", "x": 0, "y": 0, "w": 1920, "h": 1080, "cx": 960, "cy": 540},
    ]
    targets = scan_screen_targets(
        max_targets=40,
        include_chrome=True,
        ocr_list_fn=lambda: ocr_lines,
        uia_list_fn=lambda: uia_items,
        own_rects_fn=lambda: [(620, 10, 1300, 88)],
    )
    assert [t["id"] for t in targets] == [1, 2, 3]
    assert targets[0]["label"] == "Search Box" and targets[0]["kind"] == "input"
    assert targets[1]["label"] == "B. Stack allocation"
    assert targets[2]["label"] == "Submit"
    assert "VayuHUD" not in format_screen_targets_note(targets)

    # 2. click_target_id clicks + 100ms settle + pastes text preserving clipboard + Enter
    clip = {"val": "keep me"}
    combos: list[tuple[int, ...]] = []
    sleeps: list[float] = []
    clicks: list[dict[str, Any]] = []
    res = click_target_id(
        1,
        text_to_type="headphones",
        press_enter=True,
        targets=targets,
        click_fn=lambda **kw: clicks.append(kw) or "Clicked left at pixel (495, 125).",
        clipboard_get_fn=lambda: clip["val"],
        clipboard_set_fn=lambda s: clip.__setitem__("val", s) or True,
        send_keys_fn=lambda *vks: combos.append(vks),
        sleep_fn=sleeps.append,
    )
    assert "Clicked target [1]" in res and "Typed 'headphones'" in res and "Pressed Enter" in res
    assert clicks == [{"action": "click", "x": 495, "y": 125, "button": "left", "coord_space": "pixel"}]
    assert any(s >= 0.100 for s in sleeps)
    assert (VK_CONTROL, VK_V) in combos and (VK_RETURN,) in combos
    assert clip["val"] == "keep me"

    # 3. Vision Scoping: readonly prompt passes ZERO tools; screen_action passes ONLY 5 scoped tools + target list
    router = VisionRouter()
    assert router.detect("see my screen and tell me correct answer") == "screen"
    assert router.needs_click_grid("see my screen and tell me correct answer") is False

    fake_img = CapturedImage(
        base64_jpeg="ZmFrZV9zY3JlZW4=",
        width=1280,
        height=720,
        source="screen",
        label="Monitor 1",
        capture_ms=10.0,
        size_kb=25.0,
    )
    reg = build_default_registry()
    assert "click_target_id" in reg
    assert "click_target_id" in _SIDE_EFFECT_TOOLS

    ro_client = MagicMock()
    ro_client.chat.return_value = iter([
        {"message": {"role": "assistant", "content": "Answer is B."}, "done": False},
        {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
    ])
    ro_agent = VayuAgent(
        brain=VayuBrain(settings=Settings(_env_file=None), client=ro_client),
        registry=reg,
        capture_fn=lambda _m: fake_img,
        scan_targets_fn=lambda _n=40: targets,
    )
    list(ro_agent.run_turn("see my screen and tell me correct answer"))
    assert "tools" not in ro_client.chat.call_args.kwargs

    # Screen action: "search headphones on flipkart" during vision turn -> ONLY 5 scoped tools + numbered targets
    act_client = MagicMock()
    act_client.chat.side_effect = [
        # Attempt 0: XML 500 error
        ollama.ResponseError("XML syntax error </parameter>", status_code=500),
        # Attempt 1 (XML retry): ALSO fails XML 500 -> triggers tool-free vision fallback cleanly!
        ollama.ResponseError("XML syntax error </parameter>", status_code=500),
        # Attempt 2 (Tool-free fallback vision answer)
        iter([
            {"message": {"role": "assistant", "content": "Visual fallback: Option B looks correct."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 6, "eval_duration": 60_000_000},
        ]),
    ]
    act_agent = VayuAgent(
        brain=VayuBrain(settings=Settings(_env_file=None), client=act_client),
        registry=reg,
        capture_fn=lambda _m: fake_img,
        scan_targets_fn=lambda _n=40: targets,
    )
    ev = list(act_agent.run_turn("search headphones on flipkart", vision_mode="screen"))
    assert act_client.chat.call_count == 3
    first_tools = [t["function"]["name"] for t in act_client.chat.call_args_list[0].kwargs["tools"]]
    assert set(first_tools) == set(_SCOPED_SCREEN_ACTION_TOOL_NAMES)
    assert len(first_tools) == 5
    sys_msg = act_client.chat.call_args_list[0].kwargs["messages"][0]["content"]
    assert '[1] "Search Box"' in sys_msg
    assert "tools" not in act_client.chat.call_args_list[2].kwargs
    assert any(e.type == "content" and "Visual fallback" in e.text for e in ev)
