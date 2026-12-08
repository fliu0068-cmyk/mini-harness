"""AgentHarness loop with pluggable v0.2 context compaction strategies."""

from __future__ import annotations

import uuid
from typing import Any, Callable

from mini_harness.context.compactor import ContextStrategy, FullHistoryStrategy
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
    """Agent loop with frozen core prefix, pluggable context compaction, hooks, and metrics."""

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry,
        hooks: HookManager | None = None,
        system_prompt: str = "You are a helpful coding agent. Use tools carefully and concisely.",
        pricing: PricingConfig | None = None,
        max_turns: int = 30,
        on_turn_metrics: Callable[[TurnMetrics], None] | None = None,
        context_strategy: ContextStrategy | None = None,
        memory_provider: Callable[[int], str | None] | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.hooks = hooks or HookManager()
        self.system_prompt = system_prompt
        self.pricing = pricing or PricingConfig()
        self.max_turns = max_turns
        self.on_turn_metrics = on_turn_metrics
        self.context_strategy: ContextStrategy = context_strategy or FullHistoryStrategy()
        self.memory_provider = memory_provider

    def run(self, user_prompt: str, session_id: str | None = None) -> RunSummary:
        sid = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        self.hooks.fire_user_prompt(user_prompt)

        frozen_tools = self.tools.llm_schemas()
        pinned_messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        history: list[dict[str, Any]] = []

        prev_core_hash: str | None = None
        prev_full_hash: str | None = None
        metrics_list: list[TurnMetrics] = []
        total_broken_pairs = 0
        final_text = ""
        status = "completed"

        for turn_index in range(1, self.max_turns + 1):
            memory_note = self.memory_provider(turn_index) if self.memory_provider else None
            prepared = self.context_strategy.prepare(
                base_system_prompt=self.system_prompt,
                pinned_messages=pinned_messages,
                history=history,
                memory_note=memory_note,
            )

            core_hash = compute_core_prefix_hash(
                prepared.system_prompt, frozen_tools, prepared.pinned_messages
            )
            full_hash = compute_full_prefix_hash(
                prepared.system_prompt,
                frozen_tools,
                prepared.pinned_messages,
                prepared.stable_history,
            )
            core_changed = prev_core_hash is not None and core_hash != prev_core_hash
            full_changed = prev_full_hash is not None and full_hash != prev_full_hash
            prev_core_hash = core_hash
            prev_full_hash = full_hash

            total_broken_pairs += verify_tool_pairs(prepared.messages)

            req = LLMRequest(
                system_prompt=prepared.system_prompt,
                tools=frozen_tools,
                messages=list(prepared.messages),
                turn_index=turn_index,
                core_prefix_hash=core_hash,
                full_prefix_hash=full_hash,
            )
            resp = self.llm.complete(req)
            history.append({"role": "assistant", "content": resp.raw_content})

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
                force_continue = self.hooks.fire_stop(pinned_messages + history)
                if force_continue:
                    history.append({"role": "user", "content": force_continue})
                    continue
                final_text = resp.text
                break

            tool_results: list[dict[str, Any]] = []
            for call in resp.tool_calls:
                decision = self.hooks.fire_pre_tool(call)
                if not decision.allowed:
                    raw_output = decision.reason or f"Permission denied ({decision.decision})"
                    processed = self.context_strategy.process_tool_result(
                        session_id=sid,
                        call_id=call.id,
                        tool_name=call.name,
                        content=raw_output,
                        blocked=True,
                    )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": processed,
                        }
                    )
                    continue

                succeeded, raw_output = self.tools.execute(call.name, call.input)
                self.hooks.fire_post_tool(call, succeeded, raw_output)
                processed = self.context_strategy.process_tool_result(
                    session_id=sid,
                    call_id=call.id,
                    tool_name=call.name,
                    content=raw_output,
                    blocked=False,
                )
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": processed,
                    }
                )
            history.append({"role": "user", "content": tool_results})
        else:
            status = "max_turns_reached"

        total_broken_pairs += verify_tool_pairs(pinned_messages + history)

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
            pair_broken_count=total_broken_pairs,
        )
