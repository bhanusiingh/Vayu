"""CPU-only local Speech-to-Text powered by `faster-whisper` (`int8`)."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

DEFAULT_INITIAL_PROMPT = (
    "Vayu, Hey Vayu, Hi Vayu, Hello Vayu, Wake up bro, Brave, Chrome, Edge, "
    "WhatsApp, YouTube, Guest profile, Downloads, Desktop, VS Code, Ashwani, Bhanu, "
    "shut up, stop, mute, chup, Hinglish, C++, binary search."
)

_BRAILLE_IN_BROWSER_RE = re.compile(
    r"\b((?:in|on|open|close|from|via|launch|switch\s+to)\s+)braille\b",
    re.IGNORECASE,
)
_BRAILLE_BROWSER_RE = re.compile(r"\bbraille(\s+(?:browser|tab|profile|window))\b", re.IGNORECASE)
_WHATSAPP_SPLIT_RE = re.compile(
    r"\b((?:open|close|on|in|to|via|check|message)\s+)what(?:'s|\s+is|\s*)?\s+app\b",
    re.IGNORECASE,
)


def normalize_transcript(text: str) -> str:
    """Clean obvious Whisper homophone mishearings in browser/app commands."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return ""

    cleaned = _BRAILLE_IN_BROWSER_RE.sub(r"\1brave", cleaned)
    cleaned = _BRAILLE_BROWSER_RE.sub(r"brave\1", cleaned)
    cleaned = _WHATSAPP_SPLIT_RE.sub(r"\1WhatsApp", cleaned)
    return cleaned


class TranscriptionResult(BaseModel):
    """Structured output returned by `FasterWhisperSTT.transcribe`."""

    text: str
    language: str = "en"
    latency_ms: float
    duration_sec: float


class FasterWhisperSTT:
    """CPU-pinned faster-whisper int8 STT wrapper."""

    def __init__(
        self,
        model_size: str = "tiny",
        *,
        cpu_threads: int = 6,
        download_root: str | Path | None = None,
        initial_prompt: str = DEFAULT_INITIAL_PROMPT,
        model: Any | None = None,
    ) -> None:
        self.model_size = model_size
        self.cpu_threads = max(1, int(cpu_threads))
        self.download_root = str(download_root) if download_root is not None else None
        self.initial_prompt = initial_prompt
        self._model = model

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def preload(self) -> None:
        """Load the int8 CPU Whisper model once into memory."""
        if self._model is not None:
            return
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=self.cpu_threads,
            download_root=self.download_root,
        )

    def transcribe(
        self,
        audio_int16_16k: np.ndarray,
        *,
        language: str | None = None,
        vad_filter: bool | None = None,
        fast_interrupt: bool = False,
    ) -> TranscriptionResult:
        """Transcribe a 16 kHz mono int16 (or float32) waveform strictly on CPU."""
        if self._model is None:
            self.preload()

        arr = np.asarray(audio_int16_16k).reshape(-1)
        duration_sec = round(arr.size / 16000.0, 3)
        if arr.size < 160:
            return TranscriptionResult(
                text="",
                language=language or "en",
                latency_ms=0.0,
                duration_sec=duration_sec,
            )

        if np.issubdtype(arr.dtype, np.floating):
            audio_f32 = np.clip(arr.astype(np.float32, copy=False), -1.0, 1.0)
        else:
            audio_f32 = np.clip(arr.astype(np.float32) / 32768.0, -1.0, 1.0)

        # Skip Whisper's internal Silero VAD on pre-trimmed short clips (<= 6.0s) and fast interrupt checks.
        use_vad = False if fast_interrupt else ((duration_sec > 6.0) if vad_filter is None else bool(vad_filter))
        effective_language = (language or "en") if fast_interrupt else language
        transcribe_kwargs: dict[str, Any] = {
            "language": effective_language,
            "vad_filter": use_vad,
            "beam_size": 1,
            "best_of": 1,
            "condition_on_previous_text": False,
            "without_timestamps": True,
            "temperature": 0.0,
            "initial_prompt": None if fast_interrupt else self.initial_prompt,
        }
        if fast_interrupt:
            transcribe_kwargs["max_new_tokens"] = 16

        t0 = time.perf_counter()
        try:
            try:
                segments, info = self._model.transcribe(audio_f32, **transcribe_kwargs)
            except TypeError:
                # Backward-compatible fallback for minimal test doubles
                segments, info = self._model.transcribe(
                    audio_f32,
                    language=effective_language,
                    vad_filter=use_vad,
                    beam_size=1,
                    initial_prompt=None if fast_interrupt else self.initial_prompt,
                )
            parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
            raw_text = " ".join(parts).strip()
            text = normalize_transcript(raw_text)
            detected_lang = getattr(info, "language", None) or language or "en"
        except ValueError:
            # faster-whisper can raise ValueError if VAD strips 100% of a silent buffer
            text = ""
            detected_lang = language or "en"

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return TranscriptionResult(
            text=text,
            language=str(detected_lang),
            latency_ms=latency_ms,
            duration_sec=duration_sec,
        )
