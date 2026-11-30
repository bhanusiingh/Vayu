"""Real-time local voice loop bridging Wake-Word/PTT, STT, VayuAgent, SentenceBuffer, and Piper TTS."""

from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
from rich.console import Console

from vayu.config import Settings, get_settings
from vayu.core.agent import VayuAgent
from vayu.core.text_utils import SentenceBuffer, split_for_speech
from vayu.core.types import AgentEvent
from vayu.voice.audio import compute_rms, play_chime, record_utterance
from vayu.voice.stt import FasterWhisperSTT, TranscriptionResult
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import WakeWordDetector

_STANDBY_PHRASES = {
    "thanks vayu",
    "thank you vayu",
    "stop",
    "sleep",
    "go to sleep",
    "standby",
    "bye",
    "goodbye",
    "exit voice",
    "quit voice",
}
_AFFIRMATIVE_WORDS = {
    "yes",
    "yeah",
    "yep",
    "sure",
    "confirm",
    "ok",
    "okay",
    "haan",
    "ha",
    "approve",
}
_NEGATIVE_WORDS = {
    "no",
    "nope",
    "cancel",
    "nahi",
    "mat",
    "ruko",
    "stop",
    "abort",
    "deny",
}
_PUNCT_RE = re.compile(r"[^\w\s]")


def poll_windows_barge_in_key() -> str | None:
    """Non-blocking Windows console keypress reader returning 'esc', 'space', or None."""
    try:
        import msvcrt

        if not msvcrt.kbhit():
            return None
        ch = msvcrt.getwch()
        if ch == "\x1b":
            return "esc"
        if ch == " ":
            return "space"
        return None
    except Exception:
        return None


def _normalize_phrase(text: str) -> str:
    return " ".join(_PUNCT_RE.sub(" ", text.lower()).split())


def is_standby_phrase(text: str) -> bool:
    """Return True if transcribed speech requests returning to wake-word standby."""
    return _normalize_phrase(text) in _STANDBY_PHRASES


def parse_spoken_confirmation(
    text: str,
    *,
    strict_delete: bool = False,
) -> bool | None:
    """Interpret spoken confirmation; strict_delete requires unambiguous phrases."""
    norm = _normalize_phrase(text)
    if not norm:
        return False if strict_delete else None

    if strict_delete:
        if norm in (
            "yes confirm",
            "yes delete",
            "haan confirm",
            "haan delete",
            "confirm delete",
            "yes",
            "confirm",
        ):
            return True
        return False

    if norm in ("kar do", "theek hai", "haan kar do"):
        return True
    words = set(norm.split())
    has_yes = bool(words & _AFFIRMATIVE_WORDS)
    has_no = bool(words & _NEGATIVE_WORDS)
    if has_no and not has_yes:
        return False
    if has_yes and not has_no:
        return True
    return None


@dataclass
class VoiceTurnSummary:
    """Latency and state telemetry produced for a completed voice turn."""

    transcript: str
    response_text: str
    stt_ms: float = 0.0
    llm_ttft_ms: float = 0.0
    tts_synth_ms: float = 0.0
    tts_first_audio_ms: float = 0.0
    used_fast_path: bool = False
    fast_path_ms: float | None = None
    interrupted: bool = False
    requested_standby: bool = False
    sentences_spoken: int = 0


class VoiceSession:
    """Connects local STT, VayuAgent, SentenceBuffer, and streaming Piper TTS."""

    def __init__(
        self,
        agent: VayuAgent,
        *,
        settings: Settings | None = None,
        stt: FasterWhisperSTT | None = None,
        tts: PiperTTS | None = None,
        wakeword: WakeWordDetector | None = None,
        console: Console | None = None,
        record_fn: Callable[..., np.ndarray] | None = None,
        play_chime_fn: Callable[..., None] | None = None,
        key_poll_fn: Callable[[], str | None] | None = None,
        mic_barge_in_probe: Callable[[], float] | None = None,
    ) -> None:
        self.agent = agent
        self.settings = settings or get_settings()
        self.console = console or Console()

        self.stt = stt or FasterWhisperSTT(
            model_size=self.settings.STT_MODEL_SIZE,
            cpu_threads=self.settings.STT_CPU_THREADS,
        )
        self.tts = tts or PiperTTS(
            voice_name=self.settings.TTS_VOICE,
            speed=self.settings.TTS_SPEED,
            models_dir=self.settings.MODELS_DIR,
        )
        self.wakeword = wakeword or WakeWordDetector(
            custom_model_path=self.settings.WAKE_WORD_MODEL_PATH,
            threshold=self.settings.WAKE_WORD_THRESHOLD,
        )

        self.record_fn = record_fn or record_utterance
        self.play_chime_fn = play_chime_fn or play_chime
        self.key_poll_fn = key_poll_fn or poll_windows_barge_in_key
        self.mic_barge_in_probe = mic_barge_in_probe

    def start(self, *, load_wakeword: bool = True) -> None:
        """Warm up CPU STT, Piper TTS (including silent ONNX pass), and optional wake-word."""
        self.preload(load_wakeword=load_wakeword)

    def preload(self, *, load_wakeword: bool = True) -> None:
        """Warm up CPU voice models once so turns have minimal first-utterance lag."""
        with self.console.status(
            f"[cyan]Loading CPU STT (faster-whisper {self.settings.STT_MODEL_SIZE}, int8)...[/]"
        ):
            self.stt.preload()

        with self.console.status(
            f"[cyan]Loading CPU TTS (Piper {self.settings.TTS_VOICE})...[/]"
        ):
            tts_ok = self.tts.preload()

        if not tts_ok and self.tts.fallback_reason:
            self.console.print(f"[yellow]Warning:[/] {self.tts.fallback_reason}")

        if load_wakeword and self.settings.WAKE_WORD_ENABLED:
            with self.console.status("[cyan]Loading CPU wake-word detector (ONNX)...[/]"):
                self.wakeword.load()
            if self.wakeword.status_message:
                style = "yellow" if self.wakeword.degraded else "cyan"
                self.console.print(f"[{style}]{self.wakeword.status_message}[/]")

    def stream_agent_with_tts(
        self,
        events: Iterable[AgentEvent],
        *,
        render_text: bool = True,
    ) -> tuple[str, float, float | None, bool, float, float, int, bool]:
        """Bridge an `AgentEvent` stream into `SentenceBuffer` and `PiperTTS` in real time."""
        sentence_buf = SentenceBuffer()
        full_parts: list[str] = []
        sentences_queued = 0
        llm_ttft_ms = 0.0
        fast_path_ms: float | None = None
        used_fast_path = False

        turn_start = time.perf_counter()
        first_dispatch_at: float | None = None
        first_audio_at: float | None = None

        def _on_first_audio(ts: float) -> None:
            nonlocal first_audio_at
            if first_audio_at is None:
                first_audio_at = ts

        def _dispatch_sentence(sentence: str) -> None:
            nonlocal first_dispatch_at, sentences_queued
            if first_dispatch_at is None:
                first_dispatch_at = time.perf_counter()
            self.tts.speak_async(sentence)
            sentences_queued += 1

        self.tts.set_first_audio_callback(_on_first_audio)

        started_content = False
        started_thinking = False

        for event in events:
            if event.type == "vision_capture":
                if render_text:
                    self.console.print(f"[dim][VISION] {event.text}[/]", highlight=False)
            elif event.type == "fast_path":
                used_fast_path = True
                fast_path_ms = event.latency_ms
                if render_text:
                    ms = event.latency_ms or 0.0
                    self.console.print(
                        f"[dim][FAST] Fast-Path: {event.tool_name} ({ms:.1f}ms)[/]",
                        highlight=False,
                    )
            elif event.type == "thinking":
                if render_text:
                    if not started_thinking:
                        self.console.print("\n[dim italic]Thinking:[/]")
                        started_thinking = True
                    self.console.print(
                        event.text, end="", style="dim italic", markup=False, highlight=False
                    )
                    self.console.file.flush()
            elif event.type == "tool_start":
                if render_text and (started_thinking or started_content):
                    self.console.print()
                    started_thinking = False
                    started_content = False
            elif event.type == "tool_result" and event.tool_result is not None:
                if render_text:
                    res = event.tool_result
                    summary = " ".join((res.output or res.error or "").split())[:120]
                    color = "yellow" if res.cancelled else ("dim" if res.success else "red")
                    self.console.print(
                        f"[{color}][TOOL] {event.tool_name} -> {summary}[/]",
                        highlight=False,
                    )
            elif event.type == "content":
                full_parts.append(event.text)
                if render_text:
                    if not started_content:
                        prefix = "\n\n" if started_thinking else ""
                        self.console.print(f"{prefix}[bold cyan]Vayu>[/] ", end="")
                        started_content = True
                    self.console.print(event.text, end="", markup=False, highlight=False)
                    self.console.file.flush()

                for sentence in sentence_buf.feed(event.text):
                    _dispatch_sentence(sentence)
            elif event.type == "done":
                if event.metrics is not None:
                    llm_ttft_ms = event.metrics.ttft_ms
                if event.used_fast_path:
                    used_fast_path = True
                    fast_path_ms = event.latency_ms

        if render_text and (started_thinking or started_content):
            self.console.print()

        for tail in sentence_buf.flush():
            _dispatch_sentence(tail)

        full_text = "".join(full_parts)
        if sentences_queued == 0 and full_text.strip():
            fallback = split_for_speech(full_text)
            if fallback:
                _dispatch_sentence(fallback)

        interrupted = self._wait_for_playback_with_barge_in()
        tts_first_ms = (
            round(max(0.0, (first_audio_at - turn_start) * 1000.0), 2)
            if first_audio_at is not None
            else 0.0
        )
        tts_synth_ms = (
            round(max(0.0, (first_audio_at - first_dispatch_at) * 1000.0), 2)
            if (first_audio_at is not None and first_dispatch_at is not None)
            else 0.0
        )

        return (
            full_text,
            llm_ttft_ms,
            fast_path_ms,
            used_fast_path,
            tts_synth_ms,
            tts_first_ms,
            sentences_queued,
            interrupted,
        )

    def process_audio(
        self,
        audio_int16_16k: np.ndarray,
        *,
        think: bool | None = None,
    ) -> VoiceTurnSummary:
        """Transcribe recorded audio, execute VayuAgent, and stream sentences to TTS."""
        transcription: TranscriptionResult = self.stt.transcribe(audio_int16_16k)
        user_text = transcription.text.strip()
        if not user_text:
            return VoiceTurnSummary(
                transcript="",
                response_text="",
                stt_ms=transcription.latency_ms,
            )

        self.console.print(f"\n[bold green]You (voice)>[/] {user_text}")
        if is_standby_phrase(user_text):
            self.play_chime_fn("done")
            return VoiceTurnSummary(
                transcript=user_text,
                response_text="",
                stt_ms=transcription.latency_ms,
                requested_standby=True,
            )

        events = self.agent.run_turn(
            user_text=user_text,
            think=think,
            confirm_callback=self.confirm_via_voice,
        )
        (
            response_text,
            llm_ttft_ms,
            fast_path_ms,
            used_fast_path,
            tts_synth_ms,
            tts_first_ms,
            sentences_spoken,
            interrupted,
        ) = self.stream_agent_with_tts(events, render_text=True)

        summary = VoiceTurnSummary(
            transcript=user_text,
            response_text=response_text,
            stt_ms=transcription.latency_ms,
            llm_ttft_ms=llm_ttft_ms,
            tts_synth_ms=tts_synth_ms,
            tts_first_audio_ms=tts_first_ms,
            used_fast_path=used_fast_path,
            fast_path_ms=fast_path_ms,
            interrupted=interrupted,
            sentences_spoken=sentences_spoken,
        )
        self._print_voice_metrics(summary)
        return summary

    def confirm_via_voice(self, tool_name: str, tool_args: dict[str, Any]) -> bool:
        """Speak confirmation prompt for dangerous tools and listen for spoken yes/no."""
        is_delete = tool_name == "delete_path"
        if is_delete:
            from vayu.tools.filesystem import precheck_delete_path

            raw_target = str(tool_args.get("path", ""))
            ok, resolved, reason = precheck_delete_path(raw_target)
            if not ok or resolved is None:
                self.console.print(f"[red][Blocked][/] {reason}")
                return False
            parent_label = resolved.parent.name or str(resolved.parent)
            prompt_text = (
                f"Hold on. Should I move {resolved.name} inside {parent_label} "
                "to the Recycle Bin? Say 'yes confirm' to proceed, or 'no' to cancel."
            )
        else:
            target = tool_args.get("path") or tool_args.get("file_path") or tool_args
            prompt_text = f"Please confirm: should I run {tool_name} on {target}? Say yes or no."

        self.tts.wait_until_done(timeout=5.0)
        self.console.print(f"[yellow][Voice Confirm][/] {prompt_text}")
        self.tts.speak_async(prompt_text)
        self._wait_for_playback_with_barge_in()

        audio = self.record_fn(
            silence_duration_sec=0.8,
            max_record_sec=5.0,
            wait_for_speech_timeout_sec=6.0,
        )
        if audio.size > 0:
            res = self.stt.transcribe(audio)
            self.console.print(f"[dim]Heard confirmation: {res.text!r}[/]")
            parsed = parse_spoken_confirmation(res.text, strict_delete=is_delete)
            if parsed is not None:
                return parsed
            if is_delete:
                return False

        # Safe fallback to keyboard for non-delete or empty mic when running interactively
        if not is_delete and sys.stdin is not None and sys.stdin.isatty():
            try:
                ans = self.console.input("[yellow]Confirm [y/N]: [/]")
                return ans.strip().lower() in ("y", "yes")
            except (EOFError, KeyboardInterrupt):
                return False
        return False

    def run_hands_free(self, *, stop_event: threading.Event | None = None) -> None:
        """Run Wake-Word standby -> active follow-up conversation loop."""
        self.start(load_wakeword=True)
        if not self.settings.WAKE_WORD_ENABLED or self.wakeword.degraded:
            self.console.print(
                "[yellow]Switching to Push-to-Talk mode since wake word is disabled/degraded.[/]"
            )
            self.run_push_to_talk(stop_event=stop_event)
            return

        self.console.print(
            "[cyan]Hands-free voice mode active.[/] Say wake word to start, "
            "or press Esc/Space during playback to interrupt (Ctrl+C to exit)."
        )

        while stop_event is None or not stop_event.is_set():
            try:
                self.console.print(
                    f"\n[dim]Listening for wake word ({self.wakeword.active_model_name})...[/]"
                )
                detected = self.wakeword.wait_for_wake_word(stop_event=stop_event)
                if detected is None:
                    break

                self.play_chime_fn("wake")
                self.console.print(f"[bold cyan]Wake word detected ({detected}) — listening...[/]")

                # Active follow-up conversation window
                first_turn = True
                while stop_event is None or not stop_event.is_set():
                    wait_sec = 5.0 if first_turn else self.settings.VOICE_FOLLOWUP_SECONDS
                    audio = self.record_fn(
                        silence_duration_sec=1.1,
                        max_record_sec=15.0,
                        wait_for_speech_timeout_sec=wait_sec,
                        stop_event=stop_event,
                    )
                    first_turn = False

                    if audio.size == 0:
                        self.console.print("[dim]Follow-up timeout — returning to wake-word standby.[/]")
                        break

                    summary = self.process_audio(audio)
                    if summary.requested_standby:
                        self.console.print("[dim]Standing by for wake word.[/]")
                        break
                    if not summary.transcript:
                        self.console.print("[dim]Didn't catch speech — still listening briefly...[/]")
                    elif self.settings.VOICE_FOLLOWUP_SECONDS <= 0:
                        break
            except KeyboardInterrupt:
                self.tts.stop()
                self.console.print("\n[dim]Exiting hands-free voice mode.[/]")
                break

    def run_push_to_talk(self, *, stop_event: threading.Event | None = None) -> None:
        """Run interactive Push-to-Talk voice loop (`Enter` to speak, `q` to quit)."""
        self.start(load_wakeword=False)
        self.console.print(
            "[cyan]Push-to-Talk voice mode active.[/] "
            "Press [bold]Enter[/] to speak, [bold]Esc/Space[/] during reply to barge-in, or [bold]q[/] to exit."
        )

        while stop_event is None or not stop_event.is_set():
            try:
                cmd = self.console.input("\n[bold green][PTT] Press Enter to speak (q=back): [/]")
            except (EOFError, KeyboardInterrupt):
                self.tts.stop()
                break

            if cmd.strip().lower() in ("q", "quit", "exit", "/exit"):
                self.tts.stop()
                break

            self.play_chime_fn("wake")
            self.console.print("[dim]Listening... speak now (auto-stops on silence).[/]")
            try:
                audio = self.record_fn(
                    silence_duration_sec=1.1,
                    max_record_sec=15.0,
                    wait_for_speech_timeout_sec=8.0,
                    stop_event=stop_event,
                )
            except KeyboardInterrupt:
                self.console.print("[yellow]Recording cancelled.[/]")
                continue

            if audio.size == 0:
                self.console.print("[dim]No speech detected.[/]")
                continue

            summary = self.process_audio(audio)
            if summary.requested_standby:
                self.console.print("[dim]Exiting Push-to-Talk mode.[/]")
                break

    def _wait_for_playback_with_barge_in(self) -> bool:
        """Wait for Piper playback to complete while supporting Esc/Space & optional mic barge-in."""
        if not self.tts.available:
            return False

        mic_stream = None
        if self.settings.VOICE_MIC_BARGE_IN and self.mic_barge_in_probe is None:
            try:
                import sounddevice as sd

                mic_stream = sd.InputStream(
                    samplerate=16000,
                    channels=1,
                    dtype="int16",
                    blocksize=1280,
                )
                mic_stream.start()
            except Exception:
                mic_stream = None

        consecutive_loud = 0
        try:
            while self.tts.is_speaking:
                key = self.key_poll_fn()
                if key in ("esc", "space"):
                    self.tts.stop()
                    self.console.print("[dim][Interrupted playback][/]")
                    return True

                if self.settings.VOICE_MIC_BARGE_IN:
                    rms = 0.0
                    if self.mic_barge_in_probe is not None:
                        rms = self.mic_barge_in_probe()
                    elif mic_stream is not None and mic_stream.read_available >= 1280:
                        data, _ = mic_stream.read(1280)
                        rms = compute_rms(data[:, 0])
                    if rms >= 1200.0:
                        consecutive_loud += 1
                        if consecutive_loud >= 2:
                            self.tts.stop()
                            self.console.print("[dim][Voice barge-in interrupted playback][/]")
                            return True
                    else:
                        consecutive_loud = 0

                if self.tts.wait_until_done(timeout=0.03):
                    break
        finally:
            if mic_stream is not None:
                try:
                    mic_stream.stop()
                    mic_stream.close()
                except Exception:
                    pass

        return False

    def _print_voice_metrics(self, summary: VoiceTurnSummary) -> None:
        if summary.used_fast_path:
            fp_ms = summary.fast_path_ms or 0.0
            self.console.print(
                f"[dim]STT: {summary.stt_ms:.0f}ms | Fast-Path: {fp_ms:.1f}ms | "
                f"TTS Synth: {summary.tts_synth_ms:.0f}ms (First Audio: {summary.tts_first_audio_ms:.0f}ms)[/]"
            )
        else:
            self.console.print(
                f"[dim]STT: {summary.stt_ms:.0f}ms | LLM TTFT: {summary.llm_ttft_ms:.0f}ms | "
                f"TTS Synth: {summary.tts_synth_ms:.0f}ms (First Audio: {summary.tts_first_audio_ms:.0f}ms)[/]"
            )
