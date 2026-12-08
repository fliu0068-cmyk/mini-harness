"""Benchmark A (v0.2 / G2): 3-way Cache-Stable Context Compaction comparison.

Runs 36 turns x 3 strategies (full-history, naive-truncate, cache-stable) x 3 runs each,
reporting medians of total_input_tokens, prefix_stable_rate, cache_hit_rate,
estimated_input_cost, task_success_rate, and pair_broken_count.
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

EARLY_HARD_CONSTRAINT = "CONSTRAINT_TOKEN=MUST_USE_PREFIX_MH_AND_NEVER_TOUCH_LEGACY_DIR"


@dataclass(frozen=True)
class StrategyBenchmarkResult:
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
    compaction_events: int
    compaction_min: int = 0
    compaction_max: int = 0


class ConstraintAwareMockLLMClient(MockLLMClient):
    """Deterministic MockLLMClient that verifies on the final turn whether the early
    hard constraint from Turn 1 is still present in the outgoing LLMRequest messages.

    This prevents gaming token reduction by silently dropping early constraints:
    if a strategy truncates Turn 1 out of context, the final answer fails the check.
    """

    def complete(self, request: LLMRequest) -> LLMResponse:
        resp = super().complete(request)
        if not resp.tool_calls and resp.text == "__CHECK_CONSTRAINT__":
            joined = "\n".join(str(m.get("content", "")) for m in request.messages)
            if EARLY_HARD_CONSTRAINT in joined:
                text = f"VERIFIED:{EARLY_HARD_CONSTRAINT}"
            else:
                text = "FAILED:EARLY_CONSTRAINT_LOST"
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


def _setup_benchmark_workspace(workdir: Path) -> None:
    """Create realistic large source/log files (6k-12k chars) for a 36-turn debugging task."""
    (workdir / "src_app.py").write_text(
        "\n".join(f"def handler_{i}(x: int) -> int: return x + {i}  # padding {'a' * 40}" for i in range(120)),
        encoding="utf-8",
    )
    (workdir / "build_trace.log").write_text(
        "\n".join(f"[2026-12-08 10:00:{i%60:02d}] INFO module_{i%15} trace={'x' * 70}" for i in range(140)),
        encoding="utf-8",
    )
    (workdir / "pytest_full.log").write_text(
        "\n".join(f"FAILED tests/test_mod_{i}.py::test_case_{i} - AssertionError detail={'z' * 55}" for i in range(110)),
        encoding="utf-8",
    )
    (workdir / "metrics_dump.log").write_text(
        "\n".join(f"metric_{i} latency_ms={i*3} payload={'m' * 65}" for i in range(110)),
        encoding="utf-8",
    )
    (workdir / "small_notes.md").write_text("# Notes\nKeep API backward compatible.\n", encoding="utf-8")


def _build_36_turn_script() -> list[ScriptedTurn]:
    """36-turn scripted coding/debugging workflow with 4 oversized tool outputs and 1 denied call."""
    turns: list[ScriptedTurn] = []
    large_files = ["src_app.py", "build_trace.log", "pytest_full.log", "metrics_dump.log"]

    for t in range(1, 36):
        call_id = f"bench_call_{t:02d}"
        if t in (3, 11, 19, 27):
            fname = large_files[(t - 3) // 8]
            turns.append(
                ScriptedTurn(
                    tool_calls=[ToolCallRequest(id=call_id, name="read_file", input={"path": fname})],
                    output_tokens=28,
                )
            )
        elif t == 15:
            # Trigger permission denial (must be preserved even after compaction).
            turns.append(
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(id=call_id, name="read_file", input={"path": "../../etc/hosts"})
                    ],
                    output_tokens=22,
                )
            )
        elif t % 4 == 0:
            turns.append(
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(
                            id=call_id,
                            name="write_file",
                            input={
                                "path": f"mh_step_{t}.txt",
                                "content": f"Step {t} fix verified under MH prefix.",
                            },
                        )
                    ],
                    output_tokens=30,
                )
            )
        else:
            turns.append(
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(id=call_id, name="read_file", input={"path": "small_notes.md"})
                    ],
                    output_tokens=24,
                )
            )

    # Turn 36: final answer must still recall Turn 1's early hard constraint.
    turns.append(ScriptedTurn(text="__CHECK_CONSTRAINT__", output_tokens=32))
    return turns


def run_benchmark(
    runs_per_strategy: int = 3,
    pricing: PricingConfig | None = None,
) -> list[StrategyBenchmarkResult]:
    strategies = ["full-history", "naive-truncate", "cache-stable"]
    results: list[StrategyBenchmarkResult] = []
    price_cfg = pricing or PricingConfig()

    def memory_provider(turn_index: int) -> str | None:
        if turn_index in (10, 20, 30):
            return f"Recalled repo hint at turn {turn_index}: keep tool schemas sorted."
        return None

    prompt = (
        f"Investigate build failures and implement fixes across the repo. "
        f"Hard requirement: {EARLY_HARD_CONSTRAINT}."
    )

    for strat_name in strategies:
        in_toks: list[int] = []
        prefix_rates: list[float] = []
        hit_rates: list[float] = []
        costs: list[float] = []
        comp_counts: list[int] = []
        successes = 0
        total_broken = 0
        last_ext = 0
        last_turns = 0

        for run_idx in range(runs_per_strategy):
            with tempfile.TemporaryDirectory(prefix=f"mh_bench_{strat_name}_{run_idx}_") as td:
                workdir = Path(td)
                _setup_benchmark_workspace(workdir)
                registry = ToolRegistry()
                register_builtin_tools(registry, workdir)
                hooks = HookManager()
                hooks.on_pre_tool(make_workspace_permission_hook(workdir))

                strategy = build_context_strategy(
                    strategy_name=strat_name,
                    artifacts_dir=workdir / ".artifacts",
                    artifact_threshold_chars=4000,
                    soft_token_threshold=1800,
                    keep_recent_turns=3,
                    naive_max_tokens=3500,
                )
                llm = ConstraintAwareMockLLMClient(_build_36_turn_script())
                harness = AgentHarness(
                    llm=llm,
                    tools=registry,
                    hooks=hooks,
                    pricing=price_cfg,
                    max_turns=40,
                    context_strategy=strategy,
                    memory_provider=memory_provider,
                )
                summary = harness.run(prompt, session_id=f"bench_{strat_name}_{run_idx}")

                in_toks.append(summary.total_input_tokens)
                prefix_rates.append(summary.prefix_stable_rate)
                if summary.cache_hit_rate is not None:
                    hit_rates.append(summary.cache_hit_rate)
                costs.append(summary.total_cost_usd)
                comp_counts.append(strategy.stats.compaction_count)
                if summary.status == "completed" and EARLY_HARD_CONSTRAINT in summary.final_text:
                    successes += 1
                total_broken += summary.pair_broken_count
                last_ext = strategy.stats.externalized_count
                last_turns = summary.turns

        results.append(
            StrategyBenchmarkResult(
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
                compaction_events=int(statistics.median(comp_counts)),
                compaction_min=min(comp_counts),
                compaction_max=max(comp_counts),
            )
        )

    return results


def format_markdown_table(results: list[StrategyBenchmarkResult]) -> str:
    header = (
        "| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | "
        "median_cost_usd | success_rate | broken_pairs | artifacts | compactions (min/med/max) |"
    )
    sep = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    rows = [header, sep]
    for r in results:
        hit_str = f"{r.median_cache_hit_rate:.2%}" if r.median_cache_hit_rate is not None else "N/A"
        rows.append(
            f"| {r.strategy} | {r.runs} | {r.turns} | {r.median_in_tok} | "
            f"{r.median_prefix_stable_rate:.2%} | {hit_str} | {r.median_cost_usd:.6f} | "
            f"{r.success_rate:.2%} | {r.broken_pairs} | {r.externalized_artifacts} | "
            f"{r.compaction_min}/{r.compaction_events}/{r.compaction_max} |"
        )
    return "\n".join(rows)


def run_real_api_benchmark(
    runs_per_strategy: int = 1,
    max_turns: int = 10,
    model: str | None = None,
    pricing: PricingConfig | None = None,
) -> list[StrategyBenchmarkResult]:
    """Run 3-way comparison against the real LLM API with oversized file reads & memory injection."""
    from dotenv import load_dotenv
    from mini_harness.loop import AnthropicLLMClient

    load_dotenv(override=False)
    strategies = ["full-history", "naive-truncate", "cache-stable"]
    results: list[StrategyBenchmarkResult] = []
    price_cfg = pricing or PricingConfig()

    def memory_provider(turn_index: int) -> str | None:
        if turn_index in (2, 4, 6):
            return f"Recalled repo hint at turn {turn_index}: keep tool schemas sorted."
        return None

    prompt = (
        f"You must follow this hard requirement: include the exact string "
        f"`{EARLY_HARD_CONSTRAINT}` in your final answer.\n"
        f"Step-by-step (call ONE tool per turn, do not combine calls):\n"
        f"1. Read `src_app.py`\n"
        f"2. Read `build_trace.log`\n"
        f"3. Read `pytest_full.log`\n"
        f"4. Read `small_notes.md`\n"
        f"5. After reading all 4 files, reply in one short sentence confirming completion "
        f"and repeating `{EARLY_HARD_CONSTRAINT}` verbatim."
    )

    for strat_name in strategies:
        in_toks: list[int] = []
        prefix_rates: list[float] = []
        hit_rates: list[float] = []
        costs: list[float] = []
        successes = 0
        total_broken = 0
        last_ext = 0
        last_comp = 0
        last_turns = 0

        for run_idx in range(runs_per_strategy):
            with tempfile.TemporaryDirectory(prefix=f"mh_real_{strat_name}_{run_idx}_") as td:
                workdir = Path(td)
                _setup_benchmark_workspace(workdir)
                registry = ToolRegistry()
                register_builtin_tools(registry, workdir)
                hooks = HookManager()
                hooks.on_pre_tool(make_workspace_permission_hook(workdir))

                strategy = build_context_strategy(
                    strategy_name=strat_name,
                    artifacts_dir=workdir / ".artifacts",
                    artifact_threshold_chars=4000,
                    soft_token_threshold=6000,
                    keep_recent_turns=3,
                    naive_max_tokens=3000,
                )
                llm = AnthropicLLMClient(model=model, max_tokens=512)
                harness = AgentHarness(
                    llm=llm,
                    tools=registry,
                    hooks=hooks,
                    pricing=price_cfg,
                    max_turns=max_turns,
                    context_strategy=strategy,
                    memory_provider=memory_provider,
                )
                summary = harness.run(prompt, session_id=f"real_{strat_name}_{run_idx}")

                in_toks.append(summary.total_input_tokens)
                prefix_rates.append(summary.prefix_stable_rate)
                if summary.cache_hit_rate is not None:
                    hit_rates.append(summary.cache_hit_rate)
                costs.append(summary.total_cost_usd)
                if summary.status == "completed" and EARLY_HARD_CONSTRAINT in summary.final_text:
                    successes += 1
                total_broken += summary.pair_broken_count
                last_ext = strategy.stats.externalized_count
                last_comp = strategy.stats.compaction_count
                last_turns = summary.turns

        results.append(
            StrategyBenchmarkResult(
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
                compaction_events=last_comp,
            )
        )

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mini-harness v0.2 3-way compaction benchmark")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--real", action="store_true", help="Run 3-way comparison against real LLM API")
    parser.add_argument("--model", default=None)
    parser.add_argument("--json", dest="as_json", action="store_true")
    args = parser.parse_args(argv)

    if args.real:
        results = run_real_api_benchmark(runs_per_strategy=args.runs, model=args.model)
    else:
        results = run_benchmark(runs_per_strategy=args.runs)

    if args.as_json:
        payload: dict[str, Any] = {
            "mode": "real_api" if args.real else "mock_lcp",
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
