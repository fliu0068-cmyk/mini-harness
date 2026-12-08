"""Baseline v0.1 AgentHarness loop (no full context/ or storage/ yet)."""

from __future__ import annotations

import uuid
from typing import Any, Callable

from mini_harness.hooks.manager import HookManager
from mini_harness.loop.llm import LLMClient
from mini_harness.tools.base import ToolRegistry
from mini_harness.types import (
    LLMRequest,
    PricingConfig,
    RunSummary,
    TurnMetrics,
    compute_core_prefix_hash,
    compute_full_prefix_hash,
    estimate_cost_usd,
)


def verify_tool_pairs(messages: list[dict[str, Any]]) -> int:
    """Count broken tool_use / tool_result pairings across message history."""
    broken = 0
    for idx, msg in enumerate(messages):
        if msg.get("role") != "assistant" or not isinstance(msg.get("content"), list):
            continue
        use_ids = [
            b.get("id")
            for b in msg["content"]
            if isinstance(b, dict) and b.get("type") == "tool_use"
        ]
        if not use_ids:
            continue
        if idx + 1 >= len(messages):
            broken += len(use_ids)
            continue
        nxt = messages[idx + 1]
        if nxt.get("role") != "user" or not isinstance(nxt.get("content"), list):
            broken += len(use_ids)
            continue
        result_ids = {
            b.get("tool_use_id")
            for b in nxt["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"
        }
        for uid in use_ids:
            if uid not in result_ids:
                broken += 1
    return broken


class AgentHarness:
    """v0.1 baseline agent loop: frozen core prefix, tool dispatch, hooks, metrics."""

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry,
        hooks: HookManager | None = None,
        system_prompt: str = "You are a helpful coding agent. Use tools carefully and concisely.",
        pricing: PricingConfig | None = None,
        max_turns: int = 30,
        on_turn_metrics: Callable[[TurnMetrics], None] | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.hooks = hooks or HookManager()
        self.system_prompt = system_prompt
        self.pricing = pricing or PricingConfig()
        self.max_turns = max_turns
        self.on_turn_metrics = on_turn_metrics

    def run(self, user_prompt: str, session_id: str | None = None) -> RunSummary:
        sid = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        self.hooks.fire_user_prompt(user_prompt)

        frozen_tools = self.tools.llm_schemas()
        pinned_messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        messages: list[dict[str, Any]] = list(pinned_messages)

        prev_core_hash: str | None = None
        prev_full_hash: str | None = None
        metrics_list: list[TurnMetrics] = []
        final_text = ""
        status = "completed"

        for turn_index in range(1, self.max_turns + 1):
            stable_history = messages[len(pinned_messages) :]
            core_hash = compute_core_prefix_hash(self.system_prompt, frozen_tools, pinned_messages)
            full_hash = compute_full_prefix_hash(
                self.system_prompt, frozen_tools, pinned_messages, stable_history
            )
            core_changed = prev_core_hash is not None and core_hash != prev_core_hash
            full_changed = prev_full_hash is not None and full_hash != prev_full_hash
            prev_core_hash = core_hash
            prev_full_hash = full_hash

            req = LLMRequest(
                system_prompt=self.system_prompt,
                tools=frozen_tools,
                messages=list(messages),
                turn_index=turn_index,
                core_prefix_hash=core_hash,
                full_prefix_hash=full_hash,
            )
            resp = self.llm.complete(req)
            messages.append({"role": "assistant", "content": resp.raw_content})

            tools_called = [tc.name for tc in resp.tool_calls]
            cost = estimate_cost_usd(resp.usage, self.pricing)
            turn_metric = TurnMetrics(
                turn_index=turn_index,
                core_prefix_hash=core_hash,
                core_prefix_changed=core_changed,
                full_prefix_hash=full_hash,
                full_prefix_changed=full_changed,
                usage=resp.usage,
                estimated_cost_usd=cost,
                latency_ms=resp.latency_ms,
                tools_called=tools_called,
            )
            metrics_list.append(turn_metric)
            if self.on_turn_metrics is not None:
                self.on_turn_metrics(turn_metric)

            if not resp.tool_calls:
                force_continue = self.hooks.fire_stop(messages)
                if force_continue:
                    messages.append({"role": "user", "content": force_continue})
                    continue
                final_text = resp.text
                break

            tool_results: list[dict[str, Any]] = []
            for call in resp.tool_calls:
                decision = self.hooks.fire_pre_tool(call)
                if not decision.allowed:
                    output = decision.reason or f"Permission denied ({decision.decision})"
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": output,
                        }
                    )
                    continue

                succeeded, output = self.tools.execute(call.name, call.input)
                self.hooks.fire_post_tool(call, succeeded, output)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": output,
                    }
                )
            messages.append({"role": "user", "content": tool_results})
        else:
            status = "max_turns_reached"

        total_in = sum(m.usage.input_tokens for m in metrics_list)
        total_out = sum(m.usage.output_tokens for m in metrics_list)
        total_cost = round(sum(m.estimated_cost_usd for m in metrics_list), 8)

        # Only report cache totals/rate when all turns provide real cache numbers (never fabricate).
        if metrics_list and all(
            m.usage.cache_hit_tokens is not None and m.usage.cache_miss_tokens is not None
            for m in metrics_list
        ):
            total_hit: int | None = sum(m.usage.cache_hit_tokens or 0 for m in metrics_list)
            total_miss: int | None = sum(m.usage.cache_miss_tokens or 0 for m in metrics_list)
            denom = (total_hit or 0) + (total_miss or 0)
            cache_hit_rate: float | None = (total_hit / denom) if denom > 0 else 0.0
        else:
            total_hit = None
            total_miss = None
            cache_hit_rate = None

        if len(metrics_list) <= 1:
            prefix_stable_rate = 1.0
        else:
            follow_turns = metrics_list[1:]
            stable_count = sum(1 for m in follow_turns if not m.core_prefix_changed)
            prefix_stable_rate = stable_count / len(follow_turns)

        return RunSummary(
            session_id=sid,
            status=status,
            turns=len(metrics_list),
            total_input_tokens=total_in,
            total_output_tokens=total_out,
            total_cache_hit_tokens=total_hit,
            total_cache_miss_tokens=total_miss,
            prefix_stable_rate=round(prefix_stable_rate, 4),
            cache_hit_rate=round(cache_hit_rate, 4) if cache_hit_rate is not None else None,
            total_cost_usd=total_cost,
            final_text=final_text,
            turn_metrics=metrics_list,
            pair_broken_count=verify_tool_pairs(messages),
        )
