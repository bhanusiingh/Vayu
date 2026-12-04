"""Unit tests for `VayuBrain`, `diagnostics`, `Message`, and `ToolRegistry`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from vayu.config import Settings
from vayu.core import diagnostics
from vayu.core.brain import VayuBrain
from vayu.core.prompts import VAYU_SYSTEM_PROMPT
from vayu.core.types import Message, ToolSpec
from vayu.tools import ToolRegistry


def _make_settings(**overrides) -> Settings:
    defaults = {
        "OLLAMA_HOST": "http://127.0.0.1:11434",
        "MODEL_NAME": "qwen3.5:4b",
        "NUM_CTX": 16384,
        "KEEP_ALIVE": "-1",
        "DEFAULT_THINK": False,
        "MAX_HISTORY_TURNS": 16,
        "TEMPERATURE": 0.4,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def test_chat_stream_default_no_think_and_metrics() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "content": "Hello "}, "done": False},
            {"message": {"role": "assistant", "content": "world."}, "done": False},
            {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "eval_count": 20,
                "eval_duration": 250_000_000,  # 0.25s -> 80 tok/s
                "prompt_eval_count": 12,
                "prompt_eval_duration": 40_000_000,
                "load_duration": 0,
            },
        ]
    )

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    events = list(brain.chat_stream("Hi Vayu"))

    assert [e.type for e in events] == ["content", "content", "done"]
    assert "".join(e.text for e in events if e.type == "content") == "Hello world."

    done_event = events[-1]
    assert done_event.metrics is not None
    assert done_event.metrics.eval_count == 20
    assert done_event.metrics.prompt_eval_count == 12
    assert done_event.metrics.tokens_per_sec == 80.0
    assert done_event.metrics.ttft_ms >= 0.0
    assert done_event.metrics.total_ms >= done_event.metrics.ttft_ms

    call_kwargs = mock_client.chat.call_args.kwargs
    assert call_kwargs["model"] == "qwen3.5:4b"
    assert call_kwargs["stream"] is True
    assert call_kwargs["think"] is False
    assert call_kwargs["keep_alive"] == -1
    assert call_kwargs["options"] == {"num_ctx": 16384, "temperature": 0.4}
    assert call_kwargs["messages"][0] == {"role": "system", "content": VAYU_SYSTEM_PROMPT}
    assert call_kwargs["messages"][1] == {"role": "user", "content": "Hi Vayu"}
    assert len(brain.history) == 2


def test_chat_stream_deep_think_and_vision_images() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "thinking": "Checking screen..."}, "done": False},
            {"message": {"role": "assistant", "content": "It shows a terminal."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 5, "eval_duration": 100_000_000},
        ]
    )

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    events = list(
        brain.chat_stream(
            "What is on my screen?",
            images=["ZmFrZV9iYXNlNjQ="],
            think=True,
        )
    )

    assert [e.type for e in events] == ["thinking", "content", "done"]
    assert events[0].text == "Checking screen..."
    assert events[1].text == "It shows a terminal."

    call_kwargs = mock_client.chat.call_args.kwargs
    assert call_kwargs["think"] is True
    assert call_kwargs["messages"][1]["images"] == ["ZmFrZV9iYXNlNjQ="]
    assert brain.history[0].images is None
    assert "Visual context:" in brain.history[0].content
    assert brain.history[1].thinking == "Checking screen..."


def test_chat_stream_parses_tool_calls_from_objects_and_dicts() -> None:
    obj_tool_call = SimpleNamespace(
        function=SimpleNamespace(name="get_time", arguments={"tz": "Asia/Kolkata"})
    )
    dict_tool_call = {
        "function": {"name": "open_app", "arguments": '{"app": "notepad"}'}
    }

    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    thinking=None,
                    tool_calls=[obj_tool_call, dict_tool_call],
                ),
                done=False,
            ),
            SimpleNamespace(
                message=SimpleNamespace(content="", thinking=None, tool_calls=None),
                done=True,
                eval_count=8,
                eval_duration=100_000_000,
                prompt_eval_count=20,
                prompt_eval_duration=10_000_000,
                load_duration=0,
            ),
        ]
    )

    registry = ToolRegistry()
    spec = ToolSpec(
        name="get_time",
        description="Get local time",
        parameters={"type": "object", "properties": {"tz": {"type": "string"}}, "required": []},
    )
    registry.register(spec, lambda tz="UTC": f"time({tz})")

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    events = list(brain.chat_stream("What time is it?", tools=registry.to_ollama_tools()))

    tool_events = [e for e in events if e.type == "tool_call"]
    assert len(tool_events) == 2
    assert tool_events[0].tool_call == {"name": "get_time", "arguments": {"tz": "Asia/Kolkata"}}
    assert tool_events[1].tool_call == {"name": "open_app", "arguments": {"app": "notepad"}}
    exec_result = registry.execute("get_time", tool_events[0].tool_call["arguments"])
    assert exec_result.success is True
    assert exec_result.output == "time(Asia/Kolkata)"
    unknown_result = registry.execute("nonexistent", {})
    assert unknown_result.success is False
    assert mock_client.chat.call_args.kwargs["tools"] == registry.to_ollama_tools()


def test_sliding_window_caps_history_turns() -> None:
    mock_client = MagicMock()

    def _reply(*args, **kwargs):
        return iter(
            [
                {"message": {"role": "assistant", "content": "ok"}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 1, "eval_duration": 10_000_000},
            ]
        )

    mock_client.chat.side_effect = _reply
    brain = VayuBrain(settings=_make_settings(MAX_HISTORY_TURNS=2), client=mock_client)

    for i in range(4):
        list(brain.chat_stream(f"turn {i}"))

    user_msgs = [m.content for m in brain.history if m.role == "user"]
    assert user_msgs == ["turn 2", "turn 3"]
    assert len(brain.history) == 4


def test_async_chat_stream_works_with_async_mock() -> None:
    async def _chunk_gen():
        yield {"message": {"role": "assistant", "content": "Async "}, "done": False}
        yield {"message": {"role": "assistant", "content": "hi!"}, "done": False}
        yield {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 50_000_000}

    class FakeAsyncClient:
        async def chat(self, **kwargs):
            self.last_kwargs = kwargs
            return _chunk_gen()

    fake_async = FakeAsyncClient()
    brain = VayuBrain(settings=_make_settings(), client=MagicMock(), async_client=fake_async)

    async def _run():
        return [ev async for ev in brain.achat_stream("hello async")]

    events = asyncio.run(_run())
    assert [e.type for e in events] == ["content", "content", "done"]
    assert "".join(e.text for e in events if e.type == "content") == "Async hi!"
    assert fake_async.last_kwargs["stream"] is True


def test_warmup_loads_model_and_checks_residency(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_client = MagicMock()
    expected = diagnostics.GpuResidencyStatus(
        model="qwen3.5:4b",
        loaded=True,
        size_bytes=3_000_000_000,
        size_vram_bytes=3_000_000_000,
        vram_percent=100.0,
        context_length=16384,
        is_fully_on_gpu=True,
        spilled_to_cpu=False,
    )
    monkeypatch.setattr(diagnostics, "check_gpu_residency", lambda host, model: expected)

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    res = brain.warmup()

    assert res.is_fully_on_gpu is True
    mock_client.generate.assert_called_once_with(
        model="qwen3.5:4b",
        prompt="",
        keep_alive=-1,
        options={"num_ctx": 16384},
    )


def test_diagnostics_detects_gpu_residency_and_cpu_spill() -> None:
    def _mock_client_for(ps_payload: dict) -> httpx.Client:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=ps_payload)
        )
        return httpx.Client(transport=transport)

    # 100% GPU
    full_client = _mock_client_for(
        {
            "models": [
                {
                    "name": "qwen3.5:4b",
                    "model": "qwen3.5:4b",
                    "size": 3_200_000_000,
                    "size_vram": 3_200_000_000,
                    "context_length": 16384,
                }
            ]
        }
    )
    full = diagnostics.check_gpu_residency("http://127.0.0.1:11434", "qwen3.5:4b", client=full_client)
    assert full.loaded is True
    assert full.vram_percent == 100.0
    assert full.is_fully_on_gpu is True
    assert full.spilled_to_cpu is False
    assert full.warning is None

    # Partial CPU spill (75% VRAM)
    spill_client = _mock_client_for(
        {
            "models": [
                {
                    "name": "qwen3.5:4b",
                    "model": "qwen3.5:4b",
                    "size": 4_000_000_000,
                    "size_vram": 3_000_000_000,
                    "context_length": 32768,
                }
            ]
        }
    )
    spilled = diagnostics.check_gpu_residency("http://127.0.0.1:11434", "qwen3.5:4b", client=spill_client)
    assert spilled.loaded is True
    assert spilled.vram_percent == 75.0
    assert spilled.is_fully_on_gpu is False
    assert spilled.spilled_to_cpu is True
    assert spilled.warning is not None and "spill" in spilled.warning.lower()

    # 100% CPU
    cpu_client = _mock_client_for(
        {
            "models": [
                {"name": "qwen3.5:4b", "size": 3_000_000_000, "size_vram": 0}
            ]
        }
    )
    cpu_only = diagnostics.check_gpu_residency("http://127.0.0.1:11434", "qwen3.5:4b", client=cpu_client)
    assert cpu_only.vram_percent == 0.0
    assert cpu_only.spilled_to_cpu is True
    assert cpu_only.warning is not None and "100% on CPU" in cpu_only.warning


def test_message_to_ollama_dict_omits_optional_empty_fields() -> None:
    msg = Message(role="user", content="hi")
    assert msg.to_ollama_dict() == {"role": "user", "content": "hi"}

    vision_msg = Message(role="user", content="look", images=["abc123"])
    assert vision_msg.to_ollama_dict() == {"role": "user", "content": "look", "images": ["abc123"]}


def test_brain_context_guard_strips_old_images_truncates_tools_trims_budget_and_retries_400() -> None:
    import ollama

    from vayu.core.brain import _trim_messages_to_context_budget, sanitize_tool_name

    # 1. Tool output capped to <= 1800 chars & old images stripped except latest user turn
    brain = VayuBrain(settings=_make_settings(NUM_CTX=16384), client=MagicMock())
    brain.history.append(Message(role="user", content="", images=["OLD_B64_IMG_1"]))
    brain.history.append(
        Message(
            role="assistant",
            content="",
            tool_calls=[{"function": {"name": "read_file", "arguments": {"path": "x"}}}],
        )
    )
    brain.add_message(Message(role="tool", tool_name="read_file", content="X" * 3500))
    assert len(brain.history[-1].content) <= 1800
    assert brain.history[-1].content.endswith("... [truncated]")
    brain.history.append(Message(role="assistant", content="Checked old file."))

    # Add two more turns with another stale screenshot
    for idx in range(2):
        brain.history.append(Message(role="user", content=f"turn {idx}", images=[f"IMG_{idx}"]))
        brain.history.append(Message(role="assistant", content=f"reply {idx}"))

    _um, kwargs = brain._prepare_chat_call(
        user_text="latest visual prompt",
        images=["CURRENT_B64_IMG"],
        tools=None,
        think=False,
    )
    sent_msgs = kwargs["messages"]
    # Turn 0's intermediate tool trace (>2 turns old) dropped, all old images stripped
    assert not any(m.get("role") == "tool" for m in sent_msgs)
    image_msgs = [m for m in sent_msgs if m.get("images")]
    assert len(image_msgs) == 1 and image_msgs[0]["content"] == "latest visual prompt"
    assert any(m.get("content") == "[Previous screenshot omitted]" for m in sent_msgs)

    # 2. Sliding token-budget trimmer drops oldest turns cleanly under 75% of 16384
    bloated_msgs = [{"role": "system", "content": "Sys"}]
    for i in range(15):
        bloated_msgs.append({"role": "user", "content": f"old_{i}_" + ("A" * 4500)})
        bloated_msgs.append({"role": "assistant", "content": f"ans_{i}_" + ("B" * 4500)})
    bloated_msgs.append({"role": "user", "content": "keep me", "images": ["ACTIVE_IMG"]})
    trimmed = _trim_messages_to_context_budget(bloated_msgs, num_ctx=16384, tools=None, budget_ratio=0.75)
    assert trimmed[0]["role"] == "system"
    assert trimmed[-1]["content"] == "keep me" and trimmed[-1]["images"] == ["ACTIVE_IMG"]
    assert len(trimmed) < len(bloated_msgs)

    # 3. HTTP 400 context overflow error compacts to [system, latest_user] and retries ONCE cleanly
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        ollama.ResponseError("prompt exceeds context length num_ctx", status_code=400),
        iter(
            [
                {"message": {"role": "assistant", "content": "Compacted recovery OK."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]
    rec_brain = VayuBrain(settings=_make_settings(), client=mock_client)
    rec_brain.history.extend([Message(role="user", content="prior"), Message(role="assistant", content="prior ans")])
    events = list(rec_brain.chat_stream("current question", images=["IMG_NOW"]))
    assert mock_client.chat.call_count == 2
    retry_msgs = mock_client.chat.call_args_list[1].kwargs["messages"]
    assert [m["role"] for m in retry_msgs] == ["system", "user"]
    assert retry_msgs[1]["content"] == "current question"
    assert retry_msgs[1]["images"] == ["IMG_NOW"]
    assert any(e.type == "content" and "Compacted recovery OK." in e.text for e in events)

    # 4. Sanitize malformed tool names
    assert sanitize_tool_name("click_target_id()\n</parameter>") == "click_target_id"
    assert sanitize_tool_name(" click_screen_text () ") == "click_screen_text"
