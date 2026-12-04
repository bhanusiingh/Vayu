"""Non-blocking Qt worker bridge coordinating VayuAgent, Vision, Voice, and Memory for the HUD."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Signal

from vayu.config import Settings, get_settings
from vayu.core import diagnostics
from vayu.core.agent import VayuAgent, VisionRequestMode
from vayu.core.brain import VayuBrain
from vayu.core.diagnostics import GpuResidencyStatus
from vayu.core.fast_path import FastPathRouter
from vayu.core.text_utils import SentenceBuffer, split_for_speech
from vayu.memory.store import MemoryStore
from vayu.tools import ToolRegistry, build_default_registry
from vayu.tools.active_input import set_click_to_write_notifier
from vayu.tools.cursor_control import (
    cancel_cursor_actions,
    get_default_cursor_controller,
    set_cursor_mode as apply_cursor_mode,
    set_cursor_notifiers,
)
from vayu.voice.audio import DEFAULT_MIN_SPEECH_SEC, DEFAULT_SILENCE_SEC, play_chime, record_utterance
from vayu.voice.interrupt import SpokenInterruptMonitor
from vayu.voice.stt import FasterWhisperSTT
from vayu.voice.tts import PiperTTS
from vayu.voice.wakeword import VayuKeywordWakeDetector


@dataclass
class _PendingConfirmation:
    event: threading.Event
    allowed: bool = False


class VayuUIController(QObject):
    """Thread-safe controller bridging `VayuAgent`, voice I/O, and Qt signals without blocking GUI."""

    warmup_completed = Signal(object, str)  # (GpuResidencyStatus | None, error_message)
    vram_updated = Signal(object)  # GpuResidencyStatus
    state_changed = Signal(str)  # ready | listening | thinking | tool | speaking | confirm | error
    user_submitted = Signal(str)
    thinking_delta = Signal(str)
    stream_delta = Signal(str)
    tool_event = Signal(str, str, bool, bool)  # tool_name, summary, is_fast_path, success
    vision_event = Signal(str, str)  # source, summary
    turn_finished = Signal(dict)
    confirmation_requested = Signal(str, str, str, bool)  # req_id, title, details, is_destructive
    hide_for_capture_requested = Signal()
    restore_after_capture_requested = Signal()
    speech_state_changed = Signal(bool)
    hands_free_changed = Signal(bool)
    history_cleared = Signal()
    status_note = Signal(str)
    click_to_write_status = Signal(str, bool)
    cursor_mode_changed = Signal(str)  # virtual | real
    cursor_overlay_event = Signal(str, int, int, bool)  # kind, x, y, visible
    error_occurred = Signal(str)

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        brain: VayuBrain | None = None,
        registry: ToolRegistry | None = None,
        agent: VayuAgent | None = None,
        memory_store: MemoryStore | None = None,
        stt: FasterWhisperSTT | None = None,
        tts: PiperTTS | None = None,
        record_fn: Callable[..., Any] | None = None,
        play_chime_fn: Callable[..., None] | None = None,
        check_health_fn: Callable[[str, str], Any] | None = None,
        check_vram_fn: Callable[[str, str], GpuResidencyStatus] | None = None,
        ensure_ollama_fn: Callable[[str], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings or get_settings()
        self._memory_store = memory_store
        if self._memory_store is None and agent is None and self.settings.MEMORY_ENABLED:
            self._memory_store = MemoryStore(self.settings.MEMORY_DB_PATH)

        self.brain = brain or VayuBrain(settings=self.settings)
        self.registry = registry or build_default_registry(
            self.settings,
            memory_store=self._memory_store,
        )
        self.agent = agent or VayuAgent(
            brain=self.brain,
            registry=self.registry,
            fast_path=FastPathRouter(),
            memory_store=self._memory_store,
        )

        self._stt = stt
        self._tts = tts
        self._record_fn = record_fn or record_utterance
        self._raw_play_chime_fn = play_chime_fn or play_chime
        self._play_chime_fn = self._play_chime_respecting_stealth
        self._check_health_fn = check_health_fn or diagnostics.check_ollama_health
        self._check_vram_fn = check_vram_fn or diagnostics.check_gpu_residency
        self._ensure_ollama_fn = ensure_ollama_fn or (
            diagnostics.ensure_ollama_running
            if check_health_fn is None
            else (lambda _h: False)
        )

        self.silent_stealth: bool = bool(getattr(self.settings, "HUD_SILENT_STEALTH", False))
        self.speak_replies: bool = (
            False if self.silent_stealth else bool(self.settings.HUD_SPEAK_REPLIES)
        )
        self.hud_visible: bool = not bool(self.settings.HUD_START_MINIMIZED)
        self.stealth_verified: bool = False

        self._turn_lock = threading.Lock()
        self._confirm_lock = threading.Lock()
        self._pending_confirms: dict[str, _PendingConfirmation] = {}
        self._confirm_seq = 0
        self._speech_cancelled = threading.Event()
        self._voice_abort_event = threading.Event()
        self._shutdown_event = threading.Event()

        self._hands_free_stop = threading.Event()
        self._hands_free_thread: threading.Thread | None = None
        self._capture_hide_ack = threading.Event()
        self._voice_lock = threading.Lock()
        self._cursor_mode = str(getattr(self.settings, "CURSOR_MODE", "virtual")).strip().lower()
        set_click_to_write_notifier(self._on_click_to_write_status)
        set_cursor_notifiers(
            mode_cb=self._on_cursor_mode_changed,
            overlay_cb=self._on_cursor_overlay_event,
        )

    @property
    def is_hands_free_active(self) -> bool:
        return self._hands_free_thread is not None and self._hands_free_thread.is_alive()

    @property
    def cursor_mode(self) -> str:
        return self._cursor_mode

    def _on_cursor_mode_changed(self, mode: str) -> None:
        self._cursor_mode = str(mode)
        self.cursor_mode_changed.emit(self._cursor_mode)

    def _on_cursor_overlay_event(self, kind: str, x: int, y: int, visible: bool) -> None:
        self.cursor_overlay_event.emit(str(kind), int(x), int(y), bool(visible))

    def set_cursor_mode(self, mode: str) -> str:
        """Switch cursor mode cleanly between `'virtual'` and `'real'`."""
        msg = apply_cursor_mode(mode)
        self._cursor_mode = get_default_cursor_controller().mode
        return msg

    def toggle_cursor_mode(self) -> str:
        """Toggle between `'virtual'` (Vayu stealth overlay) and `'real'` hardware cursor."""
        return self.set_cursor_mode("real" if self._cursor_mode == "virtual" else "virtual")

    def abort_cursor(self) -> None:
        """Immediately cancel active cursor glides and hide the virtual pointer overlay."""
        cancel_cursor_actions()

    @property
    def is_silent_stealth(self) -> bool:
        return bool(self.silent_stealth or getattr(self.settings, "HUD_SILENT_STEALTH", False))

    @property
    def memory_store(self) -> MemoryStore | None:
        return self._memory_store

    def _play_chime_respecting_stealth(self, kind: str) -> None:
        if self.is_silent_stealth:
            return
        self._raw_play_chime_fn(kind)

    def set_hud_visible(self, visible: bool) -> None:
        self.hud_visible = bool(visible)

    def set_stealth_verified(self, verified: bool) -> None:
        self.stealth_verified = bool(verified)

    def acknowledge_hidden_for_capture(self) -> None:
        """Called by HUD after briefly hiding itself prior to screen capture."""
        self._capture_hide_ack.set()

    def set_speak_replies(self, enabled: bool) -> None:
        self.speak_replies = False if self.is_silent_stealth else bool(enabled)

    def _on_click_to_write_status(self, message: str, active: bool) -> None:
        self.click_to_write_status.emit(message, bool(active))
        if active:
            self.state_changed.emit("tool")
            if self.speak_replies and not self.is_silent_stealth:
                try:
                    _stt, tts = self._ensure_voice_engines(load_tts=True)
                    if tts.available:
                        tts.speak_async("Click where you want me to write.")
                except Exception:
                    pass

    def warmup_async(self) -> None:
        """Ensure Ollama is running and pin `qwen3.5:4b` in VRAM without blocking Qt startup."""

        def _worker() -> None:
            try:
                health = self._check_health_fn(
                    self.settings.OLLAMA_HOST,
                    self.settings.MODEL_NAME,
                )
                if not health.reachable:
                    self.status_note.emit("Starting Ollama service...")
                    if self._ensure_ollama_fn(self.settings.OLLAMA_HOST):
                        health = self._check_health_fn(
                            self.settings.OLLAMA_HOST,
                            self.settings.MODEL_NAME,
                        )
                if not health.reachable:
                    self.state_changed.emit("error")
                    self.warmup_completed.emit(None, f"Ollama Offline ({health.error})")
                    return
                if not health.model_present:
                    self.state_changed.emit("error")
                    self.warmup_completed.emit(None, f"Model unavailable: {health.error}")
                    return
                residency = self.brain.warmup()
                self.state_changed.emit("ready")
                self.vram_updated.emit(residency)
                self.warmup_completed.emit(residency, "")
            except Exception as exc:
                self.state_changed.emit("error")
                self.warmup_completed.emit(None, str(exc))

        threading.Thread(target=_worker, name="vayu-hud-warmup", daemon=True).start()

    def refresh_vram_async(self) -> None:
        """Query Ollama `/api/ps` in the background and emit `vram_updated`."""

        def _worker() -> None:
            try:
                status = self._check_vram_fn(
                    self.settings.OLLAMA_HOST,
                    self.settings.MODEL_NAME,
                )
                self.vram_updated.emit(status)
            except Exception as exc:
                self.error_occurred.emit(f"VRAM check failed: {exc}")

        threading.Thread(target=_worker, name="vayu-hud-vram", daemon=True).start()

    def submit_prompt_async(
        self,
        user_text: str,
        *,
        think: bool = False,
        vision_mode: VisionRequestMode | None = None,
        speak: bool | None = None,
        voice_mode: bool = False,
        vision_scope_override: str | None = None,
        fresh_vision_turn: bool = False,
    ) -> None:
        """Execute a prompt turn on a background worker thread."""
        cleaned = user_text.strip()
        if not cleaned and vision_mode is None:
            return

        # Support inline `/deep` prefix cleanly inside HUD input as well
        effective_think = think
        effective_vision = vision_mode
        if cleaned.lower().startswith("/deep "):
            effective_think = True
            cleaned = cleaned[6:].strip()
        elif cleaned.lower() == "/screen-hd":
            effective_vision = "screen_hd"
            cleaned = "Describe what is on my screen in detail and help if you see an error."
        elif cleaned.lower().startswith("/screen-hd "):
            effective_vision = "screen_hd"
            cleaned = cleaned[11:].strip()
        elif cleaned.lower() == "/screen":
            effective_vision = "screen"
            cleaned = "Describe what is on my screen and help if you see an error."
        elif cleaned.lower().startswith("/screen "):
            effective_vision = "screen"
            cleaned = cleaned[8:].strip()
        elif cleaned.lower() == "/window":
            effective_vision = "window"
            cleaned = "Describe this active window and help with anything shown."
        elif cleaned.lower() == "/cam":
            effective_vision = "webcam"
            cleaned = "Describe what you see through the camera."

        if not cleaned:
            return

        def _worker() -> None:
            requested_speak = self.speak_replies if speak is None else bool(speak)
            self._run_turn_blocking(
                cleaned,
                think=effective_think,
                vision_mode=effective_vision,
                speak=(False if self.is_silent_stealth else requested_speak),
                voice_mode=voice_mode,
                vision_scope_override=vision_scope_override,
                fresh_vision_turn=fresh_vision_turn,
            )

        threading.Thread(target=_worker, name="vayu-hud-turn", daemon=True).start()

    def capture_screen_async(self, *, hd: bool = False) -> None:
        """Capture the user's screen (hiding HUD briefly) and explain visible content."""
        mode: VisionRequestMode = "screen_hd" if hd else "screen"
        prompt = (
            "Describe what is on my screen in detail and help if you see an error."
            if hd
            else "Describe what is on my screen and help if you see an error."
        )
        self.submit_prompt_async(prompt, vision_mode=mode, speak=self.speak_replies)

    def quick_vision_answer_async(self) -> None:
        """1-press Ghost action (F9): stateless read-only screen Q&A with zero tools."""
        self.submit_prompt_async(
            "Read the question visible on my screen and state the correct answer concisely.",
            vision_mode="screen",
            speak=self.speak_replies,
            vision_scope_override="read_only",
            fresh_vision_turn=True,
        )

    def quick_vision_click_async(self) -> None:
        """1-press Ghost action (F10): stateless screen scan + click_target_id on best option."""
        self.submit_prompt_async(
            "Read the question and options directly from the attached screenshot and the numbered targets list. "
            "Call click_target_id(target_id=N) using the exact integer ID of the correct answer option, "
            "then briefly state which option you selected.",
            vision_mode="screen",
            speak=self.speak_replies,
            vision_scope_override="screen_action",
            fresh_vision_turn=True,
        )

    def start_ptt_async(self) -> None:
        """Record one spoken Push-to-Talk command off the UI thread and run the agent."""

        def _worker() -> None:
            self._voice_abort_event.clear()
            with self._turn_lock:
                self.state_changed.emit("listening")
                self._play_chime_fn("wake")
                try:
                    stt, _tts = self._ensure_voice_engines(load_tts=not self.is_silent_stealth)
                    if self._voice_abort_event.is_set() or self._shutdown_event.is_set():
                        self.state_changed.emit("ready")
                        return
                    audio = self._record_fn(
                        silence_duration_sec=self.settings.VOICE_SILENCE_SEC,
                        max_record_sec=15.0,
                        wait_for_speech_timeout_sec=8.0,
                        min_speech_sec=self.settings.VOICE_MIN_SPEECH_SEC,
                        trim_silence=True,
                        stop_event=self._voice_abort_event,
                    )
                except Exception as exc:
                    self.error_occurred.emit(f"Microphone capture failed: {exc}")
                    self.state_changed.emit("ready")
                    return

                if self._voice_abort_event.is_set() or self._shutdown_event.is_set():
                    self.state_changed.emit("ready")
                    return

                if audio.size == 0:
                    self.status_note.emit("No speech detected.")
                    self.state_changed.emit("ready")
                    return

                res = stt.transcribe(audio)
                transcript = res.text.strip()
                if not transcript or self._voice_abort_event.is_set():
                    if not transcript:
                        self.status_note.emit("Didn't catch speech.")
                    self.state_changed.emit("ready")
                    return

            self._run_turn_blocking(
                transcript,
                think=False,
                vision_mode=None,
                speak=not self.is_silent_stealth,
                voice_mode=True,
            )

        threading.Thread(target=_worker, name="vayu-hud-ptt", daemon=True).start()

    def toggle_hands_free(self) -> bool:
        """Start or stop background Hands-Free Wake-Word listening."""
        if self.is_hands_free_active:
            self._hands_free_stop.set()
            self.hands_free_changed.emit(False)
            self.state_changed.emit("ready")
            return False

        self._hands_free_stop.clear()

        def _loop() -> None:
            try:
                stt, _tts = self._ensure_voice_engines(load_tts=not self.is_silent_stealth)
                detector = VayuKeywordWakeDetector(
                    stt,
                    wake_word_name=self.settings.WAKE_WORD_NAME,
                    wake_phrases=self.settings.WAKE_PHRASES,
                    vad_threshold=self.settings.WAKE_WORD_THRESHOLD,
                    silence_duration_sec=min(0.55, self.settings.VOICE_SILENCE_SEC),
                    min_speech_sec=self.settings.VOICE_MIN_SPEECH_SEC,
                    record_fn=self._record_fn,
                )
                detector.load()
                self.hands_free_changed.emit(True)
                self.state_changed.emit("ready")

                while not self._hands_free_stop.is_set() and not self._shutdown_event.is_set():
                    detected = detector.wait_for_wake_word(stop_event=self._hands_free_stop)
                    if detected is None or self._hands_free_stop.is_set():
                        break

                    _label, inline_cmd = detected
                    cmd_text = inline_cmd.strip()
                    if not cmd_text:
                        self.state_changed.emit("listening")
                        self._play_chime_fn("wake")
                        audio = self._record_fn(
                            silence_duration_sec=self.settings.VOICE_SILENCE_SEC,
                            max_record_sec=15.0,
                            wait_for_speech_timeout_sec=6.0,
                            min_speech_sec=self.settings.VOICE_MIN_SPEECH_SEC,
                            trim_silence=True,
                            stop_event=self._hands_free_stop,
                        )
                        if audio.size == 0:
                            self.state_changed.emit("ready")
                            continue
                        cmd_text = stt.transcribe(audio).text.strip()

                    if cmd_text and not self._hands_free_stop.is_set():
                        self._run_turn_blocking(
                            cmd_text,
                            think=False,
                            vision_mode=None,
                            speak=not self.is_silent_stealth,
                            voice_mode=True,
                        )
            except Exception as exc:
                self.error_occurred.emit(f"Hands-free voice error: {exc}")
            finally:
                self.hands_free_changed.emit(False)
                self.state_changed.emit("ready")

        self._hands_free_thread = threading.Thread(
            target=_loop,
            name="vayu-hud-handsfree",
            daemon=True,
        )
        self._hands_free_thread.start()
        return True

    def stop_speaking(self) -> None:
        """Immediately halt Piper TTS playback and suppress remaining speech for the turn."""
        self._speech_cancelled.set()
        if self._tts is not None:
            self._tts.stop()
        self.speech_state_changed.emit(False)
        self.state_changed.emit("ready")

    def abort_all_voice(self) -> None:
        """Immediately halt TTS playback, wake-word listening, and pending mic capture."""
        self._hands_free_stop.set()
        self._voice_abort_event.set()
        self._speech_cancelled.set()
        if self._tts is not None:
            self._tts.stop()
        self.hands_free_changed.emit(False)
        self.speech_state_changed.emit(False)
        self.state_changed.emit("ready")

    def resolve_confirmation(self, request_id: str, allowed: bool) -> None:
        """Unblock a waiting tool confirmation request from the UI card."""
        with self._confirm_lock:
            pending = self._pending_confirms.get(request_id)
            if pending is not None:
                pending.allowed = bool(allowed)
                pending.event.set()

    def clear_history(self) -> None:
        """Reset conversation history and signal UI to collapse cleanly."""
        self.stop_speaking()
        self.brain.clear_history()
        self.history_cleared.emit()

    def close_browser(self) -> None:
        """Shut down lazy Playwright browser on a background thread."""

        def _worker() -> None:
            bc = getattr(self.registry, "browser_controller", None)
            if bc is not None:
                msg = bc.control("close")
                self.status_note.emit(msg)

        threading.Thread(target=_worker, name="vayu-hud-close-browser", daemon=True).start()

    def shutdown(self) -> None:
        """Gracefully stop background listeners, TTS, Playwright browser, and SQLite store."""
        set_click_to_write_notifier(None)
        set_cursor_notifiers(mode_cb=None, overlay_cb=None)
        cancel_cursor_actions()
        self._shutdown_event.set()
        self._voice_abort_event.set()
        self._hands_free_stop.set()
        self._speech_cancelled.set()
        with self._confirm_lock:
            for pending in self._pending_confirms.values():
                pending.allowed = False
                pending.event.set()
            self._pending_confirms.clear()

        if self._tts is not None:
            try:
                self._tts.shutdown()
            except Exception:
                pass
        bc = getattr(self.registry, "browser_controller", None)
        if bc is not None:
            try:
                bc.close()
            except Exception:
                pass
        if self._memory_store is not None:
            try:
                self._memory_store.close()
            except Exception:
                pass

    def _ensure_voice_engines(
        self,
        *,
        load_tts: bool = True,
    ) -> tuple[FasterWhisperSTT, PiperTTS]:
        with self._voice_lock:
            if self._stt is None:
                self._stt = FasterWhisperSTT(
                    model_size=self.settings.STT_MODEL_SIZE,
                    cpu_threads=self.settings.STT_CPU_THREADS,
                )
            if not self._stt.is_loaded:
                self._stt.preload()

            if self._tts is None:
                self._tts = PiperTTS(
                    voice_name=self.settings.TTS_VOICE,
                    speed=self.settings.TTS_SPEED,
                    models_dir=self.settings.MODELS_DIR,
                )
            if load_tts and not self._tts.available and self._tts.fallback_reason is None:
                self._tts.preload()
            return self._stt, self._tts

    def _confirm_callback(self, tool_name: str, tool_args: dict[str, Any]) -> bool:
        with self._confirm_lock:
            self._confirm_seq += 1
            req_id = f"confirm-{self._confirm_seq}"
            pending = _PendingConfirmation(event=threading.Event())
            self._pending_confirms[req_id] = pending

        is_destructive = tool_name == "delete_path" or (
            tool_name == "system_toggle"
            and str(tool_args.get("target", "")).strip().lower() in {"power", "sleep"}
            and str(tool_args.get("action", "")).strip().lower() in {"sleep", "toggle"}
        )
        if tool_name == "delete_path":
            title = "Confirm Recycle Bin Delete"
            details = f"Move '{tool_args.get('path', '')}' to the Windows Recycle Bin?"
        elif tool_name == "system_toggle":
            title = "Confirm System Sleep"
            details = "Put Windows 11 into Sleep mode? Active voice and HUD sessions will pause."
        elif tool_name == "send_whatsapp_message":
            contact = str(tool_args.get("contact", "")).strip() or "contact"
            msg = str(tool_args.get("message", "")).strip()
            action = "Send" if bool(tool_args.get("send", True)) else "Draft"
            title = f"Confirm WhatsApp {action}"
            details = f"To: {contact}\nMessage: {msg}"
        else:
            title = f"Confirm {tool_name}"
            details = json.dumps(tool_args, ensure_ascii=False)

        self.state_changed.emit("confirm")
        self.confirmation_requested.emit(req_id, title, details, is_destructive)
        pending.event.wait(timeout=120.0)

        with self._confirm_lock:
            self._pending_confirms.pop(req_id, None)
        return pending.allowed

    def _run_turn_blocking(
        self,
        user_text: str,
        *,
        think: bool = False,
        vision_mode: VisionRequestMode | None = None,
        speak: bool = False,
        voice_mode: bool = False,
        vision_scope_override: str | None = None,
        fresh_vision_turn: bool = False,
    ) -> None:
        with self._turn_lock:
            self._speech_cancelled.clear()
            self.user_submitted.emit(user_text)

            detected_vision = vision_mode or self.agent.vision_router.detect(user_text)
            hid_hud_for_capture = False
            if (
                detected_vision in ("screen", "screen_hd")
                and self.hud_visible
                and not self.stealth_verified
            ):
                self._capture_hide_ack.clear()
                self.hide_for_capture_requested.emit()
                self._capture_hide_ack.wait(timeout=0.22)
                time.sleep(0.12)
                hid_hud_for_capture = True

            tts_active = False
            tts: PiperTTS | None = None
            monitor: SpokenInterruptMonitor | None = None
            sentence_buf = SentenceBuffer(early_first_chunk=True)
            sentences_queued = 0
            full_parts: list[str] = []

            if speak and not self.is_silent_stealth:
                try:
                    import sounddevice as sd

                    stt, tts = self._ensure_voice_engines(load_tts=True)
                    tts_active = bool(tts.available)
                    if (
                        tts_active
                        and self.settings.VOICE_INTERRUPT_ENABLED
                        and getattr(tts, "_output_stream_factory", None) is sd.OutputStream
                    ):
                        monitor = SpokenInterruptMonitor(
                            tts=tts,
                            stt=stt,
                            phrases=self.settings.VOICE_INTERRUPT_PHRASES,
                            min_rms=self.settings.VOICE_INTERRUPT_MIN_RMS,
                            rms_ratio=self.settings.VOICE_INTERRUPT_RMS_RATIO,
                            speech_cancelled=self._speech_cancelled,
                            on_interrupt=lambda phrase: (
                                self.speech_state_changed.emit(False),
                                self.status_note.emit(f'Speech interrupted ("{phrase}")'),
                            ),
                        )
                        monitor.start()
                except Exception:
                    tts_active = False

            def _speak_chunk(chunk_text: str) -> None:
                nonlocal sentences_queued
                if not tts_active or tts is None or self._speech_cancelled.is_set():
                    return
                if sentences_queued == 0:
                    self.speech_state_changed.emit(True)
                    self.state_changed.emit("speaking")
                tts.speak_async(chunk_text)
                sentences_queued += 1

            self.state_changed.emit("thinking")
            done_summary: dict[str, Any] = {
                "used_fast_path": False,
                "latency_ms": 0.0,
                "ttft_ms": 0.0,
                "tokens_per_sec": 0.0,
                "interrupted": False,
            }

            try:
                run_kw: dict[str, Any] = {
                    "user_text": user_text,
                    "vision_mode": vision_mode,
                    "think": think,
                    "confirm_callback": self._confirm_callback,
                    "voice_mode": voice_mode,
                }
                if vision_scope_override is not None:
                    run_kw["vision_scope_override"] = vision_scope_override
                if fresh_vision_turn:
                    run_kw["fresh_vision_turn"] = True
                events = self.agent.run_turn(**run_kw)
                for ev in events:
                    if ev.type == "vision_capture":
                        if hid_hud_for_capture:
                            self.restore_after_capture_requested.emit()
                            hid_hud_for_capture = False
                        self.vision_event.emit(str(ev.vision_source or "screen"), ev.text)
                    elif ev.type == "fast_path":
                        ms = ev.latency_ms or 0.0
                        self.tool_event.emit(
                            str(ev.tool_name or ev.text),
                            f"{ev.tool_name} ({ms:.1f}ms)",
                            True,
                            bool(ev.tool_result.success if ev.tool_result else True),
                        )
                    elif ev.type == "thinking":
                        self.thinking_delta.emit(ev.text)
                    elif ev.type == "tool_start":
                        self.state_changed.emit("tool")
                    elif ev.type == "tool_result" and ev.tool_result is not None:
                        res = ev.tool_result
                        summary = " ".join((res.output or res.error or "").split())[:90]
                        self.tool_event.emit(
                            str(ev.tool_name or "tool"),
                            f"{ev.tool_name}: {summary}",
                            False,
                            bool(res.success),
                        )
                    elif ev.type == "content":
                        if hid_hud_for_capture:
                            self.restore_after_capture_requested.emit()
                            hid_hud_for_capture = False
                        full_parts.append(ev.text)
                        self.stream_delta.emit(ev.text)
                        if tts_active and not self._speech_cancelled.is_set():
                            for s in sentence_buf.feed(ev.text):
                                _speak_chunk(s)
                    elif ev.type == "done":
                        done_summary["used_fast_path"] = ev.used_fast_path
                        done_summary["latency_ms"] = float(ev.latency_ms or 0.0)
                        if ev.metrics is not None:
                            done_summary["ttft_ms"] = ev.metrics.ttft_ms
                            done_summary["tokens_per_sec"] = ev.metrics.tokens_per_sec

                if tts_active and not self._speech_cancelled.is_set():
                    for tail in sentence_buf.flush():
                        _speak_chunk(tail)
                    full_text = "".join(full_parts)
                    if sentences_queued == 0 and full_text.strip():
                        fb = split_for_speech(full_text)
                        if fb:
                            _speak_chunk(fb)

                if tts_active and tts is not None:
                    while tts.is_speaking and not self._speech_cancelled.is_set():
                        if tts.wait_until_done(timeout=0.05):
                            break
                    done_summary["interrupted"] = self._speech_cancelled.is_set()
                    self.speech_state_changed.emit(False)
            except Exception as exc:
                self.state_changed.emit("error")
                self.error_occurred.emit(str(exc))
            finally:
                if hid_hud_for_capture:
                    self.restore_after_capture_requested.emit()
                if monitor is not None:
                    monitor.stop()

            self.turn_finished.emit(done_summary)
            self.state_changed.emit("ready")

            # Refresh /api/ps VRAM badge asynchronously in background
            try:
                status = self._check_vram_fn(self.settings.OLLAMA_HOST, self.settings.MODEL_NAME)
                self.vram_updated.emit(status)
            except Exception:
                pass
