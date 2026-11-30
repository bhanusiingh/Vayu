"""Core data contracts for Vayu messages, streaming events, metrics, and tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Message(BaseModel):
    """Unified chat message contract supporting text, vision images, and tool calls."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    images: list[str] | None = Field(
        default=None,
        description="Optional list of base64 image strings or local file paths for multimodal turns.",
    )
    thinking: str | None = Field(
        default=None,
        description="Optional reasoning trace captured when think=True.",
    )
    tool_calls: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional normalized tool call payloads emitted by the assistant.",
    )
    tool_name: str | None = Field(
        default=None,
        description="Tool name when role == 'tool'.",
    )

    def to_ollama_dict(self) -> dict[str, Any]:
        """Serialize this message into the dictionary shape expected by Ollama's chat API."""
        payload: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
        }
        if self.images:
            payload["images"] = list(self.images)
        if self.tool_calls:
            payload["tool_calls"] = list(self.tool_calls)
        if self.tool_name:
            payload["tool_name"] = self.tool_name
        return payload


class TurnMetrics(BaseModel):
    """Per-turn latency and throughput telemetry."""

    ttft_ms: float = Field(ge=0.0, description="Time-To-First-Token in milliseconds.")
    total_ms: float = Field(ge=0.0, description="Total turn wall-clock duration in milliseconds.")
    tokens_per_sec: float = Field(ge=0.0, description="Decode generation speed in tokens/sec.")
    eval_count: int = Field(default=0, ge=0, description="Generated completion token count.")
    prompt_eval_count: int = Field(default=0, ge=0, description="Evaluated prompt token count.")
    prompt_eval_ms: float = Field(default=0.0, ge=0.0, description="Prompt evaluation time in ms.")
    eval_ms: float = Field(default=0.0, ge=0.0, description="Token generation time in ms.")
    load_ms: float = Field(default=0.0, ge=0.0, description="Model load time reported by Ollama in ms.")


class StreamEvent(BaseModel):
    """Structured event emitted by `VayuBrain.chat_stream` / `achat_stream`."""

    type: Literal["thinking", "content", "tool_call", "done"]
    text: str = ""
    tool_call: dict[str, Any] | None = None
    metrics: TurnMetrics | None = None


class ToolSpec(BaseModel):
    """Declarative specification for a callable desktop/system tool."""

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []},
        description="JSON Schema object describing the tool arguments.",
    )
    requires_confirmation: bool = Field(
        default=False,
        description="Whether execution requires explicit interactive user confirmation.",
    )

    def to_ollama_tool(self) -> dict[str, Any]:
        """Convert into Ollama's OpenAI-compatible function tool schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolExecutionResult(BaseModel):
    """Structured outcome returned by `ToolRegistry.execute`."""

    tool_name: str
    success: bool
    output: str = ""
    data: Any = None
    error: str | None = None
    cancelled: bool = False


class AgentEvent(BaseModel):
    """High-level event emitted by `VayuAgent.run_turn`."""

    type: Literal[
        "fast_path",
        "vision_capture",
        "thinking",
        "content",
        "tool_start",
        "tool_result",
        "done",
    ]
    text: str = ""
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    tool_result: ToolExecutionResult | None = None
    latency_ms: float | None = None
    metrics: TurnMetrics | None = None
    used_fast_path: bool = False
    vision_source: str | None = None
