"""Spoken voice interrupt monitor for mid-sentence barge-in during Piper TTS playback."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

import numpy as np
import sounddevice as sd

from vayu.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    compute_normalized_rms,
    open_resilient_input_stream,
    resample_pcm_to_16k_mono_float32,
)
from vayu.voice.stt import FasterWhisperSTT
from vayu.voice.tts import PiperTTS

_LOGGER = logging.getLogger(__name__)

DEFAULT_INTERRUPT_PHRASES: tuple[str, ...] = (
    "shut up",
    "shutup",
    "stop",
    "mute",
    "chup",
    "chup ho ja",
    "chup kar",
    "quiet",
    "silence",
    "bas",
    "bas kar",
    "ruko",
    "enough",
    "cancel",
    "band karo",
)
_PUNCT_STRIP_RE = re.compile(r"[^\w\s]+")


def parse_interrupt_phrases(
    raw: str | list[str] | tuple[str, ...] | None,
) -> tuple[str, ...]:
    """Normalize comma-separated or sequence interrupt phrases into a deduplicated tuple."""
    if raw is None:
        return DEFAULT_INTERRUPT_PHRASES
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    seen: list[str] = []
    for item in items:
        norm = " ".join(_PUNCT_STRIP_RE.sub(" ", item.lower()).split())
        if norm and norm not in seen:
            seen.append(norm)
    return tuple(seen) if seen else DEFAULT_INTERRUPT_PHRASES


def match_interrupt_phrase(
    text: str,
    phrases: list[str] | tuple[str, ...] | None = None,
) -> str | None:
    """Return the matched interrupt phrase (longest first, whole-word) or `None`."""
    cleaned = " ".join(_PUNCT_STRIP_RE.sub(" ", text.lower()).split())
    if not cleaned:
        return None

    normalized = sorted(parse_interrupt_phrases(phrases), key=len, reverse=True)
    for phrase in normalized:
        pat = re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE)
        if pat.search(cleaned):
            return phrase
    return None


def is_interrupt_command(
    text: str,
    phrases: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Return True if transcribed speech contains a spoken playback interrupt command."""
    return match_interrupt_phrase(text, phrases=phrases) is not None


class SpokenInterruptMonitor:
    """Monitors mic energy strictly while `tts.is_speaking` to catch spoken interrupts."""

    def __init__(
        self,
        tts: PiperTTS,
        stt: FasterWhisperSTT,
        *,
        phrases: str | list[str] | tuple[str, ...] | None = None,
        min_rms: float = 0.045,
        rms_ratio: float = 1.85,
        speech_cancelled: threading.Event | None = None,
        on_interrupt: Callable[[str], None] | None = None,
        stream_factory: Callable[..., Any] | None = None,
        frame_source: Iterable[np.ndarray] | None = None,
    ) -> None:
        self.tts = tts
        self.stt = stt
        self.phrases = parse_interrupt_phrases(phrases)
        self.min_rms = float(min_rms)
        self.rms_ratio = float(rms_ratio)
        self.speech_cancelled = speech_cancelled or threading.Event()
        self.on_interrupt = on_interrupt
        self._stream_factory = stream_factory or sd.InputStream
        self._frame_source = frame_source

        self.interrupted_phrase: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the lightweight daemon interrupt listener."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="vayu-spoken-interrupt",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop monitoring cleanly once the turn finishes."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        self._thread = None

    def check_frames(self, frames: Iterable[np.ndarray]) -> str | None:
        """Inspect a finite frame iterable; return matched interrupt phrase if triggered."""
        onset_ring: deque[np.ndarray] = deque(maxlen=2)
        consecutive_loud = 0
        capturing_burst = False
        burst_frames: list[np.ndarray] = []
        max_burst_frames = 10  # ~0.80 s @ 80 ms/frame

        for raw_frame in frames:
            if self._stop_event.is_set() or self.speech_cancelled.is_set():
                return self.interrupted_phrase
            if not self.tts.is_speaking:
                consecutive_loud = 0
                onset_ring.clear()
                if not capturing_burst:
                    continue

            frame = np.asarray(raw_frame, dtype=np.int16).reshape(-1)
            if capturing_burst:
                burst_frames.append(frame)
                if len(burst_frames) >= max_burst_frames:
                    matched = self._evaluate_burst(np.concatenate(burst_frames))
                    if matched is not None:
                        return matched
                    capturing_burst = False
                    burst_frames = []
                    consecutive_loud = 0
                    onset_ring.clear()
                continue

            mic_rms = compute_normalized_rms(frame)
            threshold = max(self.min_rms, self.tts.current_output_rms * self.rms_ratio)
            if mic_rms >= threshold:
                onset_ring.append(frame)
                consecutive_loud += 1
                if consecutive_loud >= 2:
                    capturing_burst = True
                    burst_frames = list(onset_ring)
            else:
                consecutive_loud = 0
                onset_ring.append(frame)

        if capturing_burst and burst_frames and not self.speech_cancelled.is_set():
            return self._evaluate_burst(np.concatenate(burst_frames))
        return self.interrupted_phrase

    def _evaluate_burst(self, pcm_int16: np.ndarray) -> str | None:
        if pcm_int16.size < 1600 or not self.stt.is_loaded:
            return None
        res = self.stt.transcribe(pcm_int16, fast_interrupt=True)
        phrase = match_interrupt_phrase(res.text, self.phrases)
        if phrase is not None:
            self.interrupted_phrase = phrase
            self.speech_cancelled.set()
            self.tts.stop()
            if self.on_interrupt is not None:
                self.on_interrupt(phrase)
            return phrase
        return None

    def _run_loop(self) -> None:
        if self._frame_source is not None:
            self.check_frames(self._frame_source)
            return

        stream = None
        try:
            while not self._stop_event.is_set() and not self.speech_cancelled.is_set():
                if not self.tts.is_speaking:
                    if stream is not None:
                        self._close_stream(stream)
                        stream = None
                    time.sleep(0.03)
                    continue

                actual_rate = SAMPLE_RATE
                actual_block = FRAME_SAMPLES
                if stream is None:
                    try:
                        if self._stream_factory is sd.InputStream:
                            stream, actual_rate, _ch, actual_block, _ha = open_resilient_input_stream(
                                target_rate=SAMPLE_RATE,
                                blocksize_target=FRAME_SAMPLES,
                                dtype="int16",
                            )
                        else:
                            stream = self._stream_factory(
                                samplerate=SAMPLE_RATE,
                                channels=1,
                                dtype="int16",
                                blocksize=FRAME_SAMPLES,
                            )
                            stream.start()
                    except Exception as exc:
                        # Gracefully fall back to Esc/Space when Windows driver disallows full-duplex
                        _LOGGER.debug("Spoken interrupt mic unavailable during playback: %s", exc)
                        return

                def _live_stream_frames():
                    while (
                        not self._stop_event.is_set()
                        and not self.speech_cancelled.is_set()
                        and self.tts.is_speaking
                    ):
                        data, _overflow = stream.read(actual_block)
                        if actual_rate == SAMPLE_RATE and np.asarray(data).ndim == 2 and np.asarray(data).shape[1] == 1:
                            yield np.asarray(data[:, 0], dtype=np.int16).copy()
                        else:
                            mono_f32 = resample_pcm_to_16k_mono_float32(np.asarray(data), actual_rate, SAMPLE_RATE)
                            yield np.clip(np.rint(mono_f32 * 32768.0), -32768, 32767).astype(np.int16)

                if self.check_frames(_live_stream_frames()) is not None:
                    return
        except Exception as exc:
            _LOGGER.debug("Spoken interrupt monitor stopped: %s", exc)
        finally:
            if stream is not None:
                self._close_stream(stream)

    @staticmethod
    def _close_stream(stream: Any) -> None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
