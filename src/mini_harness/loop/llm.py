"""LLM client protocol, deterministic MockLLMClient (LCP cache), and Anthropic adapter."""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from mini_harness.types import (
    LLMRequest,
    LLMResponse,
    TokenUsage,
    ToolCallRequest,
    canonical_json,
)


class LLMClient(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse: ...


@dataclass(frozen=True)
class ScriptedTurn:
    text: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    stop_reason: str | None = None
    output_tokens: int = 32
    error: Exception | None = None


def _longest_common_prefix_len(a: bytes, b: bytes) -> int:
    limit = min(len(a), len(b))
    idx = 0
    while idx < limit and a[idx] == b[idx]:
        idx += 1
    return idx


def _approx_tokens(byte_len: int) -> int:
    return max(1, byte_len // 4) if byte_len > 0 else 0


class MockLLMClient:
    """Deterministic scripted LLM client with byte-level Longest Common Prefix cache simulation."""

    def __init__(self, script: list[ScriptedTurn], report_cache_usage: bool = True) -> None:
        self._script = list(script)
        self._cursor = 0
        self._report_cache_usage = report_cache_usage
        self._prev_request_bytes: bytes | None = None
        self.recorded_requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.recorded_requests.append(request)
        if self._cursor >= len(self._script):
            raise RuntimeError("MockLLMClient script exhausted")

        step = self._script[self._cursor]
        self._cursor += 1
        if step.error is not None:
            raise step.error

        # Canonical wire representation in true prompt order (system -> tools -> messages)
        # so appending messages preserves the full byte-level LCP (C1 compliant).
        prefix_parts = [
            canonical_json({"system": request.system_prompt}),
            canonical_json({"tools": request.tools}),
            *(canonical_json(m) for m in request.messages),
        ]
        req_bytes = "\n".join(prefix_parts).encode("utf-8")
        total_in = max(1, _approx_tokens(len(req_bytes)))

        if self._report_cache_usage:
            if self._prev_request_bytes is None:
                hit_tok = 0
            else:
                lcp = _longest_common_prefix_len(self._prev_request_bytes, req_bytes)
                hit_tok = min(total_in, _approx_tokens(lcp))
            miss_tok = total_in - hit_tok
            usage = TokenUsage(
                input_tokens=total_in,
                output_tokens=step.output_tokens,
                cache_hit_tokens=hit_tok,
                cache_miss_tokens=miss_tok,
            )
        else:
            usage = TokenUsage(
                input_tokens=total_in,
                output_tokens=step.output_tokens,
                cache_hit_tokens=None,
                cache_miss_tokens=None,
            )
        self._prev_request_bytes = req_bytes

        raw_content: list[dict[str, Any]] = []
        if step.text:
            raw_content.append({"type": "text", "text": step.text})
        for tc in step.tool_calls:
            raw_content.append(
                {
                    "type": "tool_use",
                    "id": tc.id,
                    "name": tc.name,
                    "input": tc.input,
                }
            )

        stop_reason = step.stop_reason or ("tool_use" if step.tool_calls else "end_turn")
        return LLMResponse(
            text=step.text,
            tool_calls=list(step.tool_calls),
            raw_content=raw_content,
            stop_reason=stop_reason,
            usage=usage,
            request_id=f"mock_{uuid.uuid4().hex[:8]}",
            latency_ms=1,
        )


class AnthropicLLMClient:
    """Thin adapter around Anthropic SDK (also supports Anthropic-compatible endpoints like DeepSeek)."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int = 4096,
    ) -> None:
        from anthropic import Anthropic

        resolved_base = base_url or os.getenv("ANTHROPIC_BASE_URL")
        resolved_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if resolved_base:
            os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
        self.model = model or os.environ["MODEL_ID"]
        self.max_tokens = max_tokens
        self._client = Anthropic(api_key=resolved_key, base_url=resolved_base)

    def complete(self, request: LLMRequest) -> LLMResponse:
        t0 = time.monotonic()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "system": request.system_prompt,
            "messages": request.messages,
            "max_tokens": self.max_tokens,
        }
        if request.tools:
            kwargs["tools"] = request.tools

        resp = self._client.messages.create(**kwargs)
        latency_ms = int((time.monotonic() - t0) * 1000)

        text_parts: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        raw_content: list[dict[str, Any]] = []
        for block in resp.content:
            btype = getattr(block, "type", None)
            if btype == "text":
                text_parts.append(block.text)
                raw_content.append({"type": "text", "text": block.text})
            elif btype == "tool_use":
                tool_calls.append(
                    ToolCallRequest(
                        id=block.id,
                        name=block.name,
                        input=dict(block.input or {}),
                    )
                )
                raw_content.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": dict(block.input or {}),
                    }
                )

        usage_obj = getattr(resp, "usage", None)
        in_tok = int(getattr(usage_obj, "input_tokens", 0) or 0)
        out_tok = int(getattr(usage_obj, "output_tokens", 0) or 0)
        raw_hit = getattr(usage_obj, "cache_read_input_tokens", None)
        raw_create = getattr(usage_obj, "cache_creation_input_tokens", None)
        ds_hit = getattr(usage_obj, "prompt_cache_hit_tokens", None)
        ds_miss = getattr(usage_obj, "prompt_cache_miss_tokens", None)

        if raw_hit is not None:
            cache_hit: int | None = int(raw_hit)
            # Total input tokens in Anthropic API = uncached input_tokens + cache_creation + cache_read
            miss_tok: int | None = in_tok + int(raw_create or 0)
            total_in = cache_hit + miss_tok
        elif ds_hit is not None:
            cache_hit = int(ds_hit)
            miss_tok = int(ds_miss) if ds_miss is not None else max(0, in_tok - cache_hit)
            total_in = cache_hit + miss_tok
        else:
            cache_hit = None
            miss_tok = None
            total_in = in_tok

        return LLMResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            raw_content=raw_content,
            stop_reason=str(getattr(resp, "stop_reason", "end_turn")),
            usage=TokenUsage(
                input_tokens=total_in,
                output_tokens=out_tok,
                cache_hit_tokens=cache_hit,
                cache_miss_tokens=miss_tok,
            ),
            request_id=str(getattr(resp, "id", "")),
            latency_ms=latency_ms,
        )
