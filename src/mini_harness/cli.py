"""CLI entrypoint freezing run / resume / resolve / stats contracts (docs/04 §5)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from mini_harness.context import build_context_strategy
from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, AnthropicLLMClient, MockLLMClient, ScriptedTurn
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import RunSummary, ToolCallRequest, TurnMetrics


def format_turn_line(m: TurnMetrics) -> str:
    hit_str = str(m.usage.cache_hit_tokens) if m.usage.cache_hit_tokens is not None else "N/A"
    miss_str = str(m.usage.cache_miss_tokens) if m.usage.cache_miss_tokens is not None else "N/A"
    tools_str = ",".join(m.tools_called) if m.tools_called else "-"
    return (
        f"turn={m.turn_index} | core_hash={m.core_prefix_hash[:8]} | "
        f"core_changed={int(m.core_prefix_changed)} | full_hash={m.full_prefix_hash[:8]} | "
        f"in_tok={m.usage.input_tokens} | out_tok={m.usage.output_tokens} | "
        f"cache_hit={hit_str} | cache_miss={miss_str} | "
        f"cost_usd={m.estimated_cost_usd:.6f} | latency_ms={m.latency_ms} | "
        f"tools_called={tools_str}"
    )


def format_summary_line(s: RunSummary) -> str:
    hit_rate = f"{s.cache_hit_rate:.2%}" if s.cache_hit_rate is not None else "N/A"
    return (
        f"session_id={s.session_id} | status={s.status} | turns={s.turns} | "
        f"total_in={s.total_input_tokens} | total_out={s.total_output_tokens} | "
        f"prefix_stable_rate={s.prefix_stable_rate:.2%} | cache_hit_rate={hit_rate} | "
        f"total_cost_usd={s.total_cost_usd:.6f}"
    )


def format_stats_table(strategy: str, summary: RunSummary, as_json: bool = False) -> str:
    row = {
        "strategy": strategy,
        "runs": 1,
        "median_in_tok": summary.total_input_tokens,
        "prefix_stable_rate": summary.prefix_stable_rate,
        "cache_hit_rate": summary.cache_hit_rate,
        "median_cost_usd": summary.total_cost_usd,
        "success_rate": 1.0 if summary.status == "completed" else 0.0,
        "broken_pairs": summary.pair_broken_count,
        "dup_side_effects": 0,
        "lost_results": 0,
    }
    if as_json:
        return json.dumps(row, ensure_ascii=False, indent=2)
    hit_rate = f"{summary.cache_hit_rate:.2%}" if summary.cache_hit_rate is not None else "N/A"
    header = (
        "| strategy | runs | median_in_tok | prefix_stable_rate | cache_hit_rate | "
        "median_cost_usd | success_rate | broken_pairs | dup_side_effects | lost_results |"
    )
    sep = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    line = (
        f"| {row['strategy']} | {row['runs']} | {row['median_in_tok']} | "
        f"{row['prefix_stable_rate']:.2%} | {hit_rate} | {row['median_cost_usd']:.6f} | "
        f"{row['success_rate']:.2%} | {row['broken_pairs']} | "
        f"{row['dup_side_effects']} | {row['lost_results']} |"
    )
    return "\n".join([header, sep, line])


def _default_mock_client() -> MockLLMClient:
    return MockLLMClient(
        [
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(id="call_mock_1", name="glob", input={"pattern": "*.md"})
                ],
                output_tokens=20,
            ),
            ScriptedTurn(
                text="Baseline mock run completed.",
                output_tokens=24,
            ),
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mini-harness", description="mini-harness CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run an agent task")
    p_run.add_argument("prompt", type=str)
    p_run.add_argument("--strategy", default="full-history", choices=["full-history", "naive-truncate", "cache-stable"])
    p_run.add_argument("--workdir", default=".")
    p_run.add_argument("--db", default=None)
    p_run.add_argument("--mock", action="store_true", help="Use deterministic MockLLMClient")
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--max-turns", type=int, default=20)

    p_resume = sub.add_parser("resume", help="Resume a persisted session (implemented in v0.3)")
    p_resume.add_argument("session_id", type=str)
    p_resume.add_argument("--db", default="mini_harness.db")

    p_resolve = sub.add_parser("resolve", help="Resolve an unknown/waiting_human tool call (implemented in v0.3)")
    p_resolve.add_argument("session_id", type=str)
    p_resolve.add_argument("call_id", type=str)
    group = p_resolve.add_mutually_exclusive_group(required=True)
    group.add_argument("--as", dest="resolve_as", choices=["succeeded", "failed"])
    group.add_argument("--retry", action="store_true")
    p_resolve.add_argument("--note", default="")
    p_resolve.add_argument("--db", default="mini_harness.db")

    p_stats = sub.add_parser("stats", help="Show run metrics table")
    p_stats.add_argument("session_id", nargs="?", default="mock-demo")
    p_stats.add_argument("--db", default=None)
    p_stats.add_argument("--json", dest="as_json", action="store_true")
    p_stats.add_argument("--mock-demo", action="store_true", help="Run a deterministic mock session and print stats")

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=False)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        workdir = Path(args.workdir).resolve()
        registry = ToolRegistry()
        register_builtin_tools(registry, workdir)
        hooks = HookManager()
        hooks.on_pre_tool(make_workspace_permission_hook(workdir))

        llm = _default_mock_client() if args.mock else AnthropicLLMClient(model=args.model)
        strategy = build_context_strategy(
            strategy_name=args.strategy,
            artifacts_dir=workdir / ".artifacts",
        )
        harness = AgentHarness(
            llm=llm,
            tools=registry,
            hooks=hooks,
            max_turns=args.max_turns,
            on_turn_metrics=lambda m: print(format_turn_line(m)),
            context_strategy=strategy,
        )
        summary = harness.run(args.prompt)
        print(format_summary_line(summary))
        if summary.final_text:
            print(summary.final_text)
        return 0 if summary.status == "completed" else 1

    if args.command == "resume":
        print(
            f"session_id={args.session_id} | error=SQLite persistence and resume arrive in v0.3 (G3)",
            file=sys.stderr,
        )
        return 2

    if args.command == "resolve":
        decision = "retry" if args.retry else args.resolve_as
        print(
            f"session_id={args.session_id} | call_id={args.call_id} | decision={decision} | "
            "error=SQLite persistence and resolve arrive in v0.3 (G3)",
            file=sys.stderr,
        )
        return 2

    if args.command == "stats":
        if args.mock_demo or args.db is None:
            workdir = Path(".").resolve()
            registry = ToolRegistry()
            register_builtin_tools(registry, workdir)
            harness = AgentHarness(llm=_default_mock_client(), tools=registry)
            summary = harness.run("stats demo")
            print(format_stats_table("full-history", summary, as_json=args.as_json))
            return 0
        print(
            f"session_id={args.session_id} | error=SQLite stats lookup arrives in v0.3 (G3)",
            file=sys.stderr,
        )
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
