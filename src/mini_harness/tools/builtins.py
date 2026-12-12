"""Built-in workspace tools bound to an explicit workdir (no global state)."""

from __future__ import annotations

import glob as py_glob
import json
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

    def read_file(path: str, limit: int | None = None, offset: int = 1, char_offset: int = 0, cursor: str | None = None) -> str:
        from bisect import bisect_right

        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 1:
            raise ValueError("offset must be a positive integer (1-based)")
        if isinstance(char_offset, bool) or not isinstance(char_offset, int) or char_offset < 0:
            raise ValueError("char_offset must be a non-negative integer")
        target = _resolve_in_workspace(root, path)
        path_hash = sha256_hex(str(target))[:16]
        source_end = None
        if cursor is not None:
            if offset != 1 or char_offset != 0:
                raise ValueError("cursor cannot be combined with offset or char_offset")
            if not isinstance(cursor, str) or len(cursor) > 100:
                raise ValueError("invalid read_file cursor")
            match = re.fullmatch(r"v([12]):([0-9a-f]{16}):([1-9][0-9]*):([0-9]+)(?::([1-9][0-9]*))?", cursor)
            if match is None or match.group(2) != path_hash or (match.group(1) == '1') != (match.group(5) is None):
                raise ValueError("invalid read_file cursor or cursor path")
            offset, char_offset = int(match.group(3)), int(match.group(4))
            if match.group(1) == '2':
                if limit is not None:
                    raise ValueError("source cursor cannot be combined with limit")
                source_end = int(match.group(5))
                if offset > source_end:
                    raise ValueError("invalid source cursor range")
        threshold, artifact_root = registry.current_read_page_policy()
        is_artifact = artifact_root is not None and target.is_relative_to(artifact_root)
        if cursor is not None and ((source_end is None) != is_artifact):
            raise ValueError("cursor does not match read_file pagination mode")
        if is_artifact:
            raw = target.read_bytes().decode("utf-8")
            lines = raw.splitlines(keepends=True)
        else:
            # Preserve the previous normal-file and FullHistory output semantics.
            lines = target.read_text(encoding="utf-8").splitlines()
            raw = "\n".join(lines)
        if offset > len(lines):
            if char_offset:
                raise ValueError("char_offset is invalid beyond EOF")
            return ""
        if char_offset > len(lines[offset - 1]):
            raise ValueError("char_offset exceeds starting line length")
        if source_end is not None and source_end > len(lines):
            raise ValueError("source cursor range exceeds file length")
        starts = []
        position = 0
        for line in lines:
            starts.append(position)
            position += len(line) if is_artifact else len(line) + 1
        start = starts[offset - 1] + char_offset
        remaining = lines[offset - 1 :]
        if source_end is not None:
            selected = remaining[:max(0, source_end - offset + 1)]
        else:
            selected = remaining[:limit] if limit is not None and limit < len(remaining) else remaining
        end_line = offset - 1 + len(selected)
        end = (starts[end_line] - (0 if is_artifact else 1)
               if end_line < len(lines) and selected else (len(raw) if selected else start))
        result = raw[start:end]
        more_lines = len(remaining) - len(selected)
        source_paged = not is_artifact and threshold is not None and (limit is not None and limit > 0 or source_end is not None)
        if more_lines:
            if not source_paged:
                result += f"\n... ({more_lines} more lines)"
            if not is_artifact and threshold is not None:
                footer = f"\n[SOURCE_CONTINUE path={json.dumps(path, ensure_ascii=False)} offset={offset + len(selected)}]"
                if source_paged and len(footer) > threshold:
                    raise ValueError("read_file artifact threshold is too small for a continuation cursor")
                result += footer
        if not is_artifact and not source_paged:
            threshold = None
        if threshold is None or len(result) <= threshold:
            return result
        # Reserve room for the cursor; leave enough headroom under the artifact threshold.
        body_limit = min(3000, threshold - 120)
        if body_limit < 1:
            raise ValueError("read_file artifact threshold is too small for a continuation cursor")
        stop = min(start + body_limit, end)
        if stop <= start:
            raise ValueError("read_file artifact threshold is too small for a continuation cursor")
        line_index = bisect_right(starts, stop) - 1
        next_char = stop - starts[line_index]
        if source_paged:
            range_end = source_end if source_end is not None else end_line
            next_cursor = f"v2:{path_hash}:{line_index + 1}:{next_char}:{range_end}"
        else:
            next_cursor = f"v1:{path_hash}:{line_index + 1}:{next_char}"
        page = raw[start:stop] + f"\n[CONTINUE cursor={next_cursor}]"
        if len(page) > threshold:
            raise ValueError("read_file artifact threshold is too small for a continuation cursor")
        return page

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
            description="Read UTF-8 text within workspace; offset is a 1-based line, limit is the maximum line count. To follow CONTINUE, pass only its cursor and the same path; do not combine cursor with offset, char_offset, or limit.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer", "minimum": 1, "description": "1-based starting line"},
                    "char_offset": {"type": "integer", "minimum": 0, "description": "0-based character offset within starting line"},
                    "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous read_file result for this same path"},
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
