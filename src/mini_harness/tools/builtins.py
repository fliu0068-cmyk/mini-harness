"""Built-in workspace tools bound to an explicit workdir (no global state)."""

from __future__ import annotations

import glob as py_glob
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from mini_harness.tools.background import BackgroundTaskManager, register_background_tools
from mini_harness.tools.base import ProbeResult, ToolRegistry, ToolSpec
from mini_harness.types import sha256_hex


def _resolve_in_workspace(workdir: Path, rel_path: str) -> Path:
    root = workdir.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise PermissionError(f"Path escapes workspace: {rel_path}")
    return target


def _stop_process_group(process: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        for stop in (process.terminate, process.kill):
            if process.poll() is not None:
                return
            try:
                stop()
            except OSError:
                return
        return
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, OSError):
            return
        time.sleep(0.05)


def register_builtin_tools(
    registry: ToolRegistry,
    workdir: Path,
    background_manager: BackgroundTaskManager | None = None,
) -> None:
    """Register core tools; background tools are opt-in via an explicit manager.

    Keeping the background tools opt-in preserves the v0.2/v0.3 in-memory tool
    schema (and their benchmark baselines) for callers that do not need v0.4
    background execution.
    """
    root = workdir.resolve()

    def read_file(path: str, limit: int | None = None, offset: int = 1) -> str:
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 1:
            raise ValueError("offset must be a positive integer (1-based)")
        target = _resolve_in_workspace(root, path)
        lines = target.read_text(encoding="utf-8").splitlines()
        lines = lines[offset - 1 :]
        if limit is not None and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)

    def glob_tool(pattern: str) -> str:
        matches = sorted(
            {
                match
                for match in py_glob.glob(pattern, root_dir=root, recursive=True)
                if (root / match).resolve().is_relative_to(root)
            }
        )
        shown = matches[:200]
        if len(matches) > 200:
            shown.append("... (more matches omitted)")
        return "\n".join(shown) if shown else "(no matches)"

    def grep_tool(pattern: str, path: str = ".") -> str:
        base = _resolve_in_workspace(root, path)
        regex = re.compile(pattern)
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        hits: list[str] = []
        for file_path in files:
            try:
                # A child may be a symlink even when the search root is safe.
                if not file_path.resolve().is_relative_to(root):
                    continue
                text = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = file_path.relative_to(root)
            for idx, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    hits.append(f"{rel}:{idx}: {line}")
                    if len(hits) >= 200:
                        hits.append("... (match limit reached)")
                        return "\n".join(hits)
        return "\n".join(hits) if hits else "(no matches)"

    def write_file(path: str, content: str) -> str:
        target = _resolve_in_workspace(root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            tmp_path.write_text(content, encoding="utf-8")
            os.replace(tmp_path, target)
        finally:
            tmp_path.unlink(missing_ok=True)
        return f"Wrote {len(content)} chars to {path}"

    def prepare_write_probe_meta(args: dict[str, Any]) -> dict[str, Any]:
        target = _resolve_in_workspace(root, str(args.get("path", "")))
        before_exists = target.exists()
        return {
            "expected_sha256": sha256_hex(str(args.get("content", ""))),
            "before_exists": before_exists,
            "before_sha256": sha256_hex(target.read_text(encoding="utf-8")) if before_exists else None,
        }

    def probe_write_file(args: dict[str, Any], meta: dict[str, Any]) -> ProbeResult:
        rel_path = str(args.get("path", ""))
        expected = meta.get("expected_sha256") or sha256_hex(str(args.get("content", "")))
        target = _resolve_in_workspace(root, rel_path)
        exists = target.exists()
        try:
            actual = sha256_hex(target.read_text(encoding="utf-8")) if exists else None
        except (OSError, UnicodeError):
            return ProbeResult("conflict", f"{rel_path} could not be inspected during recovery")
        if exists and actual == expected:
            return ProbeResult("applied", f"Wrote {len(str(args.get('content', '')))} chars to {rel_path}")
        if "before_exists" not in meta:
            return ProbeResult("conflict", f"{rel_path} has no prior snapshot; human review required")
        before_exists = meta["before_exists"]
        if before_exists is False and not exists:
            return ProbeResult("not_applied", f"{rel_path} remains absent")
        if before_exists is True and exists and meta.get("before_sha256") == actual:
            return ProbeResult("not_applied", f"{rel_path} still matches the prior snapshot")
        return ProbeResult("conflict", f"{rel_path} changed since the prior snapshot; human review required")

    def edit_file(path: str, old_text: str, new_text: str) -> str:
        target = _resolve_in_workspace(root, path)
        text = target.read_text(encoding="utf-8")
        if old_text not in text:
            raise ValueError(f"old_text not found in {path}")
        updated = text.replace(old_text, new_text, 1)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            tmp_path.write_text(updated, encoding="utf-8")
            os.replace(tmp_path, target)
        finally:
            tmp_path.unlink(missing_ok=True)
        return f"Edited {path}"

    def prepare_edit_probe_meta(args: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(args.get("path", ""))
        old_text = str(args.get("old_text", ""))
        new_text = str(args.get("new_text", ""))
        target = _resolve_in_workspace(root, rel_path)
        if not target.exists():
            return {}
        before = target.read_text(encoding="utf-8")
        before_hash = sha256_hex(before)
        after_hash = sha256_hex(before.replace(old_text, new_text, 1)) if old_text in before else ""
        return {"before_hash": before_hash, "after_hash": after_hash}

    def probe_edit_file(args: dict[str, Any], meta: dict[str, Any]) -> ProbeResult:
        rel_path = str(args.get("path", ""))
        target = _resolve_in_workspace(root, rel_path)
        if not target.exists():
            return ProbeResult("conflict", f"{rel_path} missing during edit probe")
        actual = sha256_hex(target.read_text(encoding="utf-8"))
        after_hash = meta.get("after_hash", "")
        before_hash = meta.get("before_hash", "")
        if after_hash and actual == after_hash:
            return ProbeResult("applied", f"Edited {rel_path}")
        if before_hash and actual == before_hash:
            return ProbeResult("not_applied", f"{rel_path} still matches before_hash")
        return ProbeResult("conflict", f"{rel_path} modified externally during recovery")

    def bash_tool(command: str, timeout_s: float = 60.0) -> str:
        popen_kwargs = {} if os.name == "nt" else {"start_new_session": True}
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            **popen_kwargs,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout_s)
            output = (stdout + stderr).strip()
            if process.returncode != 0:
                # A nonzero exit is a failed tool result, but may still have
                # produced side effects; bash remains unsafe and is not retried.
                raise RuntimeError(f"exit status {process.returncode}\n{output[:50_000]}")
            return output[:50_000] if output else "(no output)"
        except subprocess.TimeoutExpired as exc:
            _stop_process_group(process)
            raise TimeoutError(f"bash command timed out after {timeout_s}s") from exc
        finally:
            if process.poll() is None:
                _stop_process_group(process)

    registry.register(
        ToolSpec(
            name="read_file",
            description="Read UTF-8 text within workspace; offset is the 1-based starting line, limit is the maximum line count.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer", "minimum": 1, "description": "1-based starting line"},
                },
                "required": ["path"],
            },
            side_effect="idempotent",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=10.0,
            max_retries=1,
        ),
        read_file,
    )
    registry.register(
        ToolSpec(
            name="glob",
            description="Find workspace files matching a glob pattern.",
            input_schema={
                "type": "object",
                "properties": {"pattern": {"type": "string"}},
                "required": ["pattern"],
            },
            side_effect="idempotent",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=10.0,
            max_retries=1,
        ),
        glob_tool,
    )
    registry.register(
        ToolSpec(
            name="grep",
            description="Search regex pattern in workspace files.",
            input_schema={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
            side_effect="idempotent",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=15.0,
            max_retries=1,
        ),
        grep_tool,
    )
    registry.register(
        ToolSpec(
            name="write_file",
            description="Atomically write UTF-8 content to a file inside workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            side_effect="keyed-idempotent",
            supports_idempotency_key=True,
            compensatable=True,
            timeout_s=15.0,
            max_retries=1,
        ),
        write_file,
        probe=probe_write_file,
        prepare_probe_meta=prepare_write_probe_meta,
    )
    registry.register(
        ToolSpec(
            name="edit_file",
            description="Replace the first exact occurrence of old_text with new_text.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["path", "old_text", "new_text"],
            },
            side_effect="keyed-idempotent",
            supports_idempotency_key=True,
            compensatable=True,
            timeout_s=15.0,
            max_retries=1,
        ),
        edit_file,
        probe=probe_edit_file,
        prepare_probe_meta=prepare_edit_probe_meta,
    )
    registry.register(
        ToolSpec(
            name="bash",
            description="Run a shell command inside workspace (unsafe side effect).",
            input_schema={
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
            side_effect="unsafe",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=60.0,
            max_retries=0,
        ),
        bash_tool,
    )

    if background_manager is not None:
        register_background_tools(registry, background_manager)
