"""Tool contract specification and registry (aligned with docs/03-tool-contract.md)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from mini_harness.types import SideEffect


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    side_effect: SideEffect
    supports_idempotency_key: bool
    compensatable: bool
    timeout_s: float
    max_retries: int

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Tool name cannot be empty")
        if self.side_effect == "unsafe" and self.max_retries != 0:
            raise ValueError(
                f"Unsafe tool '{self.name}' must have max_retries=0 (got {self.max_retries})"
            )
        if self.side_effect == "keyed-idempotent" and not self.supports_idempotency_key:
            raise ValueError(
                f"Keyed-idempotent tool '{self.name}' must declare supports_idempotency_key=True"
            )
        if self.timeout_s <= 0:
            raise ValueError(f"Tool '{self.name}' timeout_s must be positive")

    def to_llm_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


class ToolRegistry:
    """Instance-scoped registry holding tool specs and bound callables."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, Callable[..., str]] = {}

    def register(self, spec: ToolSpec, handler: Callable[..., str]) -> None:
        if spec.name in self._specs:
            raise ValueError(f"Tool already registered: {spec.name}")
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def llm_schemas(self) -> list[dict[str, Any]]:
        """Return deterministically sorted tool schemas to preserve core_prefix_hash."""
        return [self._specs[name].to_llm_schema() for name in sorted(self._specs)]

    def execute(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        handler = self._handlers.get(name)
        if handler is None:
            return False, f"Error: unknown tool '{name}'"
        try:
            output = handler(**arguments)
            return True, str(output)
        except Exception as exc:
            return False, f"Error: {type(exc).__name__}: {exc}"
