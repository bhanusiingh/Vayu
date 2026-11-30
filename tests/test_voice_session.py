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
from vayu.voice.stt import FasterWhisperSTT, TranscriptionResult, normalize_transcript
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import VayuKeywordWakeDetector, WakeWordDetector, extract_wake_command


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


def test_voice_session_default_uses_vayu_keyword_wakeword_and_openwakeword_override() -> None:
    mock_client = MagicMock()
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())
    fake_stt = MagicMock(spec=FasterWhisperSTT)
    tts = PiperTTS(voice=_FakeVoice(), output_stream_factory=lambda **kw: _DummyStream(**kw))
    try:
        s1 = VoiceSession(
            agent=agent,
            settings=_make_settings(WAKE_WORD_MODEL_PATH="nonexistent/vayu.onnx"),
            stt=fake_stt,
            tts=tts,
        )
        assert isinstance(s1.wakeword, VayuKeywordWakeDetector)
        assert s1.wakeword.active_model_name == "vayu"

        s2 = VoiceSession(
            agent=agent,
            settings=_make_settings(WAKE_WORD_ENGINE="openwakeword"),
            stt=fake_stt,
            tts=tts,
        )
        assert isinstance(s2.wakeword, WakeWordDetector)
    finally:
        tts.shutdown()


def test_vayu_wake_command_extraction_and_transcript_normalization() -> None:
    assert extract_wake_command("Hey Vayu") == ("hey vayu", "")
    assert extract_wake_command("Vayu, open YouTube") == ("vayu", "open YouTube")
    assert extract_wake_command("Wayu open downloads") == ("vayu", "open downloads")
    assert extract_wake_command("open chrome") == (None, "")

    assert normalize_transcript("open what's app in braille") == "open WhatsApp in brave"
    assert normalize_transcript("close braille tab") == "close brave tab"

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.return_value = TranscriptionResult(
        text="Vayu, what time is it", language="en", latency_ms=25.0, duration_sec=0.9
    )
    detector = VayuKeywordWakeDetector(fake_stt, cooldown_sec=2.0)
    assert detector.process_utterance_audio(_dummy_audio()) == ("vayu", "what time is it")
    # Enforces cooldown immediately after trigger
    assert detector.process_utterance_audio(_dummy_audio()) is None


def test_voice_session_hands_free_executes_one_breath_inline_command() -> None:
    stop_event = threading.Event()
    mock_client = MagicMock()
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry(), fast_path=FastPathRouter())

    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_voice = _FakeVoice()
    tts = PiperTTS(voice=fake_voice, output_stream_factory=lambda **kw: _DummyStream(**kw))

    fake_wake = MagicMock()
    fake_wake.degraded = False
    fake_wake.active_model_name = "vayu"
    fake_wake.status_message = "Wake word active: 'Vayu'"

    def _wake_once(*, stop_event=None):
        if fake_wake.wait_for_wake_word.call_count == 1:
            return ("vayu", "what time is it")
        stop_event.set()
        return None

    fake_wake.wait_for_wake_word.side_effect = _wake_once

    record_calls = 0

    def _never_reprompt_record(**kwargs):
        nonlocal record_calls
        record_calls += 1
        return np.zeros(0, dtype=np.int16)

    session = VoiceSession(
        agent=agent,
        settings=_make_settings(VOICE_FOLLOWUP_SECONDS=0.0),
        stt=fake_stt,
        tts=tts,
        wakeword=fake_wake,
        record_fn=_never_reprompt_record,
        play_chime_fn=lambda *a, **kw: None,
        key_poll_fn=lambda: None,
    )

    try:
        session.run_hands_free(stop_event=stop_event)
        assert record_calls == 0
        assert len(fake_voice.spoken) >= 1
        mock_client.chat.assert_not_called()
    finally:
        tts.shutdown()


@pytest.mark.parametrize(
    ("spoken_reply", "expected_sent"),
    [
        ("yes confirm", True),
        ("yes maybe", False),
        ("", False),
    ],
)
def test_voice_session_whatsapp_spoken_confirmation(
    spoken_reply: str,
    expected_sent: bool,
) -> None:
    sent_calls: list[tuple[str, str]] = []
    registry = build_default_registry()
    registry.register(
        name="send_whatsapp_message",
        description="Mock WhatsApp confirm test",
        parameters={
            "type": "object",
            "properties": {
                "contact": {"type": "string"},
                "message": {"type": "string"},
                "send": {"type": "boolean"},
            },
            "required": ["contact", "message"],
        },
        handler=lambda contact, message, send=True: (
            sent_calls.append((contact, message)) or f"Sent WhatsApp message to '{contact}': {message}"
        ),
        requires_confirmation=True,
    )

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "send_whatsapp_message",
                                    "arguments": {"contact": "Mom", "message": "I reached home"},
                                }
                            }
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 5, "eval_duration": 50_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "Handled."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2, "eval_duration": 20_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=registry)
    fake_stt = MagicMock(spec=FasterWhisperSTT)
    fake_stt.transcribe.side_effect = [
        TranscriptionResult(text="send whatsapp message to Mom saying I reached home", language="en", latency_ms=30.0, duration_sec=1.0),
        TranscriptionResult(text=spoken_reply, language="en", latency_ms=20.0, duration_sec=0.6),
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
        assert any("Mom" in s and "I reached home" in s for s in fake_voice.spoken)
        if expected_sent:
            assert sent_calls == [("Mom", "I reached home")]
        else:
            assert sent_calls == []
    finally:
        tts.shutdown()


@pytest.mark.parametrize("exc_cls", [KeyboardInterrupt, EOFError])
def test_cli_main_exits_cleanly_on_interrupt_or_eof(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    exc_cls: type[BaseException],
) -> None:
    import vayu.__main__ as cli_main
    from vayu.core.diagnostics import GpuResidencyStatus

    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "cli_interrupt_test.db"))
    monkeypatch.setattr(
        cli_main.diagnostics,
        "check_ollama_health",
        lambda host, model: SimpleNamespace(reachable=True, model_present=True, error=None),
    )
    monkeypatch.setattr(
        cli_main.VayuBrain,
        "warmup",
        lambda self: GpuResidencyStatus(
            model="qwen3.5:4b",
            loaded=True,
            size_bytes=3_000_000_000,
            size_vram_bytes=3_000_000_000,
            vram_percent=100.0,
        ),
    )
    monkeypatch.setattr(
        cli_main.Console,
        "input",
        lambda self, prompt="": (_ for _ in ()).throw(exc_cls()),
    )

    assert cli_main.main([]) == 0
