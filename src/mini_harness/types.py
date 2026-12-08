"""Core immutable data models, hashing helpers, and cost accounting."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

SideEffect = Literal["idempotent", "keyed-idempotent", "unsafe"]


def canonical_json(data: Any) -> str:
    """Serialize data deterministically for hashing and idempotency keys."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_core_prefix_hash(
    system_prompt: str,
    tools: list[dict[str, Any]],
    pinned_messages: list[dict[str, Any]],
) -> str:
    """Hash only the truly immutable core prefix (system + sorted tools + pinned)."""
    sorted_tools = sorted(tools, key=lambda t: t.get("name", ""))
    payload = {
        "system": system_prompt,
        "tools": sorted_tools,
        "pinned": pinned_messages,
    }
    return sha256_hex(canonical_json(payload))


def compute_full_prefix_hash(
    system_prompt: str,
    tools: list[dict[str, Any]],
    pinned_messages: list[dict[str, Any]],
    stable_history: list[dict[str, Any]],
) -> str:
    """Hash the full cacheable_prefix (debug/reporting only; append changes it)."""
    sorted_tools = sorted(tools, key=lambda t: t.get("name", ""))
    payload = {
        "system": system_prompt,
        "tools": sorted_tools,
        "pinned": pinned_messages,
        "stable_history": stable_history,
    }
    return sha256_hex(canonical_json(payload))


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None


@dataclass(frozen=True)
class PricingConfig:
    """USD per 1M tokens. Default uses DeepSeek-style cache/miss split."""

    cache_hit_per_m: float = 0.028
    cache_miss_per_m: float = 0.28
    output_per_m: float = 0.42


def estimate_cost_usd(usage: TokenUsage, pricing: PricingConfig | None = None) -> float:
    p = pricing or PricingConfig()
    if usage.cache_hit_tokens is not None and usage.cache_miss_tokens is not None:
        in_cost = (
            (usage.cache_hit_tokens / 1_000_000) * p.cache_hit_per_m
            + (usage.cache_miss_tokens / 1_000_000) * p.cache_miss_per_m
        )
    else:
        # Fallback when provider does not report cache breakdown: charge all input as miss.
        in_cost = (usage.input_tokens / 1_000_000) * p.cache_miss_per_m
    out_cost = (usage.output_tokens / 1_000_000) * p.output_per_m
    return round(in_cost + out_cost, 8)


@dataclass(frozen=True)
class LLMRequest:
    system_prompt: str
    tools: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    turn_index: int
    core_prefix_hash: str
    full_prefix_hash: str


@dataclass(frozen=True)
class LLMResponse:
    text: str
    tool_calls: list[ToolCallRequest]
    raw_content: list[dict[str, Any]]
    stop_reason: str
    usage: TokenUsage
    request_id: str = ""
    latency_ms: int = 0


@dataclass(frozen=True)
class TurnMetrics:
    turn_index: int
    core_prefix_hash: str
    core_prefix_changed: bool
    full_prefix_hash: str
    full_prefix_changed: bool
    usage: TokenUsage
    estimated_cost_usd: float
    latency_ms: int
    tools_called: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ResumeInfo:
    session_id: str
    loaded_checkpoint_seq: int
    replayed_events: int
    pending_tool_calls: int
    unknown_unsafe_calls: list[dict[str, Any]]
    resume_ms: float


@dataclass
class RunSummary:
    session_id: str
    status: str
    turns: int
    total_input_tokens: int
    total_output_tokens: int
    total_cache_hit_tokens: int | None
    total_cache_miss_tokens: int | None
    prefix_stable_rate: float
    cache_hit_rate: float | None
    total_cost_usd: float
    final_text: str
    turn_metrics: list[TurnMetrics] = field(default_factory=list)
    pair_broken_count: int = 0
    resume_info: ResumeInfo | None = None
    waiting_calls: list[dict[str, Any]] = field(default_factory=list)
