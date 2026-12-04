"""ToolRegistry mapping tool specs, confirmation flags, and Python handlers."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from vayu.core.types import ToolExecutionResult, ToolSpec

ToolHandler = Callable[..., Any]


class ToolRegistry:
    """Registry mapping tool names to ToolSpec schemas, safety flags, and handlers."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(
        self,
        spec_or_name: ToolSpec | str | None = None,
        handler: ToolHandler | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, Any] | None = None,
        requires_confirmation: bool | None = None,
    ) -> None:
        """Register a tool specification and its callable handler.

        Supports both `register(ToolSpec(...), handler)` and
        `register(name=..., description=..., parameters=..., handler=..., requires_confirmation=...)`.
        """
        if isinstance(spec_or_name, ToolSpec):
            spec = spec_or_name
            if requires_confirmation is not None:
                spec = spec.model_copy(update={"requires_confirmation": requires_confirmation})
        else:
            tool_name = spec_or_name if isinstance(spec_or_name, str) else name
            if not tool_name:
                raise ValueError("Tool name or ToolSpec must be provided.")
            if not description:
                raise ValueError(f"Tool '{tool_name}' requires a description.")
            spec = ToolSpec(
                name=tool_name,
                description=description,
                parameters=parameters
                or {"type": "object", "properties": {}, "required": []},
                requires_confirmation=bool(requires_confirmation),
            )

        if handler is None:
            raise ValueError(f"Tool '{spec.name}' requires a callable handler.")

        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def unregister(self, name: str) -> None:
        """Remove a tool from the registry if present."""
        self._specs.pop(name, None)
        self._handlers.pop(name, None)

    def get_spec(self, name: str) -> ToolSpec | None:
        """Look up a registered tool specification by name."""
        return self._specs.get(name)

    def list_specs(self) -> list[ToolSpec]:
        """Return all registered tool specifications."""
        return list(self._specs.values())

    def requires_confirmation(self, name: str) -> bool:
        """Return True if the named tool requires user confirmation before execution."""
        spec = self._specs.get(name)
        return bool(spec and spec.requires_confirmation)

    def to_ollama_tools(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Serialize all registered tools (or a scoped subset by name) for Ollama chat calls."""
        if names is None:
            return [spec.to_ollama_tool() for spec in self._specs.values()]
        allowed = [self._specs[n].to_ollama_tool() for n in names if n in self._specs]
        return allowed

    def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> ToolExecutionResult:
        """Invoke a registered tool handler synchronously and return `ToolExecutionResult`."""
        handler = self._handlers.get(name)
        if handler is None:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Unknown tool: {name}",
                error=f"Unknown tool: {name!r}",
            )

        try:
            raw_result = handler(**(arguments or {}))
        except Exception as exc:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Tool '{name}' failed: {exc}",
                error=str(exc),
            )

        if isinstance(raw_result, ToolExecutionResult):
            return raw_result

        output_str = raw_result if isinstance(raw_result, str) else str(raw_result)
        return ToolExecutionResult(
            tool_name=name,
            success=True,
            output=output_str,
            data=raw_result,
        )

    def __len__(self) -> int:
        return len(self._specs)

    def __contains__(self, name: str) -> bool:
        return name in self._specs
