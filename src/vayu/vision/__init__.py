"""Multimodal vision capture and intent routing package (Eyes of Vayu)."""

from vayu.vision.capture import (
    CapturedImage,
    VisionSource,
    capture_active_window,
    capture_by_mode,
    capture_screen,
    capture_webcam,
    save_screenshot,
)
from vayu.vision.router import VisionRouter

__all__ = [
    "CapturedImage",
    "VisionRouter",
    "VisionSource",
    "capture_active_window",
    "capture_by_mode",
    "capture_screen",
    "capture_webcam",
    "save_screenshot",
]
