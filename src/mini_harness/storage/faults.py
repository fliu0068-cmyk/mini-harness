"""Controllable fault injection hooks for G3 crash & timeout matrix (F1-F9)."""

from __future__ import annotations

from dataclasses import dataclass, field


class SimulatedCrashError(RuntimeError):
    """Raised by FaultInjector to simulate SIGKILL (kill -9) at an exact transaction boundary."""


@dataclass
class FaultInjector:
    """One-shot fault triggers keyed by crash/timeout point name.

    Supported points (aligned with docs/04 §3 F1-F9):
    - before_llm               (F1)
    - after_llm_before_tx3     (F2)
    - after_intent_before_exec (F3)
    - during_tool_exec         (F4a / F4b / F4c)
    - after_tool_before_tx6    (F5)
    - during_tx7_checkpoint    (F6)
    - tool_timeout             (F8 / F9)
    """

    triggers: dict[str, int] = field(default_factory=dict)
    fired: list[str] = field(default_factory=list)

    def arm(self, point: str, count: int = 1) -> None:
        self.triggers[point] = count

    def maybe_crash(self, point: str) -> None:
        remaining = self.triggers.get(point, 0)
        if remaining > 0:
            self.triggers[point] = remaining - 1
            self.fired.append(point)
            raise SimulatedCrashError(f"Simulated crash at {point}")

    def maybe_timeout(self, point: str = "tool_timeout") -> None:
        remaining = self.triggers.get(point, 0)
        if remaining > 0:
            self.triggers[point] = remaining - 1
            self.fired.append(point)
            raise TimeoutError(f"Simulated timeout at {point}")
