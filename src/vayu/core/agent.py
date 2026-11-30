"""Multi-step tool-calling Agent Orchestrator backed by Fast-Path, Vision, and VayuBrain."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

from vayu.core.brain import VayuBrain
from vayu.core.fast_path import FastPathRouter
from vayu.core.types import AgentEvent, Message, ToolExecutionResult, TurnMetrics
from vayu.tools.filesystem import precheck_delete_path
from vayu.tools.registry import ToolRegistry
from vayu.vision.capture import CapturedImage, VisionSource, capture_by_mode
from vayu.vision.router import VisionRouter

ConfirmCallback = Callable[[str, dict[str, Any]], bool]

_SIDE_EFFECT_TOOLS = frozenset(
    {
        "open_in_browser",
        "open_app",
        "open_website",
        "create_browser_profile",
        "write_clipboard",
        "send_whatsapp_message",
        "close_browser_tab",
        "create_and_write_file",
        "append_to_file",
        "delete_path",
        "open_folder",
        "play_youtube_video",
    }
)
_DUPLICATE_SKIP_MSG = (
    "[Duplicate call skipped] Already executed earlier in this turn. "
    "Do not call again; give your final response to the user now."
)


class VayuAgent:
    """Orchestrates Vision capture, Fast-Path routing, multi-step tool loops, and safety confirmations."""

    def __init__(
        self,
        brain: VayuBrain,
        registry: ToolRegistry,
        fast_path: FastPathRouter | None = None,
        *,
        vision_router: VisionRouter | None = None,
        capture_fn: Callable[[VisionSource], CapturedImage] | None = None,
        max_iterations: int = 6,
    ) -> None:
        self.brain = brain
        self.registry = registry
        self.fast_path = fast_path or FastPathRouter()
        self.vision_router = vision_router or VisionRouter()
        self._capture_fn = capture_fn
        self.max_iterations = max(1, max_iterations)

    def _capture_for_mode(self, mode: VisionSource) -> CapturedImage:
        if self._capture_fn is not None:
            return self._capture_fn(mode)
        settings = self.brain.settings
        return capture_by_mode(
            mode,
            max_width=settings.VISION_MAX_WIDTH,
            quality=settings.VISION_JPEG_QUALITY,
            camera_index=settings.VISION_WEBCAM_INDEX,
        )

    def run_turn(
        self,
        user_text: str,
        *,
        images: list[str] | None = None,
        vision_mode: VisionSource | None = None,
        think: bool | None = None,
        confirm_callback: ConfirmCallback | None = None,
    ) -> Iterator[AgentEvent]:
        """Run a full user turn through Vision capture, Fast-Path, or the multi-step LLM loop."""
        turn_start = time.perf_counter()
        visual_note: str | None = None

        if images is None:
            detected_mode = vision_mode or self.vision_router.detect(user_text)
            if detected_mode is not None:
                try:
                    captured = self._capture_for_mode(detected_mode)
                except Exception as exc:
                    msg = f"Visual capture unavailable ({detected_mode}): {exc}"
                    yield AgentEvent(type="content", text=msg)
                    yield AgentEvent(
                        type="done",
                        latency_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                    )
                    return

                images = [captured.base64_jpeg]
                visual_note = (
                    f"[Visual context: {captured.source} capture "
                    f"({captured.width}x{captured.height}) of '{captured.label}']"
                )
                yield AgentEvent(
                    type="vision_capture",
                    text=(
                        f"Captured {captured.source} "
                        f"({captured.width}x{captured.height}, {captured.size_kb:.1f} KB, "
                        f"{captured.capture_ms:.0f}ms)"
                    ),
                    latency_ms=captured.capture_ms,
                    vision_source=captured.source,
                )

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
        executed_calls: set[tuple[str, str]] = set()
        executed_side_effects: set[str] = set()
        browser_control_not_open = False

        for iteration in range(self.max_iterations):
            if iteration == 0:
                chat_kwargs: dict[str, Any] = {
                    "user_text": user_text,
                    "images": images,
                    "tools": ollama_tools,
                    "think": think,
                }
                if visual_note is not None:
                    chat_kwargs["visual_note"] = visual_note
                stream = self.brain.chat_stream(**chat_kwargs)
            else:
                stream = self.brain.continue_stream(
                    tools=ollama_tools,
                    think=think,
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
            executed_this_iter = 0
            redundant_side_effect_hit = False

            for tc in turn_tool_calls:
                tool_name = str(tc.get("name", ""))
                tool_args = dict(tc.get("arguments") or {})
                call_key = (tool_name, json.dumps(tool_args, sort_keys=True, default=str))

                if call_key in executed_calls:
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=_DUPLICATE_SKIP_MSG)
                    )
                    if tool_name in _SIDE_EFFECT_TOOLS:
                        redundant_side_effect_hit = True
                    continue

                if browser_control_not_open and tool_name in ("open_in_browser", "browser_control"):
                    loop_msg = (
                        "[Loop prevented] Vayu Playwright browser is not currently open. "
                        "Explain this to the user directly."
                    )
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=loop_msg)
                    )
                    redundant_side_effect_hit = True
                    continue

                if iteration > 0 and tool_name in (
                    "open_in_browser",
                    "open_app",
                    "open_website",
                    "send_whatsapp_message",
                    "write_clipboard",
                ) and tool_name in executed_side_effects:
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=_DUPLICATE_SKIP_MSG)
                    )
                    redundant_side_effect_hit = True
                    continue

                executed_calls.add(call_key)
                executed_this_iter += 1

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

                if tool_name in _SIDE_EFFECT_TOOLS and result.success:
                    executed_side_effects.add(tool_name)
                if tool_name == "browser_control" and (
                    "not currently open" in tool_output.lower()
                    or "no active vayu browser" in tool_output.lower()
                ):
                    browser_control_not_open = True

            if executed_this_iter == 0 or redundant_side_effect_hit:
                # Immediately exit tool loop and force one final text-only completion
                break

        # Wrap up with final text-only completion when loop stopped after tool calls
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
        # Enforce hardened deletion shield BEFORE asking the user for confirmation
        if tool_name == "delete_path":
            ok, _resolved, reason = precheck_delete_path(str(tool_args.get("path", "")))
            if not ok:
                return ToolExecutionResult(
                    tool_name=tool_name,
                    success=False,
                    output=reason,
                    error=reason,
                )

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
