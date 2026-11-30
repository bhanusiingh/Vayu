"""Preloaded sentence-streaming CPU Piper TTS with <100 ms barge-in cancellation."""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import sounddevice as sd

_LOGGER = logging.getLogger(__name__)


class PiperTTS:
    """Streaming local CPU Piper TTS worker with interruptible chunked playback."""

    def __init__(
        self,
        voice_name: str = "en_US-ryan-medium",
        *,
        speed: float = 1.05,
        models_dir: str | Path = "models",
        voice: Any | None = None,
        output_stream_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.voice_name = voice_name
        self.speed = max(0.25, float(speed))
        self.models_dir = Path(models_dir)
        self.piper_dir = self.models_dir / "piper"
        self._voice = voice
        self._output_stream_factory = output_stream_factory or sd.OutputStream

        self.available: bool = voice is not None
        self.fallback_reason: str | None = None

        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._stream_lock = threading.Lock()
        self._active_stream: Any | None = None
        self._current_output_rms: float = 0.0
        self._first_audio_callback: Callable[[float], None] | None = None
        self._worker_thread: threading.Thread | None = None
        self._shutdown_requested = False

        if self._voice is not None:
            self._ensure_worker()

    @property
    def sample_rate(self) -> int:
        if self._voice is not None and getattr(self._voice, "config", None) is not None:
            return int(self._voice.config.sample_rate)
        return 22050

    @property
    def is_speaking(self) -> bool:
        return not self._idle_event.is_set()

    @property
    def current_output_rms(self) -> float:
        """Return live normalized `[0.0, 1.0]` playback RMS amplitude (0.0 when silent)."""
        return self._current_output_rms if self.is_speaking else 0.0

    def preload(self) -> bool:
        """Download (if missing) and load the Piper ONNX voice strictly on CPU."""
        if self._voice is not None:
            self.available = True
            self._ensure_worker()
            return True

        try:
            from piper import PiperVoice
            from piper.download_voices import download_voice

            self.piper_dir.mkdir(parents=True, exist_ok=True)
            model_path = self.piper_dir / f"{self.voice_name}.onnx"
            config_path = self.piper_dir / f"{self.voice_name}.onnx.json"

            if not model_path.exists() or not config_path.exists():
                _LOGGER.info("Downloading Piper voice '%s' into %s...", self.voice_name, self.piper_dir)
                download_voice(self.voice_name, self.piper_dir)

            self._voice = PiperVoice.load(
                model_path,
                config_path=config_path,
                use_cuda=False,
            )
            self._warmup_synthesis()
            self.available = True
            self.fallback_reason = None
            self._ensure_worker()
            return True
        except Exception as exc:
            self.available = False
            self.fallback_reason = f"Piper TTS unavailable ({exc}); continuing in silent/text mode."
            _LOGGER.warning(self.fallback_reason)
            return False

    def _warmup_synthesis(self) -> None:
        """Run a silent 1-word warm pass so espeak-ng and ONNXRuntime are hot before turn 1."""
        if self._voice is None:
            return
        from piper import SynthesisConfig

        syn_cfg = SynthesisConfig(length_scale=1.0 / self.speed)
        for _ in self._voice.synthesize("ok", syn_config=syn_cfg):
            pass

    def set_first_audio_callback(self, callback: Callable[[float], None] | None) -> None:
        """Register a one-shot callback invoked with `time.perf_counter()` on first audio write."""
        self._first_audio_callback = callback

    def synthesize_to_pcm(self, text: str) -> tuple[np.ndarray, int]:
        """Synthesize `text` to a 1D `int16` PCM waveform and return `(pcm, sample_rate)`."""
        if not text.strip():
            return np.empty(0, dtype=np.int16), self.sample_rate
        if self._voice is None and not self.preload():
            return np.empty(0, dtype=np.int16), self.sample_rate

        from piper import SynthesisConfig

        syn_cfg = SynthesisConfig(length_scale=1.0 / self.speed)
        chunks = [
            np.asarray(chunk.audio_int16_array, dtype=np.int16)
            for chunk in self._voice.synthesize(text, syn_config=syn_cfg)
            if getattr(chunk, "audio_int16_array", None) is not None
        ]
        if not chunks:
            return np.empty(0, dtype=np.int16), self.sample_rate
        return np.concatenate(chunks).astype(np.int16, copy=False), self.sample_rate

    def speak_async(self, text: str) -> None:
        """Queue a speakable sentence for non-blocking background playback."""
        cleaned = text.strip()
        if not cleaned:
            return
        if self._voice is None and not self.available:
            if self.fallback_reason is not None:
                return
            if not self.preload():
                return

        self._ensure_worker()
        self._stop_event.clear()
        self._idle_event.clear()
        self._queue.put(cleaned)

    def stop(self) -> None:
        """Barge-in interrupt: cancel active playback, drain queue, and abort OutputStream."""
        self._stop_event.set()
        self._current_output_rms = 0.0
        self._drain_queue()
        with self._stream_lock:
            stream = self._active_stream
            if stream is not None:
                try:
                    stream.abort()
                except Exception:
                    pass
        self._idle_event.set()

    def wait_until_done(self, timeout: float | None = None) -> bool:
        """Block until all queued sentences finish playing or `stop()` is called."""
        return self._idle_event.wait(timeout=timeout)

    def shutdown(self) -> None:
        """Stop playback and terminate the background worker thread cleanly."""
        self._shutdown_requested = True
        self.stop()
        self._queue.put(None)
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.5)

    def _ensure_worker(self) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._shutdown_requested = False
        self._worker_thread = threading.Thread(
            target=self._playback_loop,
            name="vayu-piper-tts",
            daemon=True,
        )
        self._worker_thread.start()

    def _drain_queue(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self._queue.put(None)
                break
            self._queue.task_done()

    def _playback_loop(self) -> None:
        from piper import SynthesisConfig

        while not self._shutdown_requested:
            sentence = self._queue.get()
            if sentence is None:
                self._queue.task_done()
                self._idle_event.set()
                break

            try:
                if self._stop_event.is_set():
                    continue
                syn_cfg = SynthesisConfig(length_scale=1.0 / self.speed)
                self._play_sentence(sentence, syn_cfg)
            except Exception as exc:
                _LOGGER.warning("TTS playback error: %s", exc)
            finally:
                self._current_output_rms = 0.0
                self._queue.task_done()
                if self._queue.empty() or self._stop_event.is_set():
                    self._idle_event.set()

    def _play_sentence(self, sentence: str, syn_cfg: Any) -> None:
        sample_rate = self.sample_rate
        chunk_samples = max(256, int(sample_rate * 0.05))  # ~50 ms chunks for fast barge-in
        stream = None

        try:
            for audio_chunk in self._voice.synthesize(sentence, syn_config=syn_cfg):
                if self._stop_event.is_set():
                    break

                pcm = np.asarray(audio_chunk.audio_int16_array, dtype=np.int16).reshape(-1)
                if pcm.size == 0:
                    continue

                if stream is None:
                    sample_rate = int(getattr(audio_chunk, "sample_rate", sample_rate))
                    chunk_samples = max(256, int(sample_rate * 0.05))
                    stream = self._output_stream_factory(
                        samplerate=sample_rate,
                        channels=1,
                        dtype="int16",
                    )
                    stream.start()
                    with self._stream_lock:
                        self._active_stream = stream

                for offset in range(0, pcm.size, chunk_samples):
                    if self._stop_event.is_set():
                        break
                    slice_arr = pcm[offset : offset + chunk_samples]
                    scaled = slice_arr.astype(np.float32) / 32768.0
                    self._current_output_rms = float(np.sqrt(np.mean(scaled * scaled)))
                    if self._first_audio_callback is not None:
                        cb = self._first_audio_callback
                        self._first_audio_callback = None
                        cb(time.perf_counter())
                    stream.write(slice_arr)
        finally:
            self._current_output_rms = 0.0
            if stream is not None:
                with self._stream_lock:
                    if self._active_stream is stream:
                        self._active_stream = None
                try:
                    if self._stop_event.is_set():
                        stream.abort()
                    else:
                        stream.stop()
                    stream.close()
                except Exception:
                    pass
