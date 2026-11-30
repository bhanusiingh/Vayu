"""Multi-step tool-calling Agent Orchestrator backed by Fast-Path and VayuBrain."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

from vayu.core.brain import VayuBrain
from vayu.core.fast_path import FastPathRouter
from vayu.core.types import AgentEvent, Message, ToolExecutionResult, TurnMetrics
from vayu.tools.registry import ToolRegistry

ConfirmCallback = Callable[[str, dict[str, Any]], bool]


class VayuAgent:
    """Orchestrates Fast-Path routing, multi-step tool loops, and safety confirmations."""

    def __init__(
        self,
        brain: VayuBrain,
        registry: ToolRegistry,
        fast_path: FastPathRouter | None = None,
        *,
        max_iterations: int = 6,
    ) -> None:
        self.brain = brain
        self.registry = registry
        self.fast_path = fast_path or FastPathRouter()
        self.max_iterations = max(1, max_iterations)

    def run_turn(
        self,
        user_text: str,
        *,
        images: list[str] | None = None,
        think: bool | None = None,
        confirm_callback: ConfirmCallback | None = None,
    ) -> Iterator[AgentEvent]:
        """Run a full user turn through Fast-Path or the multi-step LLM tool loop."""
        turn_start = time.perf_counter()

        # Skip fast-path when images are attached or /deep explicit reasoning is forced
        if not images and think is not True:
            match = self.fast_path.match(user_text)
            if match is not None:
                result = self.registry.execute(match.tool_name, match.arguments)
                elapsed_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
                reply_text = result.output if result.success else (result.error or result.output)

                self.brain.add_message(Message(role="user", content=user_text))
                self.brain.add_message(Message(role="assistant", content=reply_text))

                yield AgentEvent(
                    type="fast_path",
                    text=match.label,
                    tool_name=match.tool_name,
                    tool_args=match.arguments,
                    tool_result=result,
                    latency_ms=elapsed_ms,
                    used_fast_path=True,
                )
                yield AgentEvent(
                    type="content",
                    text=reply_text,
                    used_fast_path=True,
                )
                yield AgentEvent(
                    type="done",
                    latency_ms=elapsed_ms,
                    used_fast_path=True,
                )
                return

        ollama_tools = self.registry.to_ollama_tools() or None
        last_metrics: TurnMetrics | None = None
        had_pending_tools = False

        for iteration in range(self.max_iterations):
            stream = (
                self.brain.chat_stream(
                    user_text=user_text,
                    images=images,
                    tools=ollama_tools,
                    think=think,
                )
                if iteration == 0
                else self.brain.continue_stream(
                    tools=ollama_tools,
                    think=think,
                )
            )

            turn_tool_calls: list[dict[str, Any]] = []
            for event in stream:
                if event.type == "thinking":
                    yield AgentEvent(type="thinking", text=event.text)
                elif event.type == "content":
                    yield AgentEvent(type="content", text=event.text)
                elif event.type == "tool_call" and event.tool_call is not None:
                    turn_tool_calls.append(event.tool_call)
                elif event.type == "done":
                    last_metrics = event.metrics

            if not turn_tool_calls:
                had_pending_tools = False
                break

            had_pending_tools = True
            for tc in turn_tool_calls:
                tool_name = str(tc.get("name", ""))
                tool_args = dict(tc.get("arguments") or {})

                yield AgentEvent(
                    type="tool_start",
                    tool_name=tool_name,
                    tool_args=tool_args,
                )

                result = self._execute_with_confirmation(
                    tool_name=tool_name,
                    tool_args=tool_args,
                    confirm_callback=confirm_callback,
                )
                yield AgentEvent(
                    type="tool_result",
                    tool_name=tool_name,
                    tool_args=tool_args,
                    tool_result=result,
                )

                tool_output = result.output if result.output else (result.error or "")
                self.brain.add_message(
                    Message(role="tool", tool_name=tool_name, content=tool_output)
                )

        # If max_iterations finished right after tool calls, ask the model for a final wrap-up
        if had_pending_tools:
            for event in self.brain.continue_stream(tools=None, think=think):
                if event.type == "thinking":
                    yield AgentEvent(type="thinking", text=event.text)
                elif event.type == "content":
                    yield AgentEvent(type="content", text=event.text)
                elif event.type == "done":
                    last_metrics = event.metrics

        total_elapsed_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
        yield AgentEvent(
            type="done",
            metrics=last_metrics,
            latency_ms=total_elapsed_ms,
            used_fast_path=False,
        )

    def _execute_with_confirmation(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        confirm_callback: ConfirmCallback | None,
    ) -> ToolExecutionResult:
        if self.registry.requires_confirmation(tool_name):
            allowed = confirm_callback(tool_name, tool_args) if confirm_callback is not None else False
            if not allowed:
                return ToolExecutionResult(
                    tool_name=tool_name,
                    success=False,
                    cancelled=True,
                    output="Action cancelled by user.",
                    error="Action cancelled by user.",
                )

        return self.registry.execute(tool_name, tool_args)
