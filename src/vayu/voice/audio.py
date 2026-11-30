"""Windows 11 microphone capture, VAD/energy end-of-speech recording, and chime synthesis."""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280  # 80 ms @ 16 kHz (matches openWakeWord & Silero VAD windows)
FRAME_DURATION_SEC = FRAME_SAMPLES / SAMPLE_RATE
DEFAULT_SILENCE_SEC = 0.65
DEFAULT_MIN_SPEECH_SEC = 0.25


@dataclass(frozen=True)
class AudioDeviceInfo:
    """Normalized metadata for a system audio input or output device."""

    index: int
    name: str
    max_input_channels: int
    max_output_channels: int
    default_samplerate: float
    is_default_input: bool = False
    is_default_output: bool = False


def list_audio_devices() -> list[AudioDeviceInfo]:
    """Query available PortAudio input/output devices via `sounddevice`."""
    devices = sd.query_devices()
    default_in, default_out = sd.default.device
    results: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(devices):
        results.append(
            AudioDeviceInfo(
                index=idx,
                name=str(dev.get("name", f"Device {idx}")),
                max_input_channels=int(dev.get("max_input_channels", 0)),
                max_output_channels=int(dev.get("max_output_channels", 0)),
                default_samplerate=float(dev.get("default_samplerate", SAMPLE_RATE)),
                is_default_input=(idx == default_in),
                is_default_output=(idx == default_out),
            )
        )
    return results


def compute_rms(frame: np.ndarray) -> float:
    """Compute root-mean-square amplitude of an audio frame."""
    if frame.size == 0:
        return 0.0
    arr = frame.astype(np.float32, copy=False)
    return float(np.sqrt(np.mean(arr * arr)))


def compute_normalized_rms(frame: np.ndarray) -> float:
    """Compute normalized `[0.0, 1.0]` RMS amplitude for `int16` (or float) audio."""
    if frame.size == 0:
        return 0.0
    if np.issubdtype(frame.dtype, np.floating):
        arr = np.clip(frame.astype(np.float32, copy=False), -1.0, 1.0)
        return float(np.sqrt(np.mean(arr * arr)))
    return min(1.0, compute_rms(frame) / 32768.0)


def resample_linear(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Lightweight linear resampler (preserves int16 range cleanly)."""
    if src_rate == dst_rate or audio.size == 0:
        return audio.astype(np.int16, copy=False)

    src_len = audio.shape[0]
    dst_len = max(1, int(round(src_len * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, num=src_len, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    resampled = np.interp(x_new, x_old, audio.astype(np.float32))
    return np.clip(np.rint(resampled), -32768, 32767).astype(np.int16)


def generate_chime_pcm(
    kind: Literal["wake", "done", "error"],
    sample_rate: int = 24000,
) -> np.ndarray:
    """Synthesize a lightweight soft sine-envelope chime as 16-bit PCM."""

    def _tone(freq_hz: float, duration_sec: float, amp: float = 0.14) -> np.ndarray:
        n = max(1, int(sample_rate * duration_sec))
        t = np.arange(n, dtype=np.float32) / float(sample_rate)
        # Smooth raised-cosine attack and exponential-like fade out
        attack = min(n // 4, int(sample_rate * 0.015))
        env = np.ones(n, dtype=np.float32)
        if attack > 0:
            env[:attack] = 0.5 * (1.0 - np.cos(np.pi * np.arange(attack) / attack))
        decay_len = n - attack
        if decay_len > 0:
            env[attack:] = np.linspace(1.0, 0.0, decay_len, dtype=np.float32) ** 1.5
        wave = np.sin(2.0 * math.pi * freq_hz * t) * env * amp
        return np.clip(wave * 32767.0, -32768.0, 32767.0).astype(np.int16)

    gap = np.zeros(int(sample_rate * 0.025), dtype=np.int16)
    if kind == "wake":
        return np.concatenate([_tone(523.25, 0.075), gap, _tone(659.25, 0.11)])
    if kind == "done":
        return _tone(440.0, 0.10, amp=0.10)
    return np.concatenate([_tone(240.0, 0.08, amp=0.14), gap, _tone(196.0, 0.10, amp=0.14)])


def play_chime(
    kind: Literal["wake", "done", "error"],
    *,
    blocking: bool = False,
    sample_rate: int = 24000,
) -> None:
    """Play a non-intrusive audio cue; silently degrades if no output device exists."""
    pcm = generate_chime_pcm(kind, sample_rate=sample_rate)
    try:
        sd.play(pcm, samplerate=sample_rate, blocking=blocking)
    except Exception:
        pass


def _iter_mic_frames(
    sample_rate: int,
    frame_samples: int,
    stop_event: threading.Event | None,
) -> Iterable[np.ndarray]:
    """Yield mono int16 frames from the default Windows microphone via `sounddevice`."""
    with sd.InputStream(
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        blocksize=frame_samples,
    ) as stream:
        while stop_event is None or not stop_event.is_set():
            data, _overflowed = stream.read(frame_samples)
            yield np.asarray(data[:, 0], dtype=np.int16).copy()


def record_utterance(
    *,
    sample_rate: int = SAMPLE_RATE,
    frame_samples: int = FRAME_SAMPLES,
    silence_duration_sec: float = DEFAULT_SILENCE_SEC,
    max_record_sec: float = 15.0,
    pre_speech_ms: int = 300,
    energy_threshold: float = 450.0,
    min_speech_sec: float = DEFAULT_MIN_SPEECH_SEC,
    trim_silence: bool | None = None,
    adaptive: bool = True,
    vad_fn: Callable[[np.ndarray], bool] | None = None,
    stop_event: threading.Event | None = None,
    wait_for_speech_timeout_sec: float | None = None,
    frame_source: Iterable[np.ndarray] | None = None,
) -> np.ndarray:
    """Capture a single spoken utterance with pre-speech ring buffer and silence timeout.

    Args:
        sample_rate: Capture sample rate in Hz (default 16000).
        frame_samples: Frame size in samples (default 1280 = 80 ms).
        silence_duration_sec: Trailing silence duration that closes the utterance.
        max_record_sec: Hard ceiling on recorded speech duration.
        pre_speech_ms: Ring buffer length kept before speech onset so first syllables remain intact.
        energy_threshold: Base RMS threshold in int16 units.
        min_speech_sec: Minimum active speech duration (seconds) to avoid noise-click false triggers.
        trim_silence: Trim leading/trailing dead silence (defaults to True for live mic capture).
        adaptive: Dynamically adapt noise floor from quiet pre-speech frames.
        vad_fn: Optional VAD predicate `(int16_frame) -> bool`.
        stop_event: Optional event to interrupt capture cleanly (e.g. PTT release).
        wait_for_speech_timeout_sec: Maximum wait before speech begins; returns empty array on timeout.
        frame_source: Optional injectable iterable of frames for deterministic testing.

    Returns:
        1D `np.int16` waveform at `sample_rate`, or empty array if timed out / cancelled with no speech.
    """
    frame_sec = frame_samples / float(sample_rate)
    pre_frames = max(1, int(round((pre_speech_ms / 1000.0) / frame_sec)))
    max_speech_frames = max(1, int(math.ceil(max_record_sec / frame_sec)))
    max_silence_frames = max(1, int(math.ceil(silence_duration_sec / frame_sec)))
    min_speech_frames = int(min_speech_sec / frame_sec) if min_speech_sec > 0 else 0
    max_wait_frames = (
        max(1, int(math.ceil(wait_for_speech_timeout_sec / frame_sec)))
        if wait_for_speech_timeout_sec is not None
        else None
    )

    ring: deque[np.ndarray] = deque(maxlen=pre_frames)
    recorded: list[np.ndarray] = []
    speech_started = False
    silence_frames = 0
    wait_frames = 0
    speech_frame_count = 0
    first_speech_idx: int | None = None
    last_speech_idx = 0
    noise_ema: float | None = None

    frames = frame_source if frame_source is not None else _iter_mic_frames(
        sample_rate, frame_samples, stop_event
    )

    for raw_frame in frames:
        if stop_event is not None and stop_event.is_set():
            break

        frame = np.asarray(raw_frame, dtype=np.int16).reshape(-1)
        rms = compute_rms(frame)

        if adaptive and not speech_started:
            if noise_ema is None:
                noise_ema = rms if rms < energy_threshold else energy_threshold * 0.25
            elif rms < max(energy_threshold, noise_ema * 2.0):
                noise_ema = 0.85 * noise_ema + 0.15 * rms

        effective_threshold = (
            max(energy_threshold, noise_ema * 2.5) if (adaptive and noise_ema is not None) else energy_threshold
        )

        is_speech = bool(vad_fn(frame)) if vad_fn is not None else (rms >= effective_threshold)

        if not speech_started:
            if is_speech:
                speech_started = True
                recorded.extend(ring)
                first_speech_idx = len(recorded)
                recorded.append(frame)
                last_speech_idx = len(recorded) - 1
                speech_frame_count = 1
                silence_frames = 0
            else:
                ring.append(frame)
                wait_frames += 1
                if max_wait_frames is not None and wait_frames >= max_wait_frames:
                    return np.empty(0, dtype=np.int16)
        else:
            recorded.append(frame)
            if is_speech:
                silence_frames = 0
                last_speech_idx = len(recorded) - 1
                speech_frame_count += 1
            else:
                silence_frames += 1

            if silence_frames >= max_silence_frames or len(recorded) >= max_speech_frames:
                break

    if not speech_started or not recorded:
        return np.empty(0, dtype=np.int16)
    if min_speech_frames > 0 and speech_frame_count < min_speech_frames:
        return np.empty(0, dtype=np.int16)

    should_trim = (frame_source is None) if trim_silence is None else bool(trim_silence)
    if should_trim and first_speech_idx is not None:
        start_idx = max(0, first_speech_idx - 1)
        end_idx = min(len(recorded), last_speech_idx + 2)
        recorded = recorded[start_idx:end_idx]

    return np.concatenate(recorded).astype(np.int16, copy=False)
