"""Instance-scoped hook manager and built-in permission guard."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from mini_harness.types import ToolCallRequest

logger = logging.getLogger(__name__)

DENY_PATTERNS = ("rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if=")
DESTRUCTIVE_WORD_RE = re.compile(r"(?i)(?:^|[;&|()\n])\s*(?:rm|del)(?=\s|$|[;&|()])")


@dataclass(frozen=True)
class PreToolDecision:
    allowed: bool
    decision: str  # allow | deny_policy | deny_user | pending_human
    reason: str = ""


class HookManager:
    """Lifecycle hooks: UserPromptSubmit, PreToolUse, PostToolUse, Stop."""

    def __init__(self) -> None:
        self._user_prompt_hooks: list[Callable[[str], None]] = []
        self._pre_tool_hooks: list[Callable[[ToolCallRequest], PreToolDecision | None]] = []
        self._post_tool_hooks: list[Callable[[ToolCallRequest, bool, str], None]] = []
        self._stop_hooks: list[Callable[[list[dict[str, Any]]], str | None]] = []

    def on_user_prompt(self, fn: Callable[[str], None]) -> None:
        self._user_prompt_hooks.append(fn)

    def on_pre_tool(self, fn: Callable[[ToolCallRequest], PreToolDecision | None]) -> None:
        self._pre_tool_hooks.append(fn)

    def on_post_tool(self, fn: Callable[[ToolCallRequest, bool, str], None]) -> None:
        self._post_tool_hooks.append(fn)

    def on_stop(self, fn: Callable[[list[dict[str, Any]]], str | None]) -> None:
        self._stop_hooks.append(fn)

    def fire_user_prompt(self, prompt: str) -> None:
        for fn in self._user_prompt_hooks:
            fn(prompt)

    def fire_pre_tool(self, call: ToolCallRequest) -> PreToolDecision:
        for fn in self._pre_tool_hooks:
            res = fn(call)
            if res is not None and not res.allowed:
                return res
        return PreToolDecision(allowed=True, decision="allow")

    def fire_post_tool(self, call: ToolCallRequest, succeeded: bool, output: str) -> list[str]:
        """Run PostToolUse hooks without ever flipping a succeeded tool call to failed."""
        errors: list[str] = []
        for fn in self._post_tool_hooks:
            try:
                fn(call, succeeded, output)
            except Exception as exc:
                msg = f"PostToolUse hook error on {call.name}: {type(exc).__name__}: {exc}"
                logger.warning(msg)
                errors.append(msg)
        return errors

    def fire_stop(self, messages: list[dict[str, Any]]) -> str | None:
        for fn in self._stop_hooks:
            force = fn(messages)
            if force:
                return force
        return None


def make_workspace_permission_hook(
    workdir: Path,
    confirm_fn: Callable[[ToolCallRequest, str], bool] | None = None,
) -> Callable[[ToolCallRequest], PreToolDecision | None]:
    """Policy guard blocking out-of-workspace paths and dangerous shell commands."""
    root = workdir.resolve()

    def check(call: ToolCallRequest) -> PreToolDecision | None:
        if call.name in ("read_file", "write_file", "edit_file", "grep"):
            raw_path = str(call.input.get("path", "."))
            resolved = (root / raw_path).resolve()
            if not resolved.is_relative_to(root):
                return PreToolDecision(
                    allowed=False,
                    decision="deny_policy",
                    reason=f"Permission denied: path escapes workspace ({raw_path})",
                )

        if call.name in ("bash", "bash_background"):
            command = str(call.input.get("command", ""))
            for pattern in DENY_PATTERNS:
                if pattern in command:
                    return PreToolDecision(
                        allowed=False,
                        decision="deny_policy",
                        reason=f"Permission denied by deny list: '{pattern}'",
                    )
            if DESTRUCTIVE_WORD_RE.search(command):
                if confirm_fn is None:
                    return PreToolDecision(
                        allowed=False,
                        decision="deny_user",
                        reason="Permission denied: destructive command requires explicit confirmation",
                    )
                if not confirm_fn(call, "Potentially destructive shell command"):
                    return PreToolDecision(
                        allowed=False,
                        decision="deny_user",
                        reason="Permission denied by user",
                    )
        return None

    return check
