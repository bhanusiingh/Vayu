"""Unit tests for `vayu.vision.capture`, `VayuBrain` image hygiene, and `VayuAgent` vision turns."""

from __future__ import annotations

import base64
import io
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
from PIL import Image

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.tools import build_default_registry
from vayu.vision import capture


def test_encode_pil_image_downscales_and_encodes_jpeg() -> None:
    img = Image.new("RGBA", (2560, 1440), color=(20, 120, 220, 255))
    encoded = capture._encode_pil_image(
        img, max_width=1280, quality=85, source="screen", label="Monitor 1", capture_ms=18.5
    )

    assert encoded.width == 1280
    assert encoded.height == 720
    assert encoded.source == "screen"
    assert encoded.capture_ms == 18.5
    assert encoded.size_kb > 0.0

    raw = base64.b64decode(encoded.base64_jpeg)
    decoded = Image.open(io.BytesIO(raw))
    assert decoded.format == "JPEG"
    assert decoded.size == (1280, 720)


def test_capture_screen_and_active_window_with_mock_mss(monkeypatch) -> None:
    width, height = 1920, 1080
    bgra = bytes([10, 20, 30, 255]) * (width * height)
    fake_shot = SimpleNamespace(size=(width, height), bgra=bgra)

    class _FakeMSS:
        monitors = [
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def grab(self, region):
            w = region["width"]
            h = region["height"]
            return SimpleNamespace(size=(w, h), bgra=bytes([10, 20, 30, 255]) * (w * h))

    monkeypatch.setattr(capture, "_create_mss", lambda: _FakeMSS())
    screen_cap = capture.capture_screen(monitor=1, max_width=1280)
    assert screen_cap.width == 1280
    assert screen_cap.height == 720
    assert screen_cap.source == "screen"

    monkeypatch.setattr(capture, "_get_foreground_window_info", lambda: ("VS Code", (100, 100, 1100, 700)))
    win_cap = capture.capture_active_window(max_width=1280)
    assert win_cap.source == "window"
    assert win_cap.label == "VS Code"
    assert win_cap.width == 1000
    assert win_cap.height == 600


def test_capture_webcam_releases_camera_on_success_and_error(monkeypatch) -> None:
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    cap_ok = MagicMock()
    cap_ok.isOpened.return_value = True
    cap_ok.read.return_value = (True, frame)

    fake_cv2 = SimpleNamespace(
        CAP_DSHOW=700,
        COLOR_BGR2RGB=4,
        VideoCapture=lambda *a: cap_ok,
        cvtColor=lambda arr, code: arr,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    cam_cap = capture.capture_webcam(camera_index=0, max_width=960)
    assert cam_cap.source == "webcam"
    assert cam_cap.width == 960
    assert cam_cap.height == 540
    assert cap_ok.read.call_count == 4  # 3 warm-up + 1 capture
    cap_ok.release.assert_called_once()

    # Ensure release still runs if frame read fails
    cap_fail = MagicMock()
    cap_fail.isOpened.return_value = True
    cap_fail.read.return_value = (False, None)
    fake_cv2_fail = SimpleNamespace(
        CAP_DSHOW=700,
        COLOR_BGR2RGB=4,
        VideoCapture=lambda *a: cap_fail,
        cvtColor=lambda arr, code: arr,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2_fail)

    try:
        capture.capture_webcam()
        raise AssertionError("Expected RuntimeError when webcam read fails")
    except RuntimeError:
        cap_fail.release.assert_called_once()


def test_brain_strips_images_from_history_after_turn() -> None:
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {"message": {"role": "assistant", "content": "I see VS Code."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "Sure, check line 10."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 5, "eval_duration": 50_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=Settings(_env_file=None, DEFAULT_THINK=False), client=mock_client)
    list(
        brain.chat_stream(
            "What is on my screen?",
            images=["ZmFrZV9qcGVn"],
            visual_note="[Visual context: screen capture (1280x720) of 'Monitor 1']",
        )
    )

    # Turn 1 sent image to Ollama
    turn1_msgs = mock_client.chat.call_args_list[0].kwargs["messages"]
    assert turn1_msgs[1]["images"] == ["ZmFrZV9qcGVn"]

    # Stored history stripped image and kept compact visual note
    assert brain.history[0].images is None
    assert "[Visual context: screen capture (1280x720) of 'Monitor 1']" in brain.history[0].content

    # Turn 2 does NOT re-send heavy base64 image in history
    list(brain.chat_stream("How do I fix it?"))
    turn2_msgs = mock_client.chat.call_args_list[1].kwargs["messages"]
    assert "images" not in turn2_msgs[1]


def test_agent_vision_capture_end_to_end_and_skips_fast_path() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "content": "Looks like a syntax error."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 6, "eval_duration": 60_000_000},
        ]
    )

    fake_captured = capture.CapturedImage(
        base64_jpeg="ZmFrZV9zY3JlZW4=",
        width=1280,
        height=720,
        source="screen",
        label="Monitor 1",
        capture_ms=25.0,
        size_kb=42.5,
    )

    brain = VayuBrain(settings=Settings(_env_file=None, DEFAULT_THINK=False), client=mock_client)
    agent = VayuAgent(
        brain=brain,
        registry=build_default_registry(),
        capture_fn=lambda mode: fake_captured,
    )

    events = list(agent.run_turn("fix the error on my screen"))
    assert [e.type for e in events] == ["vision_capture", "content", "done"]
    assert events[0].vision_source == "screen"
    assert events[1].text == "Looks like a syntax error."
    assert mock_client.chat.call_args.kwargs["messages"][1]["images"] == ["ZmFrZV9zY3JlZW4="]
    # Pure visual Q&A skips tool schemas for minimal prompt_eval / TTFT
    assert "tools" not in mock_client.chat.call_args.kwargs
    assert brain.history[0].images is None


def test_vision_resolution_presets_screen_hd_and_action_tools(monkeypatch) -> None:
    cfg = Settings(_env_file=None)
    assert cfg.VISION_MAX_WIDTH == 1280
    assert cfg.VISION_MAX_HEIGHT == 720
    assert cfg.VISION_HD_MAX_WIDTH == 1280
    assert cfg.VISION_WEBCAM_MAX_WIDTH == 640
    assert cfg.VISION_JPEG_QUALITY == 82

    # Width override via Settings/.env is not capped back down by default 720 height
    wide_cfg = Settings(_env_file=None, VISION_MAX_WIDTH=1600)
    assert wide_cfg.effective_vision_max_height() is None
    custom_box = Settings(_env_file=None, VISION_MAX_WIDTH=1600, VISION_MAX_HEIGHT=900)
    assert custom_box.effective_vision_max_height() == 900

    recorded_widths: list[tuple[str, int, int | None]] = []

    def _fake_capture_by_mode(
        mode,
        *,
        max_width,
        max_height=None,
        quality,
        camera_index,
        webcam_max_width,
    ):
        eff = min(max_width, webcam_max_width) if mode == "webcam" else max_width
        recorded_widths.append((mode, eff, max_height))
        return capture.CapturedImage(
            base64_jpeg="ZmFrZV9zY3JlZW4=",
            width=eff,
            height=int(eff * 9 / 16),
            source=mode,
            label="Monitor 1",
            capture_ms=10.0,
            size_kb=20.0,
        )

    monkeypatch.setattr("vayu.core.agent.capture_by_mode", _fake_capture_by_mode)
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {"message": {"role": "assistant", "content": "HD text looks sharp."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "Writing fix now."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=cfg, client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    # 1. /screen-hd captures at 1280px and omits tool schemas for pure Q&A
    list(agent.run_turn("read tiny text on screen", vision_mode="screen_hd"))
    assert ("screen", 1280, None) in recorded_widths
    assert "tools" not in mock_client.chat.call_args_list[0].kwargs

    # 2. Combined vision + action defaults to 1280x720 and retains full tool schemas
    list(agent.run_turn("look at this error and save the fix to desktop/fix.txt", vision_mode="screen"))
    assert ("screen", 1280, 720) in recorded_widths
    assert mock_client.chat.call_args_list[1].kwargs.get("tools")

    # 3. Webcam uses 640px preset
    agent._capture_for_mode("webcam")
    assert ("webcam", 640, None) in recorded_widths


def test_default_capture_screen_is_1280x720_with_optional_click_grid(monkeypatch) -> None:
    class _FakeMSS:
        monitors = [
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def grab(self, region):
            w, h = region["width"], region["height"]
            return SimpleNamespace(size=(w, h), bgra=bytes([240, 240, 240, 255]) * (w * h))

    monkeypatch.setattr(capture, "_create_mss", lambda: _FakeMSS())
    default_cap = capture.capture_screen(monitor=1)
    assert (default_cap.width, default_cap.height) == (1280, 720)

    grid_cap = capture.capture_by_mode("screen", click_grid=True)
    assert (grid_cap.width, grid_cap.height) == (1280, 720)
    grid_pil = Image.open(io.BytesIO(base64.b64decode(grid_cap.base64_jpeg)))
    assert grid_pil.getpixel((128, 360)) != (240, 240, 240)
