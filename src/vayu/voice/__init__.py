"""CPU-only local voice pipeline: audio capture, STT, Piper TTS, wake word, and session loop."""

from vayu.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    AudioDeviceInfo,
    compute_normalized_rms,
    compute_rms,
    generate_chime_pcm,
    list_audio_devices,
    play_chime,
    record_utterance,
    resample_linear,
)
from vayu.voice.interrupt import (
    SpokenInterruptMonitor,
    is_interrupt_command,
    match_interrupt_phrase,
    parse_interrupt_phrases,
)
from vayu.voice.session import (
    VoiceSession,
    VoiceTurnSummary,
    is_standby_phrase,
    parse_spoken_confirmation,
    poll_windows_barge_in_key,
)
from vayu.voice.stt import FasterWhisperSTT, TranscriptionResult, normalize_transcript
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import (
    VayuKeywordWakeDetector,
    WakeWordDetector,
    extract_wake_command,
    parse_wake_phrases,
)

__all__ = [
    "AudioDeviceInfo",
    "FRAME_SAMPLES",
    "FasterWhisperSTT",
    "PiperTTS",
    "SAMPLE_RATE",
    "SpokenInterruptMonitor",
    "TranscriptionResult",
    "VayuKeywordWakeDetector",
    "VoiceSession",
    "VoiceTurnSummary",
    "WakeWordDetector",
    "compute_normalized_rms",
    "compute_rms",
    "extract_wake_command",
    "generate_chime_pcm",
    "is_interrupt_command",
    "is_standby_phrase",
    "list_audio_devices",
    "match_interrupt_phrase",
    "normalize_transcript",
    "parse_interrupt_phrases",
    "parse_spoken_confirmation",
    "parse_wake_phrases",
    "play_chime",
    "poll_windows_barge_in_key",
    "record_utterance",
    "resample_linear",
]
