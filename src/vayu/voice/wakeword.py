"""CPU-only ONNX wake word detector powered by `openWakeWord`."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np

from vayu.voice.audio import FRAME_SAMPLES, SAMPLE_RATE, _iter_mic_frames

_LOGGER = logging.getLogger(__name__)


class WakeWordDetector:
    """Windows-safe CPU ONNX wake word detector with custom `vayu.onnx` auto-detection."""

    def __init__(
        self,
        custom_model_path: str | Path = "models/wakeword/vayu.onnx",
        *,
        threshold: float = 0.5,
        cooldown_sec: float = 1.5,
        vad_threshold: float = 0.5,
        model: Any | None = None,
    ) -> None:
        self.custom_model_path = Path(custom_model_path)
        self.threshold = float(threshold)
        self.cooldown_sec = float(cooldown_sec)
        self.vad_threshold = float(vad_threshold)
        self._model = model

        self.active_model_name: str = "hey_jarvis"
        self.using_custom_model: bool = False
        self.degraded: bool = False
        self.status_message: str = ""
        self._last_trigger_at: float = 0.0

    def load(self) -> bool:
        """Load custom `vayu.onnx` if present, otherwise built-in ONNX `hey_jarvis`."""
        if self._model is not None:
            self.degraded = False
            if not self.status_message:
                self.status_message = f"Wake word active: '{self.active_model_name}'"
            return True

        try:
            import openwakeword
            from openwakeword.model import Model
            from openwakeword.utils import download_models

            resources_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
            required_base = (
                resources_dir / "melspectrogram.onnx",
                resources_dir / "embedding_model.onnx",
                resources_dir / "silero_vad.onnx",
            )

            use_custom = self.custom_model_path.is_file()
            if use_custom:
                missing_base = not all(p.exists() for p in required_base)
                if missing_base:
                    download_models(model_names=["hey_jarvis"])
                self._model = Model(
                    wakeword_models=[str(self.custom_model_path)],
                    inference_framework="onnx",
                    vad_threshold=self.vad_threshold,
                )
                self.using_custom_model = True
                self.active_model_name = self.custom_model_path.stem
                self.status_message = f"Wake word active: custom '{self.active_model_name}' ({self.custom_model_path})"
            else:
                builtin_onnx = resources_dir / "hey_jarvis_v0.1.onnx"
                if not all(p.exists() for p in (*required_base, builtin_onnx)):
                    download_models(model_names=["hey_jarvis"])

                self._model = Model(
                    wakeword_models=["hey_jarvis"],
                    inference_framework="onnx",
                    vad_threshold=self.vad_threshold,
                )
                self.using_custom_model = False
                self.active_model_name = "hey_jarvis"
                self.status_message = (
                    "Wake word active: 'Hey Jarvis' "
                    f"(drop custom `vayu.onnx` into `{self.custom_model_path.parent}` anytime to switch to 'Vayu')."
                )

            self.degraded = False
            return True
        except Exception as exc:
            self.degraded = True
            self.status_message = (
                f"Wake word unavailable ({exc}); Push-to-Talk voice mode remains active."
            )
            _LOGGER.warning(self.status_message)
            return False

    def process_frame(self, frame_int16: np.ndarray) -> str | None:
        """Evaluate one 1280-sample int16 audio frame and return label on wake detection."""
        if self._model is None and not self.load():
            return None

        now = time.monotonic()
        if (now - self._last_trigger_at) < self.cooldown_sec:
            return None

        scores: dict[str, float] = self._model.predict(np.asarray(frame_int16, dtype=np.int16))
        for label, score in scores.items():
            if float(score) >= self.threshold:
                self._last_trigger_at = now
                if hasattr(self._model, "reset"):
                    self._model.reset()
                return str(label)
        return None

    def wait_for_wake_word(
        self,
        *,
        stop_event: threading.Event | None = None,
        frame_source: Iterable[np.ndarray] | None = None,
    ) -> str | None:
        """Listen continuously for the wake word; returns detected label or None if stopped."""
        if self._model is None and not self.load():
            return None

        frames = frame_source if frame_source is not None else _iter_mic_frames(
            SAMPLE_RATE, FRAME_SAMPLES, stop_event
        )
        for frame in frames:
            if stop_event is not None and stop_event.is_set():
                return None
            matched = self.process_frame(frame)
            if matched is not None:
                return matched
        return None
