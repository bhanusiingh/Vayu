"""Fast, low-RAM screen, active-window, and lazy webcam capture for Eyes of Vayu."""

from __future__ import annotations

import base64
import ctypes
import io
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import mss
from PIL import Image, ImageGrab

from vayu.tools.filesystem import resolve_user_path
from vayu.tools.safety import is_protected_write_path

VisionSource = Literal["screen", "window", "webcam"]


@dataclass(frozen=True)
class CapturedImage:
    """Encoded JPEG capture ready for Ollama's multimodal `images` contract."""

    base64_jpeg: str
    width: int
    height: int
    source: str
    label: str
    capture_ms: float
    size_kb: float


def _encode_pil_image(
    img: Image.Image,
    *,
    max_width: int = 960,
    quality: int = 82,
    source: str = "screen",
    label: str = "",
    capture_ms: float = 0.0,
) -> CapturedImage:
    """Resize preserving aspect ratio, convert to RGB JPEG, and base64-encode."""
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    if max_width > 0 and rgb.width > max_width:
        new_height = max(1, int(round(rgb.height * (max_width / float(rgb.width)))))
        rgb = rgb.resize((max_width, new_height), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=max(30, min(int(quality), 100)), optimize=True)
    raw_bytes = buf.getvalue()
    encoded = base64.b64encode(raw_bytes).decode("ascii")

    return CapturedImage(
        base64_jpeg=encoded,
        width=rgb.width,
        height=rgb.height,
        source=source,
        label=label,
        capture_ms=round(capture_ms, 2),
        size_kb=round(len(raw_bytes) / 1024.0, 1),
    )


def _create_mss():
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def _grab_region(sct: object, region: dict[str, int]) -> Image.Image:
    try:
        shot = sct.grab(region)  # type: ignore[attr-defined]
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    except Exception as mss_exc:
        bbox = (
            int(region["left"]),
            int(region["top"]),
            int(region["left"] + region["width"]),
            int(region["top"] + region["height"]),
        )
        try:
            return ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
        except Exception as grab_exc:
            raise RuntimeError(
                "Screen capture unavailable (Windows display may be locked, asleep, or non-interactive): "
                f"{mss_exc}; fallback: {grab_exc}"
            ) from mss_exc


def capture_screen(
    monitor: int = 1,
    *,
    max_width: int = 960,
    quality: int = 82,
) -> CapturedImage:
    """Capture a full display monitor quickly via `mss`."""
    t0 = time.perf_counter()
    with _create_mss() as sct:
        monitors = sct.monitors
        if not monitors:
            raise RuntimeError("No display monitors detected.")
        idx = monitor if 0 <= monitor < len(monitors) else (1 if len(monitors) > 1 else 0)
        region = monitors[idx]
        img = _grab_region(sct, region)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return _encode_pil_image(
        img,
        max_width=max_width,
        quality=quality,
        source="screen",
        label=f"Monitor {idx}",
        capture_ms=elapsed_ms,
    )


def _get_foreground_window_info() -> tuple[str, tuple[int, int, int, int] | None]:
    """Query foreground window title and extended frame rect via Win32 `ctypes`."""
    if sys.platform != "win32":
        return "", None

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd or user32.IsIconic(hwnd):
        return "", None

    length = user32.GetWindowTextLengthW(hwnd)
    title_buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, title_buf, length + 1)
    title = title_buf.value.strip()

    class_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_buf, 256)
    if class_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return title, None

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    rect = _RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS = 9 gives tight bounds without invisible Win11 shadow border
    dwm_ok = False
    try:
        dwmapi = ctypes.windll.dwmapi
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        dwm_ok = hr == 0
    except Exception:
        dwm_ok = False

    if not dwm_ok and not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return title, None

    return title, (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def capture_active_window(
    *,
    max_width: int = 960,
    quality: int = 82,
) -> CapturedImage:
    """Capture the focused Windows 11 foreground window, falling back cleanly to primary screen."""
    t0 = time.perf_counter()
    with _create_mss() as sct:
        monitors = sct.monitors
        if not monitors:
            raise RuntimeError("No display monitors detected.")

        title, bounds = _get_foreground_window_info()
        virtual = monitors[0]
        primary = monitors[1] if len(monitors) > 1 else monitors[0]

        region = primary
        label = title or "Primary Screen"
        if bounds is not None:
            left, top, right, bottom = bounds
            v_left = virtual["left"]
            v_top = virtual["top"]
            v_right = v_left + virtual["width"]
            v_bottom = v_top + virtual["height"]

            c_left = max(v_left, left)
            c_top = max(v_top, top)
            c_right = min(v_right, right)
            c_bottom = min(v_bottom, bottom)
            if (c_right - c_left) >= 64 and (c_bottom - c_top) >= 64:
                region = {
                    "left": c_left,
                    "top": c_top,
                    "width": c_right - c_left,
                    "height": c_bottom - c_top,
                }

        img = _grab_region(sct, region)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return _encode_pil_image(
        img,
        max_width=max_width,
        quality=quality,
        source="window",
        label=label,
        capture_ms=elapsed_ms,
    )


def capture_webcam(
    camera_index: int = 0,
    *,
    max_width: int = 640,
    quality: int = 82,
) -> CapturedImage:
    """Lazy-import OpenCV, grab a single webcam frame, and release camera immediately."""
    import cv2

    t0 = time.perf_counter()
    cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(camera_index)

    try:
        if not cap.isOpened():
            raise RuntimeError(
                f"No webcam detected or camera index {camera_index} is busy."
            )

        # Discard 3 warm-up frames for auto-exposure stabilization
        for _ in range(3):
            cap.read()

        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError("Failed to read a frame from the webcam.")

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(rgb_frame)
    finally:
        cap.release()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return _encode_pil_image(
        img,
        max_width=max_width,
        quality=quality,
        source="webcam",
        label=f"Camera {camera_index}",
        capture_ms=elapsed_ms,
    )


def capture_by_mode(
    mode: VisionSource,
    *,
    max_width: int = 960,
    quality: int = 82,
    camera_index: int = 0,
    webcam_max_width: int = 640,
) -> CapturedImage:
    """Dispatch a vision capture by source mode (`screen`, `window`, or `webcam`)."""
    if mode == "window":
        return capture_active_window(max_width=max_width, quality=quality)
    if mode == "webcam":
        cam_width = min(max_width, webcam_max_width)
        return capture_webcam(camera_index=camera_index, max_width=cam_width, quality=quality)
    return capture_screen(monitor=1, max_width=max_width, quality=quality)


def save_screenshot(
    file_path: str = "",
    mode: str = "screen",
    *,
    max_width: int = 960,
    quality: int = 82,
) -> str:
    """Capture screen or active window and save it cleanly to disk."""
    target_raw = file_path.strip()
    if not target_raw:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_raw = f"desktop/vayu_screenshot_{stamp}.jpg"

    try:
        resolved = resolve_user_path(target_raw)
    except ValueError as exc:
        return f"Error: {exc}"

    blocked, reason = is_protected_write_path(resolved)
    if blocked:
        return f"Blocked: Cannot save screenshot to {reason}"

    mode_norm = mode.strip().lower()
    captured = (
        capture_active_window(max_width=max_width, quality=quality)
        if mode_norm == "window"
        else capture_screen(monitor=1, max_width=max_width, quality=quality)
    )

    resolved.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = base64.b64decode(captured.base64_jpeg)
    if resolved.suffix.lower() == ".png":
        img = Image.open(io.BytesIO(raw_bytes))
        img.save(resolved, format="PNG")
    else:
        resolved.write_bytes(raw_bytes)

    size_kb = resolved.stat().st_size / 1024.0
    return (
        f"Saved {captured.source} screenshot ({captured.width}x{captured.height}, "
        f"{size_kb:.1f} KB) to '{resolved}'."
    )
