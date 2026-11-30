"""End-to-end mocked tests for `VoiceSession` (STT -> Fast-Path/Agent -> streaming TTS -> Barge-in -> Confirm)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.fast_path import FastPathRouter
from vayu.tools import build_default_registry
from vayu.voice.session import VoiceSession, is_standby_phrase, parse_spoken_confirmation
from vayu.voice.stt import FasterWhisperSTT, TranscriptionResult
from vayu.voice.tts import PiperTTS


class _FakeVoice:
    def __init__(self) -> None:
        self.config = SimpleNamespace(sample_rate=22050)
        self.spoken: list[str] = []

    def synthesize(self, text: str, syn_config=None, include_alignments: bool = False):
        self.spoken.append(text)
        yield SimpleNamespace(
            sample_rate=22050,
            audio_int16_array=np.ones(2205, dtype=np.int16) * 200,
        )


class _DummyStream:
    def __init__(self, delay: float = 0.0, **kwargs) -> None:
        self.delay = delay
        self.aborted = False

    def start(self) -> None:
        pass

    def write(self, data: np.ndarray) -> None:
        if self.delay > 0 and not self.aborted:
            time.sleep(self.delay)

    def stop(self) -> None:
        pass

    def abort(self) -> None:
        self.aborted = True

    def close(self) -> None:
        pass


def _make_settings(**overrides) -> Settings:
    defaults = {
        "OLLAMA_HOST": "http://127.0.0.1:11434",
        "MODEL_NAME": "qwen3.5:4b",
        "NUM_CTX": 16384,
        "KEEP_ALIVE": "-1",
        "DEFAULT_THINK": False,
        "MAX_HISTORY_TURNS": 16,
        "TEMPERATURE": 0.4,
        "VOICE_FOLLOWUP_SECONDS": 10.0,
        "VOICE_MIC_BARGE_IN": False,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def _dummy_audio() -> np.ndarray:
    return np.ones(1600, dtype=np.int16) * 1000


def test_voice_session_fast_path_flow() -> None:
    mock_client = MagicMock()
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry(), fast_path=FastPathRouter())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="what time is it", language="en", latency_ms=42.0, duration_sec=0.8
    )

    fake_voice = _FakeVoice()
    tts = PiperTTS(voice=fake_voice, output_stream_factory=lambda **kw: _DummyStream(**kw))
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        summary = session.process_audio(_dummy_audio())
        assert summary.used_fast_path is True
        assert summary.stt_ms == 42.0
        assert summary.fast_path_ms is not None and summary.fast_path_ms < 50.0
        assert len(fake_voice.spoken) == 1
        assert summary.tts_first_audio_ms > 0.0
        mock_client.chat.assert_not_called()
    finally:
        tts.shutdown()


def test_voice_session_streams_first_sentence_early_and_skips_code_blocks() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "content": "Binary search splits "}, "done": False},
            {"message": {"role": "assistant", "content": "the array in half.\n"}, "done": False},
            {"message": {"role": "assistant", "content": "```cpp\nint f() { return 0; }\n```\n"}, "done": False},
            {"message": {"role": "assistant", "content": "It runs in O(log n) time."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 20, "eval_duration": 200_000_000},
        ]
    )

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="explain binary search in cpp", language="en", latency_ms=55.0, duration_sec=1.5
    )

    fake_voice = _FakeVoice()
    tts = PiperTTS(voice=fake_voice, output_stream_factory=lambda **kw: _DummyStream(**kw))
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        summary = session.process_audio(_dummy_audio())
        assert summary.used_fast_path is False
        assert summary.sentences_spoken == 2
        assert fake_voice.spoken == [
            "Binary search splits the array in half.",
            "It runs in O(log n) time.",
        ]
    finally:
        tts.shutdown()


@pytest.mark.parametrize(
    ("spoken_reply", "expected_deleted"),
    [
        ("yes confirm", True),
        ("yes maybe i think", False),
        ("nahi cancel", False),
        ("", False),
    ],
)
def test_voice_session_spoken_confirmation_for_delete_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spoken_reply: str,
    expected_deleted: bool,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = tmp_path / "Desktop" / "old.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("bye", encoding="utf-8")

    trash_mock = MagicMock()
    monkeypatch.setattr("vayu.tools.filesystem.send2trash", trash_mock)

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "delete_path", "arguments": {"path": "desktop/old.txt"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "Done."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2, "eval_duration": 20_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.side_effect = [
        TranscriptionResult(text="delete desktop/old.txt", language="en", latency_ms=40.0, duration_sec=1.0),
        TranscriptionResult(text=spoken_reply, language="en", latency_ms=25.0, duration_sec=0.6),
    ]

    fake_voice = _FakeVoice()
    tts = PiperTTS(voice=fake_voice, output_stream_factory=lambda **kw: _DummyStream(**kw))
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        record_fn=lambda **kw: _dummy_audio(),
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        session.process_audio(_dummy_audio())
        assert any("move old.txt inside Desktop to the Recycle Bin" in s for s in fake_voice.spoken)
        if expected_deleted:
            trash_mock.assert_called_once_with(str(target.resolve()))
        else:
            trash_mock.assert_not_called()
    finally:
        tts.shutdown()


def test_voice_session_never_prompts_for_blocked_system_delete() -> None:
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "delete_path", "arguments": {"path": r"C:\Windows\notepad.exe"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "That path is protected."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="delete C Windows notepad exe", language="en", latency_ms=35.0, duration_sec=1.0
    )

    fake_voice = _FakeVoice()
    tts = PiperTTS(voice=fake_voice, output_stream_factory=lambda **kw: _DummyStream(**kw))
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        record_fn=lambda **kw: _dummy_audio(),
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        summary = session.process_audio(_dummy_audio())
        assert not any("Recycle Bin" in s for s in fake_voice.spoken)
        assert summary.response_text == "That path is protected."
    finally:
        tts.shutdown()


def test_voice_session_keypress_barge_in_stops_playback() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "content": "First long sentence to interrupt."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 5, "eval_duration": 50_000_000},
        ]
    )
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="tell me a story", language="en", latency_ms=30.0, duration_sec=1.0
    )

    # Make output stream slow enough that key_poll_fn triggers barge-in
    class _SlowFakeVoice(_FakeVoice):
        def synthesize(self, text: str, syn_config=None, include_alignments: bool = False):
            self.spoken.append(text)
            yield SimpleNamespace(
                sample_rate=22050,
                audio_int16_array=np.ones(22050, dtype=np.int16) * 200,
            )

    tts = PiperTTS(
        voice=_SlowFakeVoice(),
        output_stream_factory=lambda **kw: _DummyStream(delay=0.05, **kw),
    )
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: "space",
    )

    try:
        summary = session.process_audio(_dummy_audio())
        assert summary.interrupted is True
    finally:
        tts.shutdown()


def test_voice_session_hands_free_exits_followup_on_sleep_phrase() -> None:
    stop_event = threading.Event()
    mock_client = MagicMock()
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="thanks vayu", language="en", latency_ms=20.0, duration_sec=0.5
    )

    fake_wake = MagicMock()
    fake_wake.degraded = False
    fake_wake.active_model_name = "hey_jarvis"
    fake_wake.status_message = "Wake word active"

    def _wake_once(*, stop_event=None):
        if fake_wake.wait_for_wake_word.call_count == 1:
            return "hey_jarvis"
        stop_event.set()
        return None

    fake_wake.wait_for_wake_word.side_effect = _wake_once

    tts = PiperTTS(voice=_FakeVoice(), output_stream_factory=lambda **kw: _DummyStream(**kw))
    session = VoiceSession(
        agent=agent,
        settings=_make_settings(),
        stt=fake_stt,
        tts=tts,
        wakeword=fake_wake,
        record_fn=lambda **kw: _dummy_audio(),
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        session.run_hands_free(stop_event=stop_event)
        assert fake_wake.wait_for_wake_word.call_count == 2
        assert is_standby_phrase("Sleep.") is True
        assert parse_spoken_confirmation("Haan kar do") is True
        assert parse_spoken_confirmation("Nahi cancel") is False
    finally:
        tts.shutdown()
