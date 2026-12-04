"""Windows 11 microphone capture, VAD/energy end-of-speech recording, and chime synthesis."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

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


def _interp_mono_float32(mono_f32: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Linear-interpolate 1D float32 audio from `src_rate` to `dst_rate`."""
    arr = np.asarray(mono_f32, dtype=np.float32).reshape(-1)
    if int(src_rate) == int(dst_rate) or arr.size == 0:
        return arr
    src_len = arr.shape[0]
    dst_len = max(1, int(round(src_len * int(dst_rate) / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, num=src_len, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def resample_pcm_to_16k_mono_float32(
    audio: np.ndarray,
    src_rate: int,
    dst_rate: int = SAMPLE_RATE,
) -> np.ndarray:
    """Downmix channels to mono float32 in `[-1.0, 1.0]` and resample cleanly to `dst_rate`."""
    arr = np.asarray(audio)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if arr.ndim > 1 and arr.shape[1] > 1:
        mono = np.mean(arr.astype(np.float32), axis=1)
    else:
        mono = arr.reshape(-1).astype(np.float32)
    if not np.issubdtype(arr.dtype, np.floating):
        mono = mono / 32768.0
    mono = np.clip(mono, -1.0, 1.0)
    return _interp_mono_float32(mono, src_rate, dst_rate)


def resample_linear(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Lightweight linear resampler (preserves int16 range cleanly)."""
    if src_rate == dst_rate or audio.size == 0:
        return np.asarray(audio, dtype=np.int16)
    f32 = np.asarray(audio, dtype=np.float32).reshape(-1)
    resampled = _interp_mono_float32(f32, src_rate, dst_rate)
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


def _hostapi_priority_rank(name: str) -> int:
    low = (name or "").lower()
    if "wasapi" in low:
        return 0
    if "directsound" in low:
        return 1
    if "mme" in low:
        return 2
    return 3


class _CallbackInputStreamAdapter:
    """Thread-safe `.read(n)` / `.read_available` wrapper around a PortAudio callback `InputStream`.

    Required on Windows drivers such as `Windows WDM-KS` that reject blocking `.read()` calls
    with `PaErrorCode -9999: Blocking API not supported yet`, while working cleanly in callback mode.
    """

    def __init__(
        self,
        sd_lib: Any,
        *,
        samplerate: int,
        channels: int,
        dtype: str,
        blocksize: int,
        device: int | str | None = None,
    ) -> None:
        self._samplerate = int(samplerate)
        self._channels = int(channels)
        self._dtype = np.dtype(dtype)
        self._max_buffer_frames = max(int(blocksize) * 24, self._samplerate * 2)
        self._chunks: deque[np.ndarray] = deque()
        self._available = 0
        self._overflowed = False
        self._closed = False
        self._cond = threading.Condition()

        def _on_audio(indata: Any, _frames: int, _time_info: Any, status: Any) -> None:
            chunk = np.asarray(indata, dtype=self._dtype).copy()
            if chunk.ndim == 1:
                chunk = chunk.reshape(-1, 1)
            with self._cond:
                if self._closed:
                    return
                if getattr(status, "input_overflow", False):
                    self._overflowed = True
                if chunk.shape[0] > 0:
                    self._chunks.append(chunk)
                    self._available += int(chunk.shape[0])
                    while self._available > self._max_buffer_frames and len(self._chunks) > 1:
                        dropped = self._chunks.popleft()
                        self._available -= int(dropped.shape[0])
                        self._overflowed = True
                self._cond.notify_all()

        stream_kwargs: dict[str, Any] = {
            "samplerate": self._samplerate,
            "channels": self._channels,
            "dtype": dtype,
            "blocksize": int(blocksize),
            "callback": _on_audio,
        }
        if device is not None:
            stream_kwargs["device"] = device
        self._stream = sd_lib.InputStream(**stream_kwargs)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def read_available(self) -> int:
        with self._cond:
            return self._available

    def start(self) -> None:
        self._closed = False
        self._stream.start()

    def read(self, frames: int) -> tuple[np.ndarray, bool]:
        need = max(1, int(frames))
        deadline = time.monotonic() + max(1.5, 4.0 * need / max(8000, self._samplerate))
        with self._cond:
            while self._available < need and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                self._cond.wait(timeout=min(0.1, remaining))

            overflow = self._overflowed
            self._overflowed = False
            if self._available <= 0:
                return np.zeros((0, self._channels), dtype=self._dtype), overflow

            take = min(need, self._available)
            parts: list[np.ndarray] = []
            collected = 0
            while collected < take and self._chunks:
                head = self._chunks[0]
                rem = take - collected
                if head.shape[0] <= rem:
                    parts.append(self._chunks.popleft())
                    collected += int(head.shape[0])
                else:
                    parts.append(head[:rem].copy())
                    self._chunks[0] = head[rem:]
                    collected += rem
            self._available -= collected
            out = np.vstack(parts) if len(parts) > 1 else parts[0]
            return out, overflow

    def stop(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        stop_fn = getattr(self._stream, "stop", None)
        if callable(stop_fn):
            stop_fn()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._chunks.clear()
            self._available = 0
            self._cond.notify_all()
        close_fn = getattr(self._stream, "close", None)
        if callable(close_fn):
            close_fn()


def _build_resilient_input_candidates(
    sd_mod: Any,
    target_rate: int,
    configured_device: int | str | None,
) -> list[tuple[int | str | None, int, int, str]]:
    """Order `(device, samplerate, channels, hostapi_label)` with WASAPI -> DirectSound -> MME -> WDM-KS."""
    candidates: list[tuple[int | str | None, int, int, str]] = []
    seen: set[tuple[Any, int, int]] = set()

    def _add(dev: Any, sr: int, ch: int, label: str) -> None:
        sr_int = max(8000, int(round(sr)))
        ch_int = max(1, min(2, int(ch)))
        key = (dev, sr_int, ch_int)
        if key not in seen:
            seen.add(key)
            candidates.append((dev, sr_int, ch_int, label))

    # 1. Configured / OS default input device at 16000 Hz mono first
    _add(configured_device, target_rate, 1, "default")

    try:
        hostapis = list(sd_mod.query_hostapis())
        devices = list(sd_mod.query_devices())
    except Exception:
        return candidates

    ranked_devs: list[tuple[tuple[int, int, int, int], int, dict[str, Any], str]] = []
    for idx, dev in enumerate(devices):
        max_in = int(dev.get("max_input_channels", 0) or 0)
        if max_in <= 0:
            continue
        ha_idx = int(dev.get("hostapi", -1))
        ha_info = hostapis[ha_idx] if 0 <= ha_idx < len(hostapis) else {}
        ha_name = str(ha_info.get("name", "unknown"))
        rank = _hostapi_priority_rank(ha_name)
        is_ha_def = 0 if idx == int(ha_info.get("default_input_device", -1)) else 1
        dev_name = str(dev.get("name", ""))
        is_loopback = 1 if any(k in dev_name.lower() for k in ("pc speaker", "stereo mix", "loopback")) else 0
        # Real microphones always precede speaker loopbacks across all host APIs
        ranked_devs.append(((is_loopback, rank, is_ha_def, idx), idx, dev, ha_name))

    ranked_devs.sort(key=lambda item: item[0])

    for (_rank_tup, idx, dev, ha_name) in ranked_devs:
        max_in = int(dev.get("max_input_channels", 1) or 1)
        def_sr = int(round(float(dev.get("default_samplerate", target_rate) or target_rate)))
        rates = [target_rate] + ([def_sr] if def_sr > 0 and def_sr != target_rate else [])
        channels = [1] + ([2] if max_in >= 2 else [])
        for sr in rates:
            for ch in channels:
                _add(idx, sr, ch, ha_name)
    return candidates


def open_resilient_input_stream(
    target_rate: int = SAMPLE_RATE,
    blocksize_target: int = FRAME_SAMPLES,
    *,
    device: int | str | None = None,
    dtype: str = "int16",
    sd_mod: Any | None = None,
) -> tuple[Any, int, int, int, str]:
    """Open `InputStream` trying default 16kHz -> WASAPI/DirectSound/MME/WDM-KS (blocking, then callback) + PortAudio reset."""
    sd_lib = sd_mod or sd

    def _close_quiet(stream: Any) -> None:
        if stream is None:
            return
        for attr in ("stop", "close"):
            try:
                getattr(stream, attr)()
            except Exception:
                pass

    def _probe_once() -> tuple[tuple[Any, int, int, int, str] | None, Exception | None]:
        last_exc: Exception | None = None
        candidates = _build_resilient_input_candidates(sd_lib, target_rate, device)

        # Pass A: standard blocking InputStream (fast path, preserves WASAPI -> DS -> MME order)
        for dev, sr, ch, ha_name in candidates:
            native_block = max(1, int(round(blocksize_target * sr / float(target_rate))))
            kwargs: dict[str, Any] = {
                "samplerate": sr,
                "channels": ch,
                "dtype": dtype,
                "blocksize": native_block,
            }
            if dev is not None:
                kwargs["device"] = dev
            stream = None
            try:
                stream = sd_lib.InputStream(**kwargs)
                stream.start()
                return (stream, sr, ch, native_block, ha_name), None
            except Exception as exc:
                last_exc = exc
                _close_quiet(stream)

        # Pass B: callback-backed InputStream (required on Windows WDM-KS when blocking API is unsupported)
        for dev, sr, ch, ha_name in candidates:
            native_block = max(1, int(round(blocksize_target * sr / float(target_rate))))
            adapter = None
            try:
                adapter = _CallbackInputStreamAdapter(
                    sd_lib,
                    samplerate=sr,
                    channels=ch,
                    dtype=dtype,
                    blocksize=native_block,
                    device=dev,
                )
                adapter.start()
                return (adapter, sr, ch, native_block, f"{ha_name} (callback)"), None
            except Exception as exc:
                last_exc = exc
                _close_quiet(adapter)

        return None, last_exc

    res, err1 = _probe_once()
    if res is not None:
        return res

    # Reset PortAudio once (recovers from sleep / Bluetooth mic switch) and re-probe
    try:
        term = getattr(sd_lib, "_terminate", None)
        init = getattr(sd_lib, "_initialize", None)
        if callable(term) and callable(init):
            term()
            init()
    except Exception:
        pass

    res2, err2 = _probe_once()
    if res2 is not None:
        return res2

    final_err = err2 or err1 or RuntimeError("No working audio input device found.")
    raise RuntimeError(f"Audio input unavailable across WASAPI/DirectSound/MME/WDM-KS: {final_err}") from final_err


def _iter_mic_frames(
    sample_rate: int,
    frame_samples: int,
    stop_event: threading.Event | None,
    *,
    device: int | str | None = None,
    sd_mod: Any | None = None,
) -> Iterable[np.ndarray]:
    """Yield 16kHz-target mono int16 frames via resilient WASAPI/DirectSound/MME/WDM-KS stream fallback."""
    stream, actual_rate, _actual_ch, actual_block, _ha = open_resilient_input_stream(
        target_rate=sample_rate,
        blocksize_target=frame_samples,
        device=device,
        dtype="int16",
        sd_mod=sd_mod,
    )
    try:
        while stop_event is None or not stop_event.is_set():
            data, _overflowed = stream.read(actual_block)
            arr = np.asarray(data)
            if arr.size == 0:
                if getattr(stream, "closed", False):
                    break
                continue
            if actual_rate == sample_rate and arr.ndim == 2 and arr.shape[1] == 1 and arr.dtype == np.int16:
                yield np.asarray(arr[:, 0], dtype=np.int16).copy()
                continue
            mono_f32 = resample_pcm_to_16k_mono_float32(arr, src_rate=actual_rate, dst_rate=sample_rate)
            if mono_f32.size == 0:
                continue
            yield np.clip(np.rint(mono_f32 * 32768.0), -32768, 32767).astype(np.int16)
    finally:
        for attr in ("stop", "close"):
            try:
                getattr(stream, attr)()
            except Exception:
                pass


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
