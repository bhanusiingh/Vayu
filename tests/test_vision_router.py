"""Unit tests for `vayu.vision.router` (screen, window, webcam, negative cases)."""

from __future__ import annotations

import pytest

from vayu.vision.router import VisionRouter


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("look at my screen", "screen"),
        ("what is on my screen", "screen"),
        ("What error is visible on my screen?", "screen"),
        ("check my screen", "screen"),
        ("fix the error on my screen", "screen"),
        ("meri screen dekho", "screen"),
        ("screen pe kya hai", "screen"),
        ("read my screen", "screen"),
        ("look at this window", "window"),
        ("check this app", "window"),
        ("read this code", "window"),
        ("fix this error in my editor", "window"),
        ("is window me kya hai", "window"),
        ("look through my camera", "webcam"),
        ("open camera and see", "webcam"),
        ("what am i holding", "webcam"),
        ("who is in front of camera", "webcam"),
        ("camera se dekho", "webcam"),
        ("mujhe dekho", "webcam"),
    ],
)
def test_vision_router_detects_screen_window_webcam(prompt: str, expected: str) -> None:
    router = VisionRouter()
    assert router.detect(prompt) == expected


@pytest.mark.parametrize(
    "prompt",
    [
        "open screen settings",
        "screenshot folder",
        "open screenshots folder",
        "camera app kholo",
        "open camera app",
        "record screen",
        "how does screen resolution work",
        "take a screenshot and save it on desktop",
        "open youtube",
        "what time is it",
        "",
    ],
)
def test_vision_router_ignores_non_vision_commands(prompt: str) -> None:
    router = VisionRouter()
    assert router.detect(prompt) is None
