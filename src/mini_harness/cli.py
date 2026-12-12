"""CLI entrypoint implementing run / resume / resolve / stats contracts (docs/04 §5)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from mini_harness import __version__
from mini_harness.context import build_context_strategy
from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import (
    AgentHarness,
    AnthropicLLMClient,
    LLMClient,
    MockLLMClient,
    RetryPolicy,
    RetryingLLMClient,
    ScriptedTurn,
)
from mini_harness.storage import InvalidStateTransitionError, SQLiteStore
from mini_harness.tools import BackgroundTaskManager, ToolRegistry, register_builtin_tools
from mini_harness.types import ResumeInfo, RunSummary, ToolCallRequest, TurnMetrics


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


def format_resume_line(info: ResumeInfo) -> str:
    return (
        f"session_id={info.session_id} | loaded_checkpoint_seq={info.loaded_checkpoint_seq} | "
        f"replayed_events={info.replayed_events} | pending_tool_calls={info.pending_tool_calls} | "
        f"unknown_unsafe_calls={len(info.unknown_unsafe_calls)} | resume_ms={info.resume_ms:.2f}"
    )


def format_stats_row(row: dict[str, Any], as_json: bool = False) -> str:
    if as_json:
        return json.dumps(row, ensure_ascii=False, indent=2)
    hit_rate = f"{row['cache_hit_rate']:.2%}" if row["cache_hit_rate"] is not None else "N/A"

    def opt(value: Any) -> str:
        return "N/A" if value is None else str(value)

    header = (
        "| strategy | runs | median_in_tok | prefix_stable_rate | cache_hit_rate | "
        "median_cost_usd | success_rate | broken_pairs | dup_side_effects | lost_results |"
    )
    sep = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    line = (
        f"| {row['strategy']} | {row['runs']} | {row['median_in_tok']} | "
        f"{row['prefix_stable_rate']:.2%} | {hit_rate} | {row['median_cost_usd']:.6f} | "
        f"{row['success_rate']:.2%} | {opt(row.get('broken_pairs'))} | "
        f"{opt(row.get('dup_side_effects'))} | {opt(row.get('lost_results'))} |"
    )
    return "\n".join([header, sep, line])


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
        # M4: single-run summary has no execution-level duplicate/lost counter; do not fake 0.
        "dup_side_effects": None,
        "lost_results": None,
    }
    return format_stats_row(row, as_json=as_json)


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


def _retry_policy_from_args(args: argparse.Namespace) -> RetryPolicy:
    return RetryPolicy(
        max_retries=args.llm_max_retries,
        base_delay_s=args.llm_base_delay,
        max_delay_s=args.llm_max_delay,
        jitter_ratio=args.llm_jitter_ratio,
    )


def _with_retry(llm: LLMClient, args: argparse.Namespace) -> RetryingLLMClient:
    """Wrap both Mock and real providers with the same bounded 429/529 policy."""
    return RetryingLLMClient(llm, _retry_policy_from_args(args))


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:  # pragma: no cover - argparse renders this
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {parsed}")
    return parsed


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:  # pragma: no cover - argparse renders this
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {parsed}")
    return parsed


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:  # pragma: no cover - argparse renders this
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"must be > 0, got {parsed}")
    return parsed


def _ratio(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:  # pragma: no cover - argparse renders this
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from exc
    if not 0.0 <= parsed <= 1.0:
        raise argparse.ArgumentTypeError(f"must be in [0, 1], got {parsed}")
    return parsed


def _add_v04_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-concurrency",
        type=_positive_int,
        default=4,
        help="Max simultaneously running background commands",
    )
    parser.add_argument(
        "--max-pending",
        type=_positive_int,
        default=8,
        help="Bounded background queue size (backpressure)",
    )
    parser.add_argument(
        "--llm-max-retries",
        type=_non_negative_int,
        default=4,
        help="Max 429/529 retries (0 disables)",
    )
    parser.add_argument(
        "--llm-base-delay", type=_positive_float, default=0.5, help="Base backoff delay in seconds"
    )
    parser.add_argument(
        "--llm-max-delay", type=_positive_float, default=8.0, help="Max backoff delay cap in seconds"
    )
    parser.add_argument(
        "--llm-jitter-ratio", type=_ratio, default=0.5, help="Jitter ratio in [0, 1]"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mini-harness", description="mini-harness CLI")
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run an agent task")
    p_run.add_argument("prompt", type=str)
    p_run.add_argument(
        "--strategy",
        default="full-history",
        choices=["full-history", "naive-truncate", "cache-stable"],
    )
    p_run.add_argument("--workdir", default=".")
    p_run.add_argument("--db", default=None)
    p_run.add_argument("--session-id", default=None)
    p_run.add_argument("--mock", action="store_true", help="Use deterministic MockLLMClient")
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--max-turns", type=int, default=20)
    _add_v04_args(p_run)

    p_resume = sub.add_parser("resume", help="Resume a persisted SQLite session")
    p_resume.add_argument("session_id", type=str)
    p_resume.add_argument("--db", default="mini_harness.db")
    p_resume.add_argument("--mock", action="store_true", help="Use deterministic MockLLMClient")
    p_resume.add_argument("--model", default=None)
    p_resume.add_argument("--max-turns", type=int, default=20)
    _add_v04_args(p_resume)

    p_resolve = sub.add_parser("resolve", help="Resolve an unknown/waiting_human tool call")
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
    p_stats.add_argument(
        "--mock-demo", action="store_true", help="Run a deterministic mock session and print stats"
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=False)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        workdir = Path(args.workdir).resolve()
        manager = BackgroundTaskManager(
            max_concurrency=args.max_concurrency,
            max_pending=args.max_pending,
            workdir=workdir,
        )
        try:
            registry = ToolRegistry()
            register_builtin_tools(registry, workdir, background_manager=manager)
            hooks = HookManager()
            hooks.on_pre_tool(make_workspace_permission_hook(workdir))

            base_llm: LLMClient = (
                _default_mock_client() if args.mock else AnthropicLLMClient(model=args.model)
            )
            llm = _with_retry(base_llm, args)
            strategy = build_context_strategy(
                strategy_name=args.strategy,
                artifacts_dir=workdir / ".artifacts",
            )
            store = SQLiteStore(args.db) if args.db else None
            harness = AgentHarness(
                llm=llm,
                tools=registry,
                hooks=hooks,
                max_turns=args.max_turns,
                on_turn_metrics=lambda m: print(format_turn_line(m)),
                context_strategy=strategy,
                store=store,
                workdir=workdir,
                model_name=args.model or ("mock" if args.mock else "anthropic"),
                provider_name="mock" if args.mock else "anthropic",
            )
            summary = harness.run(args.prompt, session_id=args.session_id)
        finally:
            manager.shutdown(wait=True)
        print(format_summary_line(summary))
        if summary.status == "waiting_human":
            for wc in summary.waiting_calls:
                print(
                    f"waiting_human | call_id={wc['call_id']} | tool={wc['tool_name']} | "
                    f"status={wc['status']} | reason={wc.get('error_text') or wc.get('result_text') or 'human decision required'} | hint=mini-harness resolve {summary.session_id} {wc['call_id']} --as succeeded|failed|--retry",
                    file=sys.stderr,
                )
            return 3
        if summary.final_text:
            print(summary.final_text)
        return 0 if summary.status == "completed" else 1

    if args.command == "resume":
        db_path = Path(args.db)
        if not db_path.exists():
            print(f"session_id={args.session_id} | error=DB not found: {db_path}", file=sys.stderr)
            return 2
        store = SQLiteStore(db_path)
        sess = store.get_session(args.session_id)
        if sess is None:
            print(f"session_id={args.session_id} | error=session not found", file=sys.stderr)
            return 2
        workdir = Path(str(sess["workdir"])).resolve()
        manager = BackgroundTaskManager(
            max_concurrency=args.max_concurrency,
            max_pending=args.max_pending,
            workdir=workdir,
        )
        try:
            registry = ToolRegistry()
            register_builtin_tools(registry, workdir, background_manager=manager)
            hooks = HookManager()
            hooks.on_pre_tool(make_workspace_permission_hook(workdir))
            strategy = build_context_strategy(
                strategy_name=str(sess["strategy"]),
                artifacts_dir=workdir / ".artifacts",
            )
            base_llm: LLMClient = (
                MockLLMClient([ScriptedTurn(text="Resumed mock session completed.")])
                if args.mock
                else AnthropicLLMClient(model=args.model or str(sess["model"]))
            )
            llm = _with_retry(base_llm, args)
            harness = AgentHarness(
                llm=llm,
                tools=registry,
                hooks=hooks,
                max_turns=args.max_turns,
                on_turn_metrics=lambda m: print(format_turn_line(m)),
                context_strategy=strategy,
                store=store,
                workdir=workdir,
                model_name=str(sess["model"]),
                provider_name="mock" if args.mock else "anthropic",
            )
            summary = harness.resume(args.session_id)
        finally:
            manager.shutdown(wait=True)
        if summary.resume_info is not None:
            print(format_resume_line(summary.resume_info))
        print(format_summary_line(summary))
        if summary.status == "waiting_human":
            for wc in summary.waiting_calls:
                print(
                    f"waiting_human | call_id={wc['call_id']} | tool={wc['tool_name']} | "
                    f"status={wc['status']} | reason={wc.get('error_text') or wc.get('result_text') or 'human decision required'} | hint=mini-harness resolve {summary.session_id} {wc['call_id']} --as succeeded|failed|--retry",
                    file=sys.stderr,
                )
            return 3
        if summary.final_text:
            print(summary.final_text)
        return 0 if summary.status == "completed" else 1

    if args.command == "resolve":
        db_path = Path(args.db)
        if not db_path.exists():
            print(
                f"session_id={args.session_id} | call_id={args.call_id} | error=DB not found: {db_path}",
                file=sys.stderr,
            )
            return 2
        store = SQLiteStore(db_path)
        decision = "retry" if args.retry else args.resolve_as
        try:
            outcome = store.record_human_resolution(
                session_id=args.session_id,
                call_id=args.call_id,
                decision=decision,
                note=args.note,
            )
        except (KeyError, ValueError, InvalidStateTransitionError) as exc:
            print(
                f"session_id={args.session_id} | call_id={args.call_id} | error={exc}",
                file=sys.stderr,
            )
            return 2
        print(
            f"session_id={outcome.session_id} | call_id={outcome.call_id} | "
            f"tool_name={outcome.tool_name} | prev_status={outcome.prev_status} | "
            f"new_status={outcome.new_status} | decision={outcome.decision} | "
            f"audit_event_seq={outcome.audit_event_seq} | next_action={outcome.next_action}"
        )
        return 0

    if args.command == "stats":
        if args.mock_demo or args.db is None:
            workdir = Path(".").resolve()
            registry = ToolRegistry()
            register_builtin_tools(registry, workdir)
            harness = AgentHarness(llm=_default_mock_client(), tools=registry)
            summary = harness.run("stats demo")
            print(format_stats_table("full-history", summary, as_json=args.as_json))
            return 0
        db_path = Path(args.db)
        if not db_path.exists():
            print(f"session_id={args.session_id} | error=DB not found: {db_path}", file=sys.stderr)
            return 2
        store = SQLiteStore(db_path)
        row = store.get_session_stats(args.session_id)
        if row is None:
            print(f"session_id={args.session_id} | error=session not found", file=sys.stderr)
            return 2
        print(format_stats_row(row, as_json=args.as_json))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
