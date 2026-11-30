"""Unit tests for `vayu.voice.audio` (VAD/silence termination, ring buffer, chimes, resampling)."""

from __future__ import annotations

import threading

import numpy as np

from vayu.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    compute_rms,
    generate_chime_pcm,
    record_utterance,
    resample_linear,
)


def _silence_frame(amp: int = 10) -> np.ndarray:
    rng = np.random.default_rng(42)
    return rng.integers(-amp, amp + 1, size=FRAME_SAMPLES, dtype=np.int16)


def _speech_frame(amp: int = 4000) -> np.ndarray:
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / float(SAMPLE_RATE)
    return (np.sin(2.0 * np.pi * 440.0 * t) * amp).astype(np.int16)


def test_record_utterance_keeps_pre_speech_ring_buffer_and_stops_on_silence() -> None:
    # 6 quiet frames (~480ms), 4 speech frames (~320ms), then 20 silent frames (~1.6s)
    # With pre_speech_ms=300 (4 frames) and silence_duration_sec=1.1 (14 frames),
    # recording should capture 4 pre-speech + 4 speech + 14 trailing silence = 22 frames.
    frames = (
        [_silence_frame(20) for _ in range(6)]
        + [_speech_frame(5000) for _ in range(4)]
        + [_silence_frame(20) for _ in range(20)]
    )

    pcm = record_utterance(
        silence_duration_sec=1.1,
        max_record_sec=15.0,
        pre_speech_ms=300,
        energy_threshold=450.0,
        adaptive=False,
        frame_source=frames,
    )

    assert pcm.dtype == np.int16
    # Pre-speech (4 frames) + speech (4 frames) + silence cutoff (14 frames) = 22 frames
    assert pcm.size == 22 * FRAME_SAMPLES
    # First frame is pre-speech (quiet), and speech starts inside the captured buffer
    assert compute_rms(pcm[:FRAME_SAMPLES]) < 100.0
    assert compute_rms(pcm[4 * FRAME_SAMPLES : 8 * FRAME_SAMPLES]) > 2000.0


def test_record_utterance_respects_custom_vad_and_max_record_sec() -> None:
    # Continuous speech frames bounded by max_record_sec=0.4s (5 frames)
    frames = [_speech_frame(3000) for _ in range(20)]
    pcm = record_utterance(
        silence_duration_sec=1.1,
        max_record_sec=0.4,
        pre_speech_ms=80,
        vad_fn=lambda f: compute_rms(f) > 500.0,
        frame_source=frames,
    )
    assert pcm.size == 5 * FRAME_SAMPLES


def test_record_utterance_returns_empty_on_wait_timeout_or_stop_event() -> None:
    quiet_frames = [_silence_frame(10) for _ in range(30)]
    empty = record_utterance(
        wait_for_speech_timeout_sec=0.4,
        energy_threshold=450.0,
        adaptive=False,
        frame_source=quiet_frames,
    )
    assert empty.size == 0

    stop = threading.Event()
    stop.set()
    cancelled = record_utterance(
        stop_event=stop,
        frame_source=[_speech_frame(4000) for _ in range(5)],
    )
    assert cancelled.size == 0


def test_generate_chime_pcm_and_resample_linear() -> None:
    for kind in ("wake", "done", "error"):
        pcm = generate_chime_pcm(kind, sample_rate=24000)
        assert pcm.dtype == np.int16
        assert pcm.size > 1000
        assert np.max(np.abs(pcm)) > 100

    src = _speech_frame(3000)  # 1280 samples @ 16000 Hz (80 ms)
    up = resample_linear(src, 16000, 22050)
    assert up.dtype == np.int16
    assert abs(up.size - int(round(src.size * 22050 / 16000))) <= 1
