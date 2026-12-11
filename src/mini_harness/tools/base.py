"""Tool contract specification, idempotency probe protocol, and registry (docs/03)."""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Literal

from mini_harness.types import SideEffect

ProbeOutcome = Literal["applied", "not_applied", "conflict"]


@dataclass(frozen=True)
class ProbeResult:
    status: ProbeOutcome
    detail: str = ""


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
    """Instance-scoped registry holding tool specs, handlers, and optional idempotency probes."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, Callable[..., str]] = {}
        self._meta_builders: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self._probes: dict[str, Callable[[dict[str, Any], dict[str, Any]], ProbeResult]] = {}
        self._read_page_policy: ContextVar[tuple[int | None, Any]] = ContextVar(
            "read_page_policy", default=(None, None)
        )

    @contextmanager
    def read_page_policy(self, max_chars: int | None, artifact_root: Any):
        token = self._read_page_policy.set((max_chars, artifact_root))
        try:
            yield
        finally:
            self._read_page_policy.reset(token)

    def current_read_page_policy(self) -> tuple[int | None, Any]:
        return self._read_page_policy.get()

    def register(
        self,
        spec: ToolSpec,
        handler: Callable[..., str],
        probe: Callable[[dict[str, Any], dict[str, Any]], ProbeResult] | None = None,
        prepare_probe_meta: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        if spec.name in self._specs:
            raise ValueError(f"Tool already registered: {spec.name}")
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler
        if probe is not None:
            self._probes[spec.name] = probe
        if prepare_probe_meta is not None:
            self._meta_builders[spec.name] = prepare_probe_meta

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def side_effect_map(self) -> dict[str, str]:
        return {name: spec.side_effect for name, spec in self._specs.items()}

    def llm_schemas(self) -> list[dict[str, Any]]:
        """Return deterministically sorted tool schemas to preserve core_prefix_hash."""
        return [self._specs[name].to_llm_schema() for name in sorted(self._specs)]

    def build_probe_meta(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        builder = self._meta_builders.get(name)
        if builder is None:
            return None
        try:
            return builder(arguments)
        except Exception:
            return None

    def probe(
        self, name: str, arguments: dict[str, Any], expected_meta: dict[str, Any] | None
    ) -> ProbeResult:
        probe_fn = self._probes.get(name)
        if probe_fn is None:
            return ProbeResult("conflict", "no probe registered; unable to establish whether the tool took effect")
        return probe_fn(arguments, expected_meta or {})

    def execute(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        handler = self._handlers.get(name)
        if handler is None:
            return False, f"Error: unknown tool '{name}'"
        try:
            output = handler(**arguments)
            return True, str(output)
        except TimeoutError:
            raise
        except Exception as exc:
            return False, f"Error: {type(exc).__name__}: {exc}"
