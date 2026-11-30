"""CPU-only wake word detectors: native VAD+Keyword ('Vayu') and ONNX openWakeWord."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

from vayu.voice.audio import FRAME_SAMPLES, SAMPLE_RATE, _iter_mic_frames, record_utterance
from vayu.voice.stt import FasterWhisperSTT

_LOGGER = logging.getLogger(__name__)

_VAYU_PHONETIC_VARIANTS = frozenset(
    {
        "vayu",
        "vaayu",
        "wayu",
        "bayu",
        "value",
        "vayo",
        "vaio",
        "vau",
        "vaiyu",
        "bio",
    }
)
DEFAULT_WAKE_PHRASES: tuple[str, ...] = (
    "vayu",
    "hey vayu",
    "ok vayu",
    "hi vayu",
    "hello vayu",
    "wake up vayu",
    "wake up bro",
    "wake up",
    "hi",
    "hello",
    "hey",
    "uth ja",
    "sun vayu",
)
_LEADING_PUNCT_RE = re.compile(r"^[\W_]+")


def parse_wake_phrases(
    raw: str | list[str] | tuple[str, ...] | None,
) -> tuple[str, ...]:
    """Parse comma-separated or sequence wake phrases into a normalized deduplicated tuple."""
    if raw is None:
        return DEFAULT_WAKE_PHRASES
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    seen: list[str] = []
    for item in items:
        norm = " ".join(item.strip().lower().split())
        if norm and norm not in seen:
            seen.append(norm)
    return tuple(seen) if seen else DEFAULT_WAKE_PHRASES


def _expand_wake_variants(
    wake_phrases: tuple[str, ...],
    wake_word: str = "vayu",
) -> list[tuple[re.Pattern[str], str]]:
    """Build start-of-utterance whole-word regexes ordered longest-phrase-first."""
    base_word = wake_word.strip().lower() or "vayu"
    variants: list[tuple[int, int, str, str]] = []

    def _add_variant(surface: str, canonical: str) -> None:
        tokens = surface.split()
        if not tokens:
            return
        variants.append((len(tokens), len(surface), surface, canonical))

    seen_surfaces: set[str] = set()
    for phrase in wake_phrases:
        tokens = phrase.split()
        if not tokens:
            continue
        if phrase not in seen_surfaces:
            seen_surfaces.add(phrase)
            _add_variant(phrase, phrase)

        # Retain phonetic Whisper substitutions only for the 'vayu' wake word token
        if base_word == "vayu" and "vayu" in tokens:
            for alt in sorted(_VAYU_PHONETIC_VARIANTS):
                alt_tokens = [alt if t == "vayu" else t for t in tokens]
                alt_surface = " ".join(alt_tokens)
                if alt_surface not in seen_surfaces:
                    seen_surfaces.add(alt_surface)
                    _add_variant(alt_surface, phrase)

    # Longest phrase first (more words, then more characters)
    variants.sort(key=lambda item: (item[0], item[1]), reverse=True)
    compiled: list[tuple[re.Pattern[str], str]] = []
    for _tok_cnt, _char_len, surface, canonical in variants:
        parts = [re.escape(tok) for tok in surface.split()]
        joined = r"(?:,\s*|\s+)".join(parts)
        pattern = re.compile(rf"^(?:{joined})(?=$|[\W_])", re.IGNORECASE)
        compiled.append((pattern, canonical))
    return compiled


def extract_wake_command(
    text: str,
    wake_phrases: list[str] | tuple[str, ...] | None = None,
    *,
    wake_word: str = "vayu",
) -> tuple[str | None, str]:
    """Detect start-of-utterance wake phrase (longest first) and split any inline command.

    Returns `(matched_phrase, remaining_command)`, or `(None, "")` when not matched.
    Examples:
    - `"Hi"` -> `("hi", "")`
    - `"Hi Vayu, open YouTube"` -> `("hi vayu", "open YouTube")`
    - `"this is high quality"` -> `(None, "")`
    """
    raw = " ".join(text.strip().split())
    cleaned = _LEADING_PUNCT_RE.sub("", raw).strip()
    if not cleaned:
        return None, ""

    phrases = parse_wake_phrases(wake_phrases) if wake_phrases is not None else DEFAULT_WAKE_PHRASES
    for pattern, canonical in _expand_wake_variants(phrases, wake_word=wake_word):
        m = pattern.match(cleaned)
        if m:
            remainder = cleaned[m.end() :].lstrip(" ,:;-.!?").strip()
            return canonical, remainder

    return None, ""


class VayuKeywordWakeDetector:
    """Native multi-phrase wake detector using lightweight CPU VAD + FasterWhisperSTT.

    Supports both bare wake calls (`"Hey Vayu"`, `"Hi"`, `"Wake up bro"`) and one-breath
    commands (`"Hi Vayu, open YouTube"` -> returns `("hi vayu", "open YouTube")`).
    """

    def __init__(
        self,
        stt: FasterWhisperSTT,
        *,
        wake_word_name: str = "vayu",
        wake_phrases: str | list[str] | tuple[str, ...] | None = None,
        vad_threshold: float = 0.5,
        energy_threshold: float = 450.0,
        silence_duration_sec: float = 0.55,
        min_speech_sec: float = 0.25,
        cooldown_sec: float = 1.2,
        record_fn: Callable[..., np.ndarray] | None = None,
    ) -> None:
        self.stt = stt
        self.wake_word_name = wake_word_name.strip().lower() or "vayu"
        self.wake_phrases = parse_wake_phrases(wake_phrases)
        self.vad_threshold = float(vad_threshold)
        self.energy_threshold = float(energy_threshold)
        self.silence_duration_sec = float(silence_duration_sec)
        self.min_speech_sec = float(min_speech_sec)
        self.cooldown_sec = float(cooldown_sec)
        self.record_fn = record_fn or record_utterance

        self.active_model_name: str = self.wake_word_name
        self.degraded: bool = False
        self.status_message: str = ""
        self._vad: Any | None = None
        self._last_trigger_at: float = 0.0

    def load(self) -> bool:
        """Prepare optional Silero VAD (from openwakeword if cached) and STT."""
        self.stt.preload()
        vad_label = "adaptive RMS VAD"
        try:
            import openwakeword
            from openwakeword.vad import VAD

            silero_path = (
                Path(openwakeword.__file__).resolve().parent
                / "resources"
                / "models"
                / "silero_vad.onnx"
            )
            if silero_path.is_file():
                self._vad = VAD(model_path=str(silero_path))
                vad_label = "Silero ONNX VAD"
        except Exception:
            self._vad = None

        self.degraded = False
        sample_phrases = ", ".join(f"'{p}'" for p in self.wake_phrases[:5])
        self.status_message = (
            f"Wake phrases active ({len(self.wake_phrases)}: {sample_phrases}, ...; "
            f"native {vad_label} + STT, supports one-breath commands)."
        )
        return True

    def process_utterance_audio(self, audio_int16: np.ndarray) -> tuple[str, str] | None:
        """Transcribe a short captured speech burst and return `(matched_phrase, inline_cmd)` if matched."""
        if audio_int16.size < 1600:
            return None

        now = time.monotonic()
        if (now - self._last_trigger_at) < self.cooldown_sec:
            return None

        res = self.stt.transcribe(audio_int16)
        matched_phrase, inline_cmd = extract_wake_command(
            res.text,
            wake_phrases=self.wake_phrases,
            wake_word=self.wake_word_name,
        )
        if matched_phrase is not None:
            self._last_trigger_at = now
            return (matched_phrase, inline_cmd)
        return None

    def wait_for_wake_word(
        self,
        *,
        stop_event: threading.Event | None = None,
        frame_source: Iterable[np.ndarray] | None = None,
    ) -> tuple[str, str] | None:
        """Listen at low CPU until any configured wake phrase (with optional command) is spoken."""
        if not self.stt.is_loaded:
            self.load()

        vad_fn: Callable[[np.ndarray], bool] | None = None
        if self._vad is not None:
            vad_obj = self._vad
            thresh = self.vad_threshold

            def _silero_gate(frame: np.ndarray) -> bool:
                try:
                    return float(vad_obj.predict(frame)) >= thresh
                except Exception:
                    return False

            vad_fn = _silero_gate

        while stop_event is None or not stop_event.is_set():
            audio = self.record_fn(
                silence_duration_sec=self.silence_duration_sec,
                max_record_sec=4.0,
                pre_speech_ms=240,
                energy_threshold=self.energy_threshold,
                min_speech_sec=self.min_speech_sec,
                trim_silence=True,
                vad_fn=vad_fn,
                stop_event=stop_event,
                wait_for_speech_timeout_sec=1.5 if frame_source is None else None,
                frame_source=frame_source,
            )
            if stop_event is not None and stop_event.is_set():
                return None

            if audio.size > 0:
                detected = self.process_utterance_audio(audio)
                if detected is not None:
                    return detected

            if frame_source is not None:
                return None

        return None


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
