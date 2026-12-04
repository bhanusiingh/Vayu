"""Low-latency streaming Ollama brain client (sync + async) with 16k context guard & retry."""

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
MAX_TOOL_RESULT_CHARS = 1800
_PREV_SCREENSHOT_NOTE = "[Previous screenshot omitted]"
_XML_RECOVERY_NUDGE = (
    "Your previous tool call had invalid XML syntax. Call ONE tool with short plain "
    "ASCII arguments (2-5 words for click_screen_text, or click_target_id)."
)
_TOOL_NAME_SPLIT_RE = re.compile(r"[\r\n<\(\s]+")


def sanitize_tool_name(raw_name: Any) -> str:
    """Strip spurious punctuation, brackets, XML closing tags, and whitespace from tool names."""
    text = str(raw_name or "").strip()
    if not text:
        return ""
    head = _TOOL_NAME_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    return head.rstrip(")/>")


def truncate_tool_output(text: str, max_chars: int = MAX_TOOL_RESULT_CHARS) -> str:
    """Cap verbose tool outputs to `max_chars` with an explicit truncation marker."""
    raw = str(text or "")
    limit = max(64, int(max_chars))
    if len(raw) <= limit:
        return raw
    suffix = "... [truncated]"
    keep = max(0, limit - len(suffix))
    return raw[:keep].rstrip() + suffix


def is_malformed_tool_xml_error(exc: BaseException) -> bool:
    """Detect Ollama malformed XML tool-call errors (HTTP -1 or 500)."""
    msg = str(exc or "").lower()
    if "xml syntax error" in msg or "</parameter>" in msg or "closed by </" in msg:
        return True
    status = getattr(exc, "status_code", None)
    if (
        status in (-1, 500)
        or "status code: -1" in msg
        or "status code: 500" in msg
        or "status_code=-1" in msg
        or "status_code=500" in msg
    ) and any(tok in msg for tok in ("xml", "parameter", "function", "tool", "parse", "<")):
        return True
    return False


def is_context_overflow_error(exc: BaseException) -> bool:
    """Detect Ollama 400 / context-window-exceeded errors."""
    msg = str(exc or "").lower()
    status = getattr(exc, "status_code", None)
    if status == 400 or "status code: 400" in msg or "status_code=400" in msg:
        return True
    return any(
        marker in msg
        for marker in ("context", "too long", "exceeds", "num_ctx", "prompt is too long")
    )


def _with_xml_recovery_nudge(chat_kwargs: dict[str, Any]) -> dict[str, Any]:
    updated = dict(chat_kwargs)
    msgs = [dict(m) for m in (chat_kwargs.get("messages") or [])]
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"{msgs[0].get('content', '')}\n\n{_XML_RECOVERY_NUDGE}".strip()
    else:
        msgs.insert(0, {"role": "system", "content": _XML_RECOVERY_NUDGE})
    updated["messages"] = msgs
    return updated


def _strip_historical_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove base64 images from all messages except the latest user message."""
    last_user_idx = -1
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user":
            last_user_idx = idx

    cleaned: list[dict[str, Any]] = []
    for idx, raw in enumerate(messages):
        item = dict(raw)
        if idx != last_user_idx and item.get("images"):
            item.pop("images", None)
            if not str(item.get("content") or "").strip():
                item["content"] = _PREV_SCREENSHOT_NOTE
        cleaned.append(item)
    return cleaned


def _split_non_system_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "user" and current:
            turns.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        turns.append(current)
    return turns


def _compact_history_messages(
    history: list[Message],
    *,
    keep_recent_user_turns: int = 2,
    max_tool_chars: int = MAX_TOOL_RESULT_CHARS,
) -> list[dict[str, Any]]:
    """Serialize history while dropping verbose intermediate tool traces beyond last 2 turns."""
    if not history:
        return []

    raw_dicts = [m.to_ollama_dict() for m in history]
    turns = _split_non_system_turns(raw_dicts)
    cutoff = max(0, len(turns) - max(1, int(keep_recent_user_turns)))

    compacted: list[dict[str, Any]] = []
    for t_idx, turn in enumerate(turns):
        if t_idx < cutoff:
            # Older turn: keep concise user prompt and final assistant text without stale tool traces
            user_msgs = [dict(m) for m in turn if m.get("role") == "user"]
            final_asst: dict[str, Any] | None = None
            for m in reversed(turn):
                if m.get("role") == "assistant" and str(m.get("content") or "").strip():
                    final_asst = {"role": "assistant", "content": str(m["content"])}
                    break
            for um in user_msgs:
                um.pop("images", None)
                if not str(um.get("content") or "").strip():
                    um["content"] = _PREV_SCREENSHOT_NOTE
                compacted.append(um)
            if final_asst is not None:
                compacted.append(final_asst)
        else:
            for m in turn:
                item = dict(m)
                if item.get("role") == "tool":
                    item["content"] = truncate_tool_output(
                        str(item.get("content") or ""),
                        max_chars=max_tool_chars,
                    )
                compacted.append(item)
    return compacted


def _estimate_prompt_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    """Conservatively estimate prompt tokens across messages, tool schemas, and active images."""
    total = 0
    for msg in messages:
        content = str(msg.get("content") or "")
        total += len(content) // 3 + 4
        if msg.get("tool_calls"):
            try:
                total += len(json.dumps(msg["tool_calls"], default=str)) // 3
            except Exception:
                total += 64
        if msg.get("images"):
            total += 1400 * len(msg["images"])

    if tools:
        try:
            total += len(json.dumps(tools, default=str)) // 3
        except Exception:
            total += 512 * len(tools)
    return total


def _trim_messages_to_context_budget(
    messages: list[dict[str, Any]],
    *,
    num_ctx: int = 16384,
    tools: list[dict[str, Any]] | None = None,
    budget_ratio: float = 0.75,
    max_tool_chars: int = MAX_TOOL_RESULT_CHARS,
) -> list[dict[str, Any]]:
    """Trim oldest non-system turns until estimated prompt tokens stay under `budget_ratio * num_ctx`."""
    cleaned = _strip_historical_images(messages)
    for item in cleaned:
        if item.get("role") == "tool":
            item["content"] = truncate_tool_output(str(item.get("content") or ""), max_tool_chars)

    system_msgs: list[dict[str, Any]] = []
    conv_msgs: list[dict[str, Any]] = []
    for idx, msg in enumerate(cleaned):
        if idx == 0 and msg.get("role") == "system":
            system_msgs.append(msg)
        else:
            conv_msgs.append(msg)

    budget = max(512, int(num_ctx * float(budget_ratio)))
    if _estimate_prompt_tokens(system_msgs + conv_msgs, tools=tools) <= budget:
        return system_msgs + conv_msgs

    turns = _split_non_system_turns(conv_msgs)
    older_turns = turns[:-1] if len(turns) > 1 else []
    current_turn = turns[-1] if turns else []

    while older_turns and _estimate_prompt_tokens(
        system_msgs + [m for t in older_turns for m in t] + current_turn,
        tools=tools,
    ) > budget:
        older_turns.pop(0)

    assembled = system_msgs + [m for t in older_turns for m in t] + list(current_turn)
    if _estimate_prompt_tokens(assembled, tools=tools) <= budget:
        return assembled

    # Current turn itself exceeded budget (e.g., giant intermediate tool output): compact tool msgs inside current turn
    trimmed_current = [dict(m) for m in current_turn]
    for item in trimmed_current:
        if item.get("role") == "tool":
            item["content"] = truncate_tool_output(str(item.get("content") or ""), max_chars=400)
    assembled = system_msgs + trimmed_current
    while len(trimmed_current) > 2 and _estimate_prompt_tokens(system_msgs + trimmed_current, tools=tools) > budget:
        # Never drop the current user message at trimmed_current[0]
        trimmed_current.pop(1)
        assembled = system_msgs + trimmed_current
    return assembled


def _with_minimal_context_payload(chat_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Compact payload down to `[system_message, latest_user_message]` after HTTP 400 overflow."""
    updated = dict(chat_kwargs)
    msgs = [dict(m) for m in (chat_kwargs.get("messages") or [])]
    sys_msg = msgs[0] if (msgs and msgs[0].get("role") == "system") else None
    last_user: dict[str, Any] | None = None
    for m in reversed(msgs):
        if m.get("role") == "user":
            last_user = dict(m)
            break

    minimal: list[dict[str, Any]] = []
    if sys_msg is not None:
        minimal.append(sys_msg)
    if last_user is not None:
        minimal.append(last_user)
    elif msgs:
        minimal.append(msgs[-1])

    updated["messages"] = minimal
    return updated


def resolve_keep_alive(value: str | int | float) -> int | float | str:
    """Normalize numeric keep_alive strings like '-1' to ints for Ollama's Go API."""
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

    return {"name": sanitize_tool_name(name), "arguments": arguments}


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
    """Streaming Ollama brain with dynamic think toggle, vision inputs, 16k guard, and VRAM pinning."""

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
        """Append a message (truncating large tool payloads cleanly) and enforce the history window."""
        max_chars = int(getattr(self.settings, "TOOL_RESULT_MAX_CHARS", MAX_TOOL_RESULT_CHARS))
        if message.role == "tool" and len(message.content) > max_chars:
            message = message.model_copy(
                update={"content": truncate_tool_output(message.content, max_chars)}
            )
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
        fresh_turn: bool = False,
    ) -> Iterator[StreamEvent]:
        """Stream a chat turn synchronously, yielding structured `StreamEvent` items."""
        user_msg, chat_kwargs = self._prepare_chat_call(
            user_text=user_text,
            images=images,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
            fresh_turn=fresh_turn,
        )
        yield from self._run_sync_stream(chat_kwargs, user_msg=user_msg, visual_note=visual_note)

    def continue_stream(
        self,
        tools: list[dict[str, Any]] | None = None,
        think: bool | None = None,
        *,
        extra_system_context: str | None = None,
        fresh_turn: bool = False,
    ) -> Iterator[StreamEvent]:
        """Continue streaming from existing history (used after appending tool outputs)."""
        _, chat_kwargs = self._prepare_chat_call(
            user_text=None,
            images=None,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
            fresh_turn=fresh_turn,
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
        fresh_turn: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        """Stream a chat turn asynchronously, yielding structured `StreamEvent` items."""
        user_msg, chat_kwargs = self._prepare_chat_call(
            user_text=user_text,
            images=images,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
            fresh_turn=fresh_turn,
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
        fresh_turn: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        """Async continuation from existing history after appending tool outputs."""
        _, chat_kwargs = self._prepare_chat_call(
            user_text=None,
            images=None,
            tools=tools,
            think=think,
            extra_system_context=extra_system_context,
            fresh_turn=fresh_turn,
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
        did_xml_retry = False
        did_ctx_retry = False
        call_kwargs = chat_kwargs

        while True:
            acc = _TurnAccumulator(start_time=time.perf_counter())
            try:
                stream = self.client.chat(**call_kwargs)
                for chunk in stream:
                    for event in acc.process_chunk(chunk):
                        yield event
                self._commit_turn(user_msg, acc.build_assistant_message(), visual_note=visual_note)
                yield acc.build_done_event()
                return
            except Exception as exc:
                if not did_ctx_retry and is_context_overflow_error(exc):
                    did_ctx_retry = True
                    call_kwargs = _with_minimal_context_payload(call_kwargs)
                    continue
                if not did_xml_retry and is_malformed_tool_xml_error(exc):
                    did_xml_retry = True
                    call_kwargs = _with_xml_recovery_nudge(call_kwargs)
                    continue
                for attr, flag in (("_vayu_xml_retried", did_xml_retry), ("_vayu_ctx_retried", did_ctx_retry)):
                    if flag:
                        try:
                            setattr(exc, attr, True)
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
        did_xml_retry = False
        did_ctx_retry = False
        call_kwargs = chat_kwargs

        while True:
            acc = _TurnAccumulator(start_time=time.perf_counter())
            try:
                stream = await self.async_client.chat(**call_kwargs)
                async for chunk in stream:
                    for event in acc.process_chunk(chunk):
                        yield event
                self._commit_turn(user_msg, acc.build_assistant_message(), visual_note=visual_note)
                yield acc.build_done_event()
                return
            except Exception as exc:
                if not did_ctx_retry and is_context_overflow_error(exc):
                    did_ctx_retry = True
                    call_kwargs = _with_minimal_context_payload(call_kwargs)
                    continue
                if not did_xml_retry and is_malformed_tool_xml_error(exc):
                    did_xml_retry = True
                    call_kwargs = _with_xml_recovery_nudge(call_kwargs)
                    continue
                for attr, flag in (("_vayu_xml_retried", did_xml_retry), ("_vayu_ctx_retried", did_ctx_retry)):
                    if flag:
                        try:
                            setattr(exc, attr, True)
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
        fresh_turn: bool = False,
    ) -> tuple[Message | None, dict[str, Any]]:
        use_think = self.settings.DEFAULT_THINK if think is None else think
        user_msg = Message(role="user", content=user_text, images=images) if user_text is not None else None

        prompt_parts = [self.system_prompt]
        if not fresh_turn:
            digest = self.context_guard.format_digest()
            if digest:
                prompt_parts.append(digest)
        if extra_system_context and extra_system_context.strip():
            prompt_parts.append(extra_system_context.strip())
        system_content = "\n\n".join(prompt_parts)

        max_tool_chars = int(getattr(self.settings, "TOOL_RESULT_MAX_CHARS", MAX_TOOL_RESULT_CHARS))
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
        if fresh_turn:
            if user_msg is not None:
                messages.append(user_msg.to_ollama_dict())
            else:
                # Continuation within the same fresh turn: include only from the last user turn onward
                last_user_idx = -1
                for idx, m in enumerate(self.history):
                    if m.role == "user":
                        last_user_idx = idx
                active_slice = self.history[last_user_idx:] if last_user_idx >= 0 else self.history
                messages.extend(m.to_ollama_dict() for m in active_slice)
        else:
            messages.extend(
                _compact_history_messages(
                    self.history,
                    keep_recent_user_turns=2,
                    max_tool_chars=max_tool_chars,
                )
            )
            if user_msg is not None:
                messages.append(user_msg.to_ollama_dict())

        messages = _strip_historical_images(messages)
        budget_ratio = float(getattr(self.settings, "CONTEXT_BUDGET_RATIO", 0.75))
        effective_tools = tools if tools else None
        trimmed_messages = _trim_messages_to_context_budget(
            messages,
            num_ctx=self.settings.NUM_CTX,
            tools=effective_tools,
            budget_ratio=budget_ratio,
            max_tool_chars=max_tool_chars,
        )

        chat_kwargs: dict[str, Any] = {
            "model": self.settings.MODEL_NAME,
            "messages": trimmed_messages,
            "stream": True,
            "think": use_think,
            "keep_alive": resolve_keep_alive(self.settings.KEEP_ALIVE),
            "options": {
                "num_ctx": self.settings.NUM_CTX,
                "temperature": self.settings.TEMPERATURE,
            },
        }
        if effective_tools:
            chat_kwargs["tools"] = effective_tools

        return user_msg, chat_kwargs

    def _commit_turn(
        self,
        user_msg: Message | None,
        assistant_msg: Message,
        *,
        visual_note: str | None = None,
    ) -> None:
        if user_msg is not None:
            if user_msg.images and not assistant_msg.tool_calls:
                # Strip heavy base64 images once the turn finishes (keep during active tool loops)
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
