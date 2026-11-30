"""Unit tests for `PiperTTS`, `WakeWordDetector`, and `SentenceBuffer` TTS filtering."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np

from vayu.core.text_utils import SentenceBuffer
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import WakeWordDetector


class _FakeVoice:
    def __init__(self, sample_rate: int = 22050, samples_per_sentence: int = 4410) -> None:
        self.config = SimpleNamespace(sample_rate=sample_rate)
        self.samples_per_sentence = samples_per_sentence
        self.synthesized_texts: list[str] = []

    def synthesize(self, text: str, syn_config=None, include_alignments: bool = False):
        self.synthesized_texts.append(text)
        arr = np.ones(self.samples_per_sentence, dtype=np.int16) * 500
        yield SimpleNamespace(sample_rate=self.config.sample_rate, audio_int16_array=arr)


class _FakeOutputStream:
    def __init__(self, *, write_delay_sec: float = 0.0, **kwargs) -> None:
        self.write_delay_sec = write_delay_sec
        self.started = False
        self.stopped = False
        self.aborted = False
        self.closed = False
        self.chunks_written = 0

    def start(self) -> None:
        self.started = True

    def write(self, data: np.ndarray) -> None:
        if self.aborted:
            return
        if self.write_delay_sec > 0:
            time.sleep(self.write_delay_sec)
        self.chunks_written += 1

    def stop(self) -> None:
        self.stopped = True

    def abort(self) -> None:
        self.aborted = True

    def close(self) -> None:
        self.closed = True


def test_piper_tts_plays_sentences_in_queue_order() -> None:
    voice = _FakeVoice(sample_rate=22050, samples_per_sentence=2205)  # ~100ms audio
    streams: list[_FakeOutputStream] = []

    def _factory(**kwargs):
        s = _FakeOutputStream(**kwargs)
        streams.append(s)
        return s

    tts = PiperTTS(voice=voice, output_stream_factory=_factory)
    try:
        tts.speak_async("First sentence.")
        tts.speak_async("Second sentence.")
        assert tts.wait_until_done(timeout=2.0) is True
        assert voice.synthesized_texts == ["First sentence.", "Second sentence."]
        assert len(streams) == 2
        assert all(s.started and s.stopped and s.closed for s in streams)
    finally:
        tts.shutdown()


def test_piper_tts_barge_in_stop_drains_queue_and_aborts_under_100ms() -> None:
    # 1 second of audio = 20 chunks of 50ms each, delayed 25ms per chunk
    voice = _FakeVoice(sample_rate=22050, samples_per_sentence=22050)
    streams: list[_FakeOutputStream] = []
    first_chunk_written = threading.Event()

    class _SlowStream(_FakeOutputStream):
        def write(self, data: np.ndarray) -> None:
            first_chunk_written.set()
            super().write(data)

    def _factory(**kwargs):
        s = _SlowStream(write_delay_sec=0.025, **kwargs)
        streams.append(s)
        return s

    tts = PiperTTS(voice=voice, output_stream_factory=_factory)
    try:
        tts.speak_async("Long first sentence that will be interrupted.")
        tts.speak_async("Second sentence that must never start.")
        tts.speak_async("Third sentence that must never start.")

        assert first_chunk_written.wait(timeout=1.0)
        t0 = time.perf_counter()
        tts.stop()
        done = tts.wait_until_done(timeout=0.5)
        stop_elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert done is True
        assert stop_elapsed_ms < 100.0
        assert streams[0].aborted is True
        # Give worker a tiny tick to confirm drained sentences are never synthesized
        time.sleep(0.05)
        assert voice.synthesized_texts == ["Long first sentence that will be interrupted."]
    finally:
        tts.shutdown()


def test_sentence_buffer_filters_code_blocks_before_piper_tts() -> None:
    voice = _FakeVoice(sample_rate=22050, samples_per_sentence=1000)
    tts = PiperTTS(voice=voice, output_stream_factory=lambda **kw: _FakeOutputStream(**kw))
    buf = SentenceBuffer()

    try:
        streamed_deltas = [
            "Here is binary search ",
            "in C++.\n",
            "```cpp\n",
            "int bs(vector<int>& a, int t) { return -1; }\n",
            "```\n",
            "Time complexity is O(log n).",
        ]
        for delta in streamed_deltas:
            for sentence in buf.feed(delta):
                tts.speak_async(sentence)
        for tail in buf.flush():
            tts.speak_async(tail)

        assert tts.wait_until_done(timeout=2.0) is True
        assert voice.synthesized_texts == [
            "Here is binary search in C++.",
            "Time complexity is O(log n).",
        ]
    finally:
        tts.shutdown()


def test_piper_tts_graceful_fallback_when_unavailable(tmp_path) -> None:
    tts = PiperTTS(voice_name="nonexistent-invalid-voice", models_dir=tmp_path)
    # Mock preload failure without hitting network
    import piper.download_voices as dv

    orig = dv.download_voice
    dv.download_voice = lambda *a, **kw: (_ for _ in ()).throw(OSError("offline"))
    try:
        assert tts.preload() is False
        assert tts.available is False
        assert tts.fallback_reason is not None
        tts.speak_async("Should silently no-op without raising.")
    finally:
        dv.download_voice = orig


def test_wakeword_detector_triggers_resets_and_enforces_cooldown() -> None:
    class _FakeOWWModel:
        def __init__(self) -> None:
            self.calls = 0
            self.reset_calls = 0

        def predict(self, frame):
            self.calls += 1
            return {"hey_jarvis": 0.9 if self.calls in (1, 2) else 0.1}

        def reset(self) -> None:
            self.reset_calls += 1

    fake_model = _FakeOWWModel()
    detector = WakeWordDetector(threshold=0.5, cooldown_sec=2.0, model=fake_model)
    frame = np.zeros(1280, dtype=np.int16)

    assert detector.process_frame(frame) == "hey_jarvis"
    assert fake_model.reset_calls == 1
    # Second frame within 2.0s cooldown must not double-trigger
    assert detector.process_frame(frame) is None
    assert fake_model.calls == 1
