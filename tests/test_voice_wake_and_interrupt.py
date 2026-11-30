"""Unit tests for expanded wake phrases, spoken interrupts, audio trim, and early chunks."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.text_utils import SentenceBuffer
from vayu.tools import build_default_registry
from vayu.voice.audio import FRAME_SAMPLES, SAMPLE_RATE, record_utterance
from vayu.voice.interrupt import SpokenInterruptMonitor, is_interrupt_command, match_interrupt_phrase
from vayu.voice.session import VoiceSession
from vayu.voice.stt import FasterWhisperSTT, TranscriptionResult
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import VayuKeywordWakeDetector, extract_wake_command


def _loud_frame(amp: int = 8000) -> np.ndarray:
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / float(SAMPLE_RATE)
    return (np.sin(2.0 * np.pi * 440.0 * t) * amp).astype(np.int16)


def _quiet_frame(amp: int = 20) -> np.ndarray:
    return np.full(FRAME_SAMPLES, amp, dtype=np.int16)


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        ("Hi", ("hi", "")),
        ("Hello!", ("hello", "")),
        ("Hey", ("hey", "")),
        ("Hey Vayu", ("hey vayu", "")),
        ("Wake up", ("wake up", "")),
        ("Wake up bro", ("wake up bro", "")),
        ("Hi Vayu, open YouTube", ("hi vayu", "open YouTube")),
        ("Hi, Vayu, open YouTube", ("hi vayu", "open YouTube")),
        ("Hello, what time is it", ("hello", "what time is it")),
        ("Wake up bro, open Downloads", ("wake up bro", "open Downloads")),
        ("...Ok Vayu open Chrome", ("ok vayu", "open Chrome")),
        ("Wayu open downloads", ("vayu", "open downloads")),
        ("Hey Bayu, check time", ("hey vayu", "check time")),
        ("Uth ja Vayu", ("uth ja", "Vayu")),
        ("Sun Vayu open github", ("sun vayu", "open github")),
        ("this is high quality", (None, "")),
        ("high speed internet", (None, "")),
        ("shell script failed", (None, "")),
        ("I said hi earlier", (None, "")),
        ("open chrome", (None, "")),
        ("", (None, "")),
    ],
)
def test_extract_wake_phrases_and_false_trigger_guards(
    transcript: str,
    expected: tuple[str | None, str],
) -> None:
    assert extract_wake_command(transcript) == expected


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        ("shut up", True),
        ("Shut up!", True),
        ("shutup", True),
        ("stop", True),
        ("please stop now", True),
        ("mute", True),
        ("chup", True),
        ("chup ho ja", True),
        ("chup kar", True),
        ("bas", True),
        ("bas kar", True),
        ("ruko", True),
        ("band karo", True),
        ("basketball game", False),
        ("unstoppable code", False),
        ("tell me more", False),
        ("", False),
    ],
)
def test_is_interrupt_command_word_boundaries(transcript: str, expected: bool) -> None:
    assert is_interrupt_command(transcript) is expected


def test_spoken_interrupt_monitor_ignores_bleed_and_triggers_on_speech() -> None:
    class _FakeTTSState:
        is_speaking = True
        current_output_rms = 0.25  # speaker output baseline -> threshold 0.25 * 1.85 = 0.4625

        def __init__(self) -> None:
            self.stopped = False

        def stop(self) -> None:
            self.stopped = True
            self.is_speaking = False

    fake_tts = _FakeTTSState()
    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.is_loaded = True
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="shut up", language="en", latency_ms=20.0, duration_sec=0.8
    )

    # 1. Bleed frames (~0.18 RMS normalized) are below threshold 0.4625 -> must NOT invoke STT
    bleed_frames = [_loud_frame(amp=6000) for _ in range(12)]
    cancelled1 = threading.Event()
    mon1 = SpokenInterruptMonitor(
        tts=fake_tts,  # type: ignore[arg-type]
        stt=fake_stt,
        min_rms=0.045,
        rms_ratio=1.85,
        speech_cancelled=cancelled1,
    )
    assert mon1.check_frames(bleed_frames) is None
    assert cancelled1.is_set() is False
    assert fake_tts.stopped is False
    fake_stt.transcribe.assert_not_called()

    # 2. Loud user voice spike (~0.70 RMS normalized) exceeds threshold -> transcribes & interrupts
    loud_voice_frames = [_loud_frame(amp=24000) for _ in range(14)]
    cancelled2 = threading.Event()
    triggered: list[str] = []
    mon2 = SpokenInterruptMonitor(
        tts=fake_tts,  # type: ignore[arg-type]
        stt=fake_stt,
        min_rms=0.045,
        rms_ratio=1.85,
        speech_cancelled=cancelled2,
        on_interrupt=triggered.append,
    )
    matched = mon2.check_frames(loud_voice_frames)
    assert matched == "shut up"
    assert triggered == ["shut up"]
    assert cancelled2.is_set() is True
    assert fake_tts.stopped is True


def test_spoken_interrupt_cancels_tts_and_blocks_remaining_streamed_sentences() -> None:
    class _SlowVoice:
        def __init__(self) -> None:
            self.config = SimpleNamespace(sample_rate=22050)
            self.synthesized: list[str] = []

        def synthesize(self, text: str, syn_config=None, include_alignments: bool = False):
            self.synthesized.append(text)
            yield SimpleNamespace(
                sample_rate=22050,
                audio_int16_array=np.ones(22050, dtype=np.int16) * 400,
            )

    first_chunk_playing = threading.Event()

    class _SlowOutStream:
        def __init__(self, **kwargs) -> None:
            self.aborted = False

        def start(self) -> None:
            pass

        def write(self, data: np.ndarray) -> None:
            first_chunk_playing.set()
            if not self.aborted:
                time.sleep(0.03)

        def stop(self) -> None:
            pass

        def abort(self) -> None:
            self.aborted = True

        def close(self) -> None:
            pass

    def _streaming_llm(**kwargs):
        # Emit first sentence, wait briefly until playback triggers, then stream 2 more sentences
        yield {"message": {"role": "assistant", "content": "First sentence plays now."}, "done": False}
        first_chunk_playing.wait(timeout=1.5)
        time.sleep(0.12)
        yield {"message": {"role": "assistant", "content": " Second sentence should never speak."}, "done": False}
        yield {"message": {"role": "assistant", "content": " Third sentence should never speak."}, "done": False}
        yield {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 12, "eval_duration": 100_000_000}

    mock_client = MagicMock()
    mock_client.chat.side_effect = _streaming_llm

    settings = Settings(_env_file=None, DEFAULT_THINK=False, VOICE_INTERRUPT_ENABLED=True)
    brain = VayuBrain(settings=settings, client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.is_loaded = True
    fake_stt.transcribe.side_effect = [
        TranscriptionResult(text="tell me a long explanation", language="en", latency_ms=25.0, duration_sec=1.0),
        TranscriptionResult(text="chup ho ja", language="hi", latency_ms=18.0, duration_sec=0.7),
    ]

    voice = _SlowVoice()
    tts = PiperTTS(voice=voice, output_stream_factory=lambda **kw: _SlowOutStream(**kw))

    def _mock_monitor_factory(**kwargs):
        def _frames():
            first_chunk_playing.wait(timeout=1.5)
            for _ in range(14):
                yield _loud_frame(amp=22000)

        return SpokenInterruptMonitor(frame_source=_frames(), **kwargs)

    session = VoiceSession(
        agent=agent,
        settings=settings,
        stt=fake_stt,
        tts=tts,
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
        interrupt_monitor_factory=_mock_monitor_factory,
    )

    try:
        summary = session.process_audio(np.ones(1600, dtype=np.int16) * 2000)
        assert summary.interrupted is True
        assert voice.synthesized == ["First sentence plays now."]
        assert summary.sentences_spoken == 1
        assert tts.current_output_rms == 0.0
    finally:
        tts.shutdown()


def test_sentence_buffer_early_first_clause_and_trim_silence() -> None:
    buf = SentenceBuffer(early_first_chunk=True)
    # Short comma (<35 chars) must wait
    assert buf.feed("Sure, ") == []
    # Clause reaching >=35 chars ending at ", " emits first chunk immediately
    emitted = buf.feed("let me open your Downloads folder, and check for the installer")
    assert emitted == ["Sure, let me open your Downloads folder,"]
    # Second comma must NOT split early — waits for sentence end
    assert buf.feed(", right away, please") == []
    assert buf.feed(".") == ["and check for the installer, right away, please."]

    # Dead silence trimming + min_speech_sec click rejection
    trimmed = record_utterance(
        silence_duration_sec=0.65,
        pre_speech_ms=320,
        energy_threshold=450.0,
        adaptive=False,
        trim_silence=True,
        min_speech_sec=0.25,
        frame_source=(
            [_quiet_frame(15) for _ in range(8)]
            + [_loud_frame(5000) for _ in range(4)]
            + [_quiet_frame(15) for _ in range(12)]
        ),
    )
    # 1 leading pad + 4 speech + 1 trailing pad = 6 frames (instead of 17+)
    assert trimmed.size == 6 * FRAME_SAMPLES

    # Single-frame desk knock rejected
    click_only = record_utterance(
        silence_duration_sec=0.65,
        energy_threshold=450.0,
        adaptive=False,
        min_speech_sec=0.25,
        frame_source=[_loud_frame(8000)] + [_quiet_frame(10) for _ in range(10)],
    )
    assert click_only.size == 0
    assert match_interrupt_phrase("Bas kar bhai!") == "bas kar"
