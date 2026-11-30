"""Base ToolRegistry interface ready for Phase 2 local tool execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vayu.core.types import ToolSpec

ToolHandler = Callable[..., Any]


class ToolRegistry:
    """Registry mapping tool names to ToolSpec schemas and Python handlers."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        """Register a tool specification and its callable handler."""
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

    def to_ollama_tools(self) -> list[dict[str, Any]]:
        """Serialize registered tools for `ollama.Client.chat(tools=...)`."""
        return [spec.to_ollama_tool() for spec in self._specs.values()]

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Invoke a registered tool handler synchronously with validated kwargs."""
        handler = self._handlers.get(name)
        if handler is None:
            raise KeyError(f"Unknown tool: {name!r}")
        return handler(**(arguments or {}))

    def __len__(self) -> int:
        return len(self._specs)

    def __contains__(self, name: str) -> bool:
        return name in self._specs
