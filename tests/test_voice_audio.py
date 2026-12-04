"""Unit tests for `vayu.voice.audio` (VAD/silence termination, ring buffer, chimes, resampling)."""

from __future__ import annotations

import threading
from typing import Any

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


def test_resilient_mic_capture_wasapi_fallback_stereo_resample_and_portaudio_reset() -> None:
    from vayu.voice.audio import (
        _iter_mic_frames,
        open_resilient_input_stream,
        resample_pcm_to_16k_mono_float32,
    )

    class _FakePortAudioError(Exception):
        pass

    # Stereo 48 kHz sine tone (0.08s = 3840 frames @ 48000 Hz) resamples cleanly to 1280 mono float32 @ 16 kHz
    t48 = np.arange(3840, dtype=np.float32) / 48000.0
    sine_48k = (np.sin(2.0 * np.pi * 440.0 * t48) * 16000.0).astype(np.int16)
    stereo_48k = np.column_stack([sine_48k, sine_48k])
    down_f32 = resample_pcm_to_16k_mono_float32(stereo_48k, src_rate=48000, dst_rate=16000)
    assert down_f32.dtype == np.float32
    assert down_f32.shape == (1280,)
    assert float(np.max(np.abs(down_f32))) > 0.4

    hostapis = [
        {"name": "MME", "default_input_device": 0},
        {"name": "Windows DirectSound", "default_input_device": 1},
        {"name": "Windows WASAPI", "default_input_device": 2},
    ]
    devices = [
        {"name": "MME Mic", "hostapi": 0, "max_input_channels": 2, "default_samplerate": 44100.0},
        {"name": "DirectSound Mic", "hostapi": 1, "max_input_channels": 2, "default_samplerate": 44100.0},
        {"name": "WASAPI Mic Array", "hostapi": 2, "max_input_channels": 2, "default_samplerate": 48000.0},
    ]

    attempts: list[tuple[Any, int, int]] = []
    resets: list[str] = []

    class _FakeStream:
        def __init__(self, rate: int, ch: int, block: int) -> None:
            self.rate = rate
            self.ch = ch
            self.block = block
            self.reads = 0

        def start(self) -> None:
            pass

        def read(self, n: int):
            self.reads += 1
            return (np.ones((n, self.ch), dtype=np.int16) * 2500, False)

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    def _make_sd(fail_until_reset: bool = False):
        class _FakeSD:
            def query_hostapis(self):
                return hostapis

            def query_devices(self):
                return devices

            def _terminate(self):
                resets.append("terminate")

            def _initialize(self):
                resets.append("initialize")

            def InputStream(self, *, samplerate: int, channels: int, dtype: str, blocksize: int, device: Any = None):
                attempts.append((device, samplerate, channels))
                if fail_until_reset and not resets:
                    raise _FakePortAudioError("PaErrorCode -9999: Undefined external error [MME error 1]")
                # Default MME (device=None) & mono 16kHz WASAPI fail; only WASAPI device=2 @ 48000Hz ch=2 succeeds!
                if device == 2 and samplerate == 48000 and channels == 2:
                    return _FakeStream(samplerate, channels, blocksize)
                raise _FakePortAudioError("PaErrorCode -9999: Undefined external error [MME error 1]")

        return _FakeSD()

    # Case 1: Default fails MME -9999 -> probes WASAPI before DirectSound/MME and opens 48kHz ch=2
    sd1 = _make_sd(fail_until_reset=False)
    stream, actual_rate, actual_ch, actual_block, ha_name = open_resilient_input_stream(16000, 1280, sd_mod=sd1)
    stream.stop()
    stream.close()
    assert "WASAPI" in ha_name
    assert (actual_rate, actual_ch, actual_block) == (48000, 2, 3840)
    assert attempts[0] == (None, 16000, 1)
    assert all(d != 1 and d != 0 for d, _sr, _ch in attempts[1:])  # never fell through WASAPI to DS/MME

    # Case 2: _iter_mic_frames reads native 3840-sample stereo frames and yields exact 1280-sample 16kHz mono int16!
    stop_ev = threading.Event()
    collected: list[np.ndarray] = []
    for frame in _iter_mic_frames(16000, 1280, stop_ev, sd_mod=sd1):
        collected.append(frame)
        stop_ev.set()
    assert len(collected) == 1
    assert collected[0].shape == (1280,) and collected[0].dtype == np.int16
    assert abs(float(np.mean(collected[0])) - 2500.0) <= 5.0

    # Case 3: PortAudio reset + re-probe recovers after initial probe failure (e.g., sleep / BT switch)
    attempts.clear()
    resets.clear()
    sd2 = _make_sd(fail_until_reset=True)
    s2, sr2, ch2, _blk2, _ha2 = open_resilient_input_stream(16000, 1280, sd_mod=sd2)
    s2.stop()
    s2.close()
    assert resets == ["terminate", "initialize"]
    assert (sr2, ch2) == (48000, 2)


def test_resilient_mic_capture_wdmks_callback_fallback_when_blocking_unsupported() -> None:
    from vayu.voice.audio import _iter_mic_frames, open_resilient_input_stream

    class _FakePortAudioError(Exception):
        pass

    hostapis = [
        {"name": "MME", "default_input_device": 0},
        {"name": "Windows WASAPI", "default_input_device": 1},
        {"name": "Windows WDM-KS", "default_input_device": 2},
    ]
    devices = [
        {"name": "MME Mic", "hostapi": 0, "max_input_channels": 2, "default_samplerate": 44100.0},
        {"name": "WASAPI Mic", "hostapi": 1, "max_input_channels": 2, "default_samplerate": 48000.0},
        {"name": "WDM-KS Mic Array", "hostapi": 2, "max_input_channels": 2, "default_samplerate": 48000.0},
    ]

    class _FakeCallbackStream:
        def __init__(self, rate: int, ch: int, block: int, callback: Any) -> None:
            self.rate = rate
            self.ch = ch
            self.block = block
            self.callback = callback
            self._timer: threading.Timer | None = None

        def start(self) -> None:
            def _push() -> None:
                chunk = np.ones((self.block, self.ch), dtype=np.int16) * 3200
                self.callback(chunk, self.block, None, None)

            self._timer = threading.Timer(0.01, _push)
            self._timer.daemon = True
            self._timer.start()

        def stop(self) -> None:
            if self._timer is not None:
                self._timer.cancel()

        def close(self) -> None:
            self.stop()

    class _FakeWdmksSD:
        def query_hostapis(self):
            return hostapis

        def query_devices(self):
            return devices

        def InputStream(
            self,
            *,
            samplerate: int,
            channels: int,
            dtype: str,
            blocksize: int,
            device: Any = None,
            callback: Any = None,
        ):
            if callback is None:
                raise _FakePortAudioError(
                    "Blocking API not supported yet [Windows WDM-KS error -9999]"
                )
            if device == 2 and samplerate == 48000 and channels == 2:
                return _FakeCallbackStream(samplerate, channels, blocksize, callback)
            raise _FakePortAudioError("Invalid format")

    sd_wdmks = _FakeWdmksSD()
    stop_ev = threading.Event()
    frames = []
    for frame in _iter_mic_frames(16000, 1280, stop_ev, sd_mod=sd_wdmks):
        frames.append(frame)
        stop_ev.set()

    assert len(frames) == 1
    assert frames[0].shape == (1280,) and frames[0].dtype == np.int16
    assert abs(float(np.mean(frames[0])) - 3200.0) <= 5.0

    # Direct open exposes .read_available + (callback) label
    stream, sr, ch, blk, ha = open_resilient_input_stream(16000, 1280, sd_mod=sd_wdmks)
    try:
        assert "WDM-KS" in ha and "callback" in ha
        assert (sr, ch, blk) == (48000, 2, 3840)
        assert isinstance(stream.read_available, int)
    finally:
        stream.stop()
        stream.close()
