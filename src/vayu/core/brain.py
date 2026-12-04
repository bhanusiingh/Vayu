"""Low-latency streaming Ollama brain client (sync + async)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import ollama

from vayu.config import Settings, get_settings
from vayu.core import diagnostics
from vayu.core.diagnostics import GpuResidencyStatus
from vayu.core.prompts import VAYU_SYSTEM_PROMPT
from vayu.core.types import Message, StreamEvent, TurnMetrics
from vayu.memory.context import RollingContextGuard

_INT_PATTERN = re.compile(r"^-?\d+$")
_XML_RECOVERY_NUDGE = (
    "Your previous tool call had invalid XML syntax. Call ONE tool with short plain "
    "ASCII arguments (2-5 words for click_screen_text)."
)


def is_malformed_tool_xml_error(exc: BaseException) -> bool:
    """Detect Ollama malformed XML tool-call errors (including HTTP/stream status -1)."""
    msg = str(exc or "").lower()
    if "xml syntax error" in msg or "closed by </" in msg:
        return True
    status = getattr(exc, "status_code", None)
    if (status == -1 or "status code: -1" in msg or "status_code=-1" in msg) and any(
        tok in msg for tok in ("xml", "parameter", "function", "tool", "<")
    ):
        return True
    return False


def _with_xml_recovery_nudge(chat_kwargs: dict[str, Any]) -> dict[str, Any]:
    updated = dict(chat_kwargs)
    msgs = [dict(m) for m in (chat_kwargs.get("messages") or [])]
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"{msgs[0].get('content', '')}\n\n{_XML_RECOVERY_NUDGE}".strip()
    else:
        msgs.insert(0, {"role": "system", "content": _XML_RECOVERY_NUDGE})
    updated["messages"] = msgs
    return updated


def resolve_keep_alive(value: str | int | float) -> int | float | str:
    """Normalize numeric keep_alive strings like '-1' to ints for Ollama's Go API.

    Ollama rejects string `"-1"` with `missing unit in duration "-1"`, whereas
    integer `-1` keeps the model permanently loaded in VRAM. Duration strings
    such as `"5m"` are passed through unchanged.
    """
    if isinstance(value, str):
        stripped = value.strip()
        if _INT_PATTERN.match(stripped):
            return int(stripped)
        return stripped
    return value


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute or mapping key uniformly from Ollama models or dicts."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _normalize_tool_call(raw_call: Any) -> dict[str, Any]:
    """Normalize an Ollama tool call object or dict into `{name, arguments}`."""
    func = _get_field(raw_call, "function")
    if func is not None:
        name = _get_field(func, "name", "")
        arguments = _get_field(func, "arguments", {})
    else:
        name = _get_field(raw_call, "name", "")
        arguments = _get_field(raw_call, "arguments", {})

    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
            arguments = parsed if isinstance(parsed, dict) else {"raw": arguments}
        except json.JSONDecodeError:
            arguments = {"raw": arguments}
    elif arguments is None:
        arguments = {}
    else:
        arguments = dict(arguments)

    return {"name": str(name), "arguments": arguments}


class _TurnAccumulator:
    """Shared state machine converting raw Ollama stream chunks into `StreamEvent`s."""

    def __init__(self, start_time: float) -> None:
        self.start_time = start_time
        self.first_token_time: float | None = None
        self.thinking_parts: list[str] = []
        self.content_parts: list[str] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.done_chunk: Any = None

    def process_chunk(self, chunk: Any) -> list[StreamEvent]:
        events: list[StreamEvent] = []
        msg = _get_field(chunk, "message")

        thinking = _get_field(msg, "thinking")
        if thinking:
            self._mark_first_token()
            self.thinking_parts.append(thinking)
            events.append(StreamEvent(type="thinking", text=thinking))

        content = _get_field(msg, "content")
        if content:
            self._mark_first_token()
            self.content_parts.append(content)
            events.append(StreamEvent(type="content", text=content))

        raw_tool_calls = _get_field(msg, "tool_calls")
        if raw_tool_calls:
            self._mark_first_token()
            for raw_call in raw_tool_calls:
                normalized = _normalize_tool_call(raw_call)
                self.tool_calls.append(normalized)
                events.append(StreamEvent(type="tool_call", tool_call=normalized))

        if _get_field(chunk, "done", False):
            self.done_chunk = chunk

        return events

    def build_done_event(self) -> StreamEvent:
        end_time = time.perf_counter()
        total_ms = max(0.0, (end_time - self.start_time) * 1000.0)
        if self.first_token_time is not None:
            ttft_ms = max(0.0, (self.first_token_time - self.start_time) * 1000.0)
        else:
            ttft_ms = total_ms

        chunk = self.done_chunk
        eval_count = int(_get_field(chunk, "eval_count") or 0)
        prompt_eval_count = int(_get_field(chunk, "prompt_eval_count") or 0)
        eval_duration_ns = int(_get_field(chunk, "eval_duration") or 0)
        prompt_eval_duration_ns = int(_get_field(chunk, "prompt_eval_duration") or 0)
        load_duration_ns = int(_get_field(chunk, "load_duration") or 0)

        if eval_count > 0 and eval_duration_ns > 0:
            tokens_per_sec = eval_count / (eval_duration_ns / 1_000_000_000)
        elif eval_count > 0 and total_ms > 0:
            tokens_per_sec = eval_count / (total_ms / 1000.0)
        else:
            tokens_per_sec = 0.0

        metrics = TurnMetrics(
            ttft_ms=round(ttft_ms, 2),
            total_ms=round(total_ms, 2),
            tokens_per_sec=round(tokens_per_sec, 2),
            eval_count=eval_count,
            prompt_eval_count=prompt_eval_count,
            prompt_eval_ms=round(prompt_eval_duration_ns / 1_000_000, 2),
            eval_ms=round(eval_duration_ns / 1_000_000, 2),
            load_ms=round(load_duration_ns / 1_000_000, 2),
        )
        return StreamEvent(type="done", metrics=metrics)

    def build_assistant_message(self) -> Message:
        ollama_tool_calls = (
            [{"function": {"name": tc["name"], "arguments": tc["arguments"]}} for tc in self.tool_calls]
            if self.tool_calls
            else None
        )
        return Message(
            role="assistant",
            content="".join(self.content_parts),
            thinking="".join(self.thinking_parts) or None,
            tool_calls=ollama_tool_calls,
        )

    def _mark_first_token(self) -> None:
        if self.first_token_time is None:
            self.first_token_time = time.perf_counter()


class VayuBrain:
    """Streaming Ollama brain with dynamic think toggle, vision inputs, and VRAM pinning."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: ollama.Client | None = None,
        async_client: ollama.AsyncClient | None = None,
        system_prompt: str = VAYU_SYSTEM_PROMPT,
        context_guard: RollingContextGuard | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.client = client or ollama.Client(host=self.settings.OLLAMA_HOST)
        self._async_client = async_client
        self.system_prompt = system_prompt
        self.context_guard = context_guard or RollingContextGuard()
        self.history: list[Message] = []

    @property
    def async_client(self) -> ollama.AsyncClient:
        if self._async_client is None:
            self._async_client = ollama.AsyncClient(host=self.settings.OLLAMA_HOST)
        return self._async_client

    def clear_history(self) -> None:
        """Reset conversation history and rolling digest while keeping system prompt intact."""
        self.history.clear()
        self.context_guard.clear()

    def add_message(self, message: Message) -> None:
        """Append a message (e.g., a Phase 2 tool result) and enforce the history window."""
        self.history.append(message)
        self._trim_history()

    def warmup(self) -> GpuResidencyStatus:
        """Load the model into VRAM with configured `NUM_CTX` and verify GPU residency."""
        self.client.generate(
            model=self.settings.MODEL_NAME,
            prompt="",
            keep_alive=resolve_keep_alive(self.settings.KEEP_ALIVE),
            options={"num_ctx": self.settings.NUM_CTX},
        )
        return diagnostics.check_gpu_residency(
            self.settings.OLLAMA_HOST,
            self.settings.MODEL_NAME,
        )

    async def awarmup(self) -> GpuResidencyStatus:
        """Async version of `warmup()`."""
        await self.async_client.generate(
            model=self.settings.MODEL_NAME,
            prompt="",
            keep_alive=resolve_keep_alive(self.settings.KEEP_ALIVE),
            options={"num_ctx": self.settings.NUM_CTX},
        )
        return await diagnostics.acheck_gpu_residency(
            self.settings.OLLAMA_HOST,
            self.settings.MODEL_NAME,
        )

    def chat_stream(
        self,
        user_text: str,
        images: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        think: bool | None = None,
        *,
        visual_note: str | None = None,
        extra_system_context: str | None = None,
    ) -> Iterator[StreamEvent]:
        """Stream a chat turn synchronously, yielding structured `StreamEvent` items."""
        user_msg, chat_kwargs = self._prepare_chat_call(
            user_text=user_text,
            images=images,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
        )
        yield from self._run_sync_stream(chat_kwargs, user_msg=user_msg, visual_note=visual_note)

    def continue_stream(
        self,
        tools: list[dict[str, Any]] | None = None,
        think: bool | None = None,
        *,
        extra_system_context: str | None = None,
    ) -> Iterator[StreamEvent]:
        """Continue streaming from existing history (used after appending tool outputs)."""
        _, chat_kwargs = self._prepare_chat_call(
            user_text=None,
            images=None,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
        )
        yield from self._run_sync_stream(chat_kwargs, user_msg=None)

    async def achat_stream(
        self,
        user_text: str,
        images: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        think: bool | None = None,
        *,
        visual_note: str | None = None,
        extra_system_context: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Stream a chat turn asynchronously, yielding structured `StreamEvent` items."""
        user_msg, chat_kwargs = self._prepare_chat_call(
            user_text=user_text,
            images=images,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
        )
        async for event in self._run_async_stream(
            chat_kwargs, user_msg=user_msg, visual_note=visual_note
        ):
            yield event

    async def acontinue_stream(
        self,
        tools: list[dict[str, Any]] | None = None,
        think: bool | None = None,
        *,
        extra_system_context: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Async continuation from existing history after appending tool outputs."""
        _, chat_kwargs = self._prepare_chat_call(
            user_text=None,
            images=None,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
        )
        async for event in self._run_async_stream(chat_kwargs, user_msg=None):
            yield event

    def _run_sync_stream(
        self,
        chat_kwargs: dict[str, Any],
        *,
        user_msg: Message | None,
        visual_note: str | None = None,
    ) -> Iterator[StreamEvent]:
        for attempt in range(2):
            acc = _TurnAccumulator(start_time=time.perf_counter())
            call_kwargs = chat_kwargs if attempt == 0 else _with_xml_recovery_nudge(chat_kwargs)
            try:
                stream = self.client.chat(**call_kwargs)
                for chunk in stream:
                    for event in acc.process_chunk(chunk):
                        yield event
                self._commit_turn(user_msg, acc.build_assistant_message(), visual_note=visual_note)
                yield acc.build_done_event()
                return
            except Exception as exc:
                if attempt == 0 and is_malformed_tool_xml_error(exc):
                    continue
                if attempt == 1:
                    try:
                        setattr(exc, "_vayu_xml_retried", True)
                    except Exception:
                        pass
                raise

    async def _run_async_stream(
        self,
        chat_kwargs: dict[str, Any],
        *,
        user_msg: Message | None,
        visual_note: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        for attempt in range(2):
            acc = _TurnAccumulator(start_time=time.perf_counter())
            call_kwargs = chat_kwargs if attempt == 0 else _with_xml_recovery_nudge(chat_kwargs)
            try:
                stream = await self.async_client.chat(**call_kwargs)
                async for chunk in stream:
                    for event in acc.process_chunk(chunk):
                        yield event
                self._commit_turn(user_msg, acc.build_assistant_message(), visual_note=visual_note)
                yield acc.build_done_event()
                return
            except Exception as exc:
                if attempt == 0 and is_malformed_tool_xml_error(exc):
                    continue
                if attempt == 1:
                    try:
                        setattr(exc, "_vayu_xml_retried", True)
                    except Exception:
                        pass
                raise

    def _prepare_chat_call(
        self,
        *,
        user_text: str | None,
        images: list[str] | None,
        tools: list[dict[str, Any]] | None,
        think: bool | None,
        extra_system_context: str | None = None,
    ) -> tuple[Message | None, dict[str, Any]]:
        use_think = self.settings.DEFAULT_THINK if think is None else think
        user_msg = Message(role="user", content=user_text, images=images) if user_text is not None else None

        prompt_parts = [self.system_prompt]
        digest = self.context_guard.format_digest()
        if digest:
            prompt_parts.append(digest)
        if extra_system_context and extra_system_context.strip():
            prompt_parts.append(extra_system_context.strip())
        system_content = "\n\n".join(prompt_parts)

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
        for msg in self.history:
            messages.append(msg.to_ollama_dict())
        if user_msg is not None:
            messages.append(user_msg.to_ollama_dict())

        chat_kwargs: dict[str, Any] = {
            "model": self.settings.MODEL_NAME,
            "messages": messages,
            "stream": True,
            "think": use_think,
            "keep_alive": resolve_keep_alive(self.settings.KEEP_ALIVE),
            "options": {
                "num_ctx": self.settings.NUM_CTX,
                "temperature": self.settings.TEMPERATURE,
            },
        }
        if tools is not None:
            chat_kwargs["tools"] = tools

        return user_msg, chat_kwargs

    def _commit_turn(
        self,
        user_msg: Message | None,
        assistant_msg: Message,
        *,
        visual_note: str | None = None,
    ) -> None:
        if user_msg is not None:
            if user_msg.images:
                # Strip heavy base64 images from retained history to keep RAM & prompt_eval fast
                note = visual_note or "[Visual context: image attached and analyzed in this turn]"
                combined_content = f"{user_msg.content}\n{note}".strip()
                user_msg = Message(
                    role="user",
                    content=combined_content,
                    images=None,
                )
            self.history.append(user_msg)
        self.history.append(assistant_msg)
        self._trim_history()

    def _trim_history(self) -> None:
        """Retain at most `MAX_HISTORY_TURNS` user-initiated turns; archive evicted turns into digest."""
        max_turns = self.settings.MAX_HISTORY_TURNS
        if max_turns <= 0:
            if self.history:
                self.context_guard.record_evicted_messages(self.history)
            self.history.clear()
            return

        user_indices = [idx for idx, msg in enumerate(self.history) if msg.role == "user"]
        if len(user_indices) > max_turns:
            cutoff = user_indices[-max_turns]
            evicted = self.history[:cutoff]
            self.context_guard.record_evicted_messages(evicted)
            self.history = self.history[cutoff:]
