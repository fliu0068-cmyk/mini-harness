"""Atomic artifact externalization for oversized tool outputs (docs/02 §1, C2)."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArtifactPointer:
    path: str
    bytes_len: int
    sha256: str
    preview: str

    def format_pointer(self) -> str:
        return (
            f"[ARTIFACT_EXTERNALIZED path={self.path} bytes={self.bytes_len} "
            f"sha256={self.sha256}]\n"
            f"Preview:\n{self.preview}"
        )


class ArtifactStore:
    """Stores oversized tool outputs atomically under <base_dir>/<session_id>/<call_id>.txt."""

    def __init__(self, base_dir: Path, preview_chars: int = 240) -> None:
        self.base_dir = base_dir
        self.preview_chars = preview_chars

    def externalize(
        self, session_id: str, call_id: str, content: str, *, head_tail: bool = False
    ) -> ArtifactPointer:
        raw_bytes = content.encode("utf-8")
        digest = hashlib.sha256(raw_bytes).hexdigest()
        session_dir = self.base_dir / session_id
        session_dir.mkdir(parents=True, exist_ok=True)

        safe_call_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in call_id)
        target = session_dir / f"{safe_call_id}.txt"
        tmp = session_dir / f".{safe_call_id}.tmp"
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, target)

        preview = content[: self.preview_chars]
        if len(content) > self.preview_chars:
            if head_tail and self.preview_chars >= 3:
                # Keep the same character budget while exposing command summaries.
                head = self.preview_chars // 3
                tail = self.preview_chars - head
                preview = content[:head] + "\n[... cut ...]\n" + content[-tail:]
            else:
                preview += "... [truncated]"

        return ArtifactPointer(
            path=str(target),
            bytes_len=len(raw_bytes),
            sha256=digest,
            preview=preview,
        )
