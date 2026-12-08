"""Pure Summary-Compaction Benchmark (v0.2 / G2-B1).

36 turns x 3 strategies x 3 runs with NO oversized tool outputs (artifacts == 0),
forcing CacheStableStrategy to achieve savings strictly via staged summary compaction
(compaction_events > 0) while preserving Turn 1 hard constraints, earlier compacted
facts, and blocked_by_hook permission denials.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mini_harness.context import build_context_strategy
from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import LLMRequest, LLMResponse, PricingConfig, ToolCallRequest

EARLY_HARD_CONSTRAINT = "CONSTRAINT_TOKEN=SUMMARY_COMPACTION_MUST_KEEP_PINNED_GOAL"
EARLY_STEP_MARKER = "module_alpha_01.py"


@dataclass(frozen=True)
class SummaryBenchmarkResult:
    strategy: str
    runs: int
    turns: int
    median_in_tok: int
    min_in_tok: int
    max_in_tok: int
    median_prefix_stable_rate: float
    median_cache_hit_rate: float | None
    median_cost_usd: float
    success_rate: float
    broken_pairs: int
    externalized_artifacts: int
    compaction_min: int
    compaction_median: int
    compaction_max: int
    denial_preserved_rate: float


class SummaryAwareMockLLMClient(MockLLMClient):
    """Verifies on Turn 36 that Turn 1 hard constraint, early step marker, and denial survived."""

    def complete(self, request: LLMRequest) -> LLMResponse:
        resp = super().complete(request)
        if not resp.tool_calls and resp.text == "__CHECK_SUMMARY_INVARIANTS__":
            joined = "\n".join(str(m.get("content", "")) for m in request.messages)
            has_constraint = EARLY_HARD_CONSTRAINT in joined
            has_denial = "Permission denied" in joined
            has_early_step = EARLY_STEP_MARKER in joined
            parts = []
            if has_constraint:
                parts.append(f"OK:{EARLY_HARD_CONSTRAINT}")
            if has_denial:
                parts.append("OK:DENIAL_PRESERVED")
            if has_early_step:
                parts.append(f"OK:{EARLY_STEP_MARKER}")
            text = " | ".join(parts) if parts else "FAILED:CONTEXT_LOST"
            return LLMResponse(
                text=text,
                tool_calls=resp.tool_calls,
                raw_content=[{"type": "text", "text": text}],
                stop_reason=resp.stop_reason,
                usage=resp.usage,
                request_id=resp.request_id,
                latency_ms=resp.latency_ms,
            )
        return resp


def _setup_medium_workspace(workdir: Path) -> None:
    """Create medium-sized files (~1,400 chars each, well below artifact_threshold_chars=10000)."""
    for i in range(1, 36):
        name = EARLY_STEP_MARKER if i == 1 else f"module_step_{i:02d}.py"
        body = "\n".join(
            f"# step {i:02d} line {line:02d}: logic payload {'k' * 45}" for line in range(20)
        )
        (workdir / name).write_text(body, encoding="utf-8")


def _build_36_turn_medium_script() -> list[ScriptedTurn]:
    turns: list[ScriptedTurn] = []
    for t in range(1, 36):
        call_id = f"sum_call_{t:02d}"
        if t == 1:
            turns.append(
                ScriptedTurn(
                    text="Checking early module_alpha_01.py first.",
                    tool_calls=[
                        ToolCallRequest(id=call_id, name="read_file", input={"path": EARLY_STEP_MARKER})
                    ],
                    output_tokens=26,
                )
            )
        elif t == 8:
            turns.append(
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(id=call_id, name="read_file", input={"path": "../../etc/shadow"})
                    ],
                    output_tokens=22,
                )
            )
        else:
            turns.append(
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(
                            id=call_id, name="read_file", input={"path": f"module_step_{t:02d}.py"}
                        )
                    ],
                    output_tokens=24,
                )
            )
    turns.append(ScriptedTurn(text="__CHECK_SUMMARY_INVARIANTS__", output_tokens=32))
    return turns


def run_summary_benchmark(
    runs_per_strategy: int = 3,
    pricing: PricingConfig | None = None,
) -> list[SummaryBenchmarkResult]:
    strategies = ["full-history", "naive-truncate", "cache-stable"]
    results: list[SummaryBenchmarkResult] = []
    price_cfg = pricing or PricingConfig()

    def memory_provider(turn_index: int) -> str | None:
        if turn_index in (10, 20, 30):
            return f"Recalled hint at turn {turn_index}: keep tool schemas deterministic."
        return None

    prompt = (
        f"Audit 35 medium-sized modules sequentially. "
        f"Hard requirement: {EARLY_HARD_CONSTRAINT}."
    )

    for strat_name in strategies:
        in_toks: list[int] = []
        prefix_rates: list[float] = []
        hit_rates: list[float] = []
        costs: list[float] = []
        comp_counts: list[int] = []
        successes = 0
        denials_preserved = 0
        total_broken = 0
        last_ext = 0
        last_turns = 0

        for run_idx in range(runs_per_strategy):
            with tempfile.TemporaryDirectory(prefix=f"mh_sum_{strat_name}_{run_idx}_") as td:
                workdir = Path(td)
                _setup_medium_workspace(workdir)
                registry = ToolRegistry()
                register_builtin_tools(registry, workdir)
                hooks = HookManager()
                hooks.on_pre_tool(make_workspace_permission_hook(workdir))

                strategy = build_context_strategy(
                    strategy_name=strat_name,
                    artifacts_dir=workdir / ".artifacts",
                    artifact_threshold_chars=10000,  # Disable externalization to isolate summary compaction
                    soft_token_threshold=4000,
                    keep_recent_turns=3,
                    naive_max_tokens=4000,
                )
                llm = SummaryAwareMockLLMClient(_build_36_turn_medium_script())
                harness = AgentHarness(
                    llm=llm,
                    tools=registry,
                    hooks=hooks,
                    pricing=price_cfg,
                    max_turns=40,
                    context_strategy=strategy,
                    memory_provider=memory_provider,
                )
                summary = harness.run(prompt, session_id=f"sum_{strat_name}_{run_idx}")

                in_toks.append(summary.total_input_tokens)
                prefix_rates.append(summary.prefix_stable_rate)
                if summary.cache_hit_rate is not None:
                    hit_rates.append(summary.cache_hit_rate)
                costs.append(summary.total_cost_usd)
                comp_counts.append(strategy.stats.compaction_count)
                if (
                    summary.status == "completed"
                    and EARLY_HARD_CONSTRAINT in summary.final_text
                    and EARLY_STEP_MARKER in summary.final_text
                ):
                    successes += 1
                if "OK:DENIAL_PRESERVED" in summary.final_text:
                    denials_preserved += 1
                total_broken += summary.pair_broken_count
                last_ext = strategy.stats.externalized_count
                last_turns = summary.turns

        results.append(
            SummaryBenchmarkResult(
                strategy=strat_name,
                runs=runs_per_strategy,
                turns=last_turns,
                median_in_tok=int(statistics.median(in_toks)),
                min_in_tok=min(in_toks),
                max_in_tok=max(in_toks),
                median_prefix_stable_rate=round(float(statistics.median(prefix_rates)), 4),
                median_cache_hit_rate=round(float(statistics.median(hit_rates)), 4) if hit_rates else None,
                median_cost_usd=round(float(statistics.median(costs)), 6),
                success_rate=round(successes / runs_per_strategy, 4),
                broken_pairs=total_broken,
                externalized_artifacts=last_ext,
                compaction_min=min(comp_counts),
                compaction_median=int(statistics.median(comp_counts)),
                compaction_max=max(comp_counts),
                denial_preserved_rate=round(denials_preserved / runs_per_strategy, 4),
            )
        )

    return results


def format_markdown_table(results: list[SummaryBenchmarkResult]) -> str:
    header = (
        "| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | "
        "median_cost_usd | success_rate | denial_preserved | broken_pairs | artifacts | compactions (min/med/max) |"
    )
    sep = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    rows = [header, sep]
    for r in results:
        hit_str = f"{r.median_cache_hit_rate:.2%}" if r.median_cache_hit_rate is not None else "N/A"
        rows.append(
            f"| {r.strategy} | {r.runs} | {r.turns} | {r.median_in_tok} | "
            f"{r.median_prefix_stable_rate:.2%} | {hit_str} | {r.median_cost_usd:.6f} | "
            f"{r.success_rate:.2%} | {r.denial_preserved_rate:.2%} | {r.broken_pairs} | "
            f"{r.externalized_artifacts} | {r.compaction_min}/{r.compaction_median}/{r.compaction_max} |"
        )
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mini-harness v0.2 pure summary-compaction benchmark")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--json", dest="as_json", action="store_true")
    args = parser.parse_args(argv)

    results = run_summary_benchmark(runs_per_strategy=args.runs)
    if args.as_json:
        payload: dict[str, Any] = {
            "mode": "mock_lcp_summary_only",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "pricing_usd_per_1m": {"cache_hit": 0.028, "cache_miss": 0.28, "output": 0.42},
            "results": [r.__dict__ for r in results],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_markdown_table(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
