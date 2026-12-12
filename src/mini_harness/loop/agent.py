"""AgentHarness loop with v0.2 context compaction and v0.3 crash-consistent SQLite resume."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from mini_harness.context.compactor import CacheStableStrategy, ContextStrategy, FullHistoryStrategy
from mini_harness.hooks.manager import HookManager
from mini_harness.loop.llm import LLMClient
from mini_harness.storage.faults import FaultInjector
from mini_harness.storage.sqlite_store import TERMINAL_TOOL_STATUSES, SQLiteStore
from mini_harness.tools.base import ToolRegistry
from mini_harness.types import (
    LLMRequest,
    PricingConfig,
    ResumeInfo,
    RunSummary,
    ToolCallRequest,
    TurnMetrics,
    canonical_json,
    compute_core_prefix_hash,
    compute_full_prefix_hash,
    estimate_cost_usd,
    sha256_hex,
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
    """Agent loop with frozen core prefix, context compaction, hooks, and optional SQLite resume."""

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
        store: SQLiteStore | None = None,
        fault_injector: FaultInjector | None = None,
        workdir: Path | None = None,
        model_name: str = "mock",
        provider_name: str = "mock",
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
        self.store = store
        self.fault_injector = fault_injector
        self.workdir = (workdir or Path(".")).resolve()
        self.model_name = model_name
        self.provider_name = provider_name

    def _execute_tool(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        strategy = self.context_strategy
        threshold = strategy.artifact_threshold_chars if isinstance(strategy, CacheStableStrategy) else None
        artifact_root = strategy.artifact_store.base_dir.resolve() if isinstance(strategy, CacheStableStrategy) else None
        with self.tools.read_page_policy(threshold, artifact_root):
            return self.tools.execute(name, args)

    @staticmethod
    def _preserve_pagination_error(name: str, succeeded: bool, output: str) -> bool:
        return not succeeded and name == "read_file" and output.startswith(
            "Error: ValueError: read_file artifact threshold is too small for a continuation cursor"
        )

    def _process_and_extract_artifact(
        self,
        session_id: str,
        call_id: str,
        tool_name: str,
        raw_output: str,
        blocked: bool = False,
        failed: bool = False,
    ) -> tuple[str, str | None, int | None, str | None]:
        prev_count = len(self.context_strategy.stats.artifacts)
        processed = self.context_strategy.process_tool_result(
            session_id=session_id,
            call_id=call_id,
            tool_name=tool_name,
            content=raw_output,
            blocked=blocked,
        )
        if len(self.context_strategy.stats.artifacts) > prev_count:
            ptr = self.context_strategy.stats.artifacts[-1]
            if failed and tool_name == "bash" and isinstance(self.context_strategy, CacheStableStrategy):
                processed = self.context_strategy.display_failure(ptr, raw_output)
            return processed, ptr.path, ptr.bytes_len, ptr.sha256
        return processed, None, None, None

    def _execute_persisted_call(
        self,
        session_id: str,
        turn_id: str,
        row: dict[str, Any],
    ) -> tuple[str, str]:
        """Execute or recover a single persisted tool_call row.

        Returns (final_status, result_text_for_llm).
        final_status is one of: 'succeeded', 'failed', 'blocked_by_hook', 'waiting_human'.
        """
        assert self.store is not None
        call_id = str(row["call_id"])
        tool_use_id = str(row["tool_use_id"])
        tool_name = str(row["tool_name"])
        side_effect = str(row["side_effect"])
        args: dict[str, Any] = json.loads(str(row["args_json"]))
        status = str(row["status"])
        perm = row.get("permission_decision")
        probe_meta: dict[str, Any] | None = (
            json.loads(str(row["probe_meta_json"])) if row.get("probe_meta_json") else None
        )
        tc_req = ToolCallRequest(id=tool_use_id, name=tool_name, input=args)

        # 1. Terminal states (succeeded / failed / blocked_by_hook) -> reuse directly (F7!)
        if status in TERMINAL_TOOL_STATUSES:
            return status, str(row.get("result_text") or row.get("error_text") or "")

        # 2. Already waiting for human approval
        if status == "waiting_human":
            return "waiting_human", ""

        # 3. Crash/timeout recovery for executing or unknown
        if status == "executing":
            self.store.tx6_record_tool_result(
                session_id=session_id,
                turn_id=turn_id,
                call_id=call_id,
                new_status="unknown",
                error_text="Recovered from crash while executing",
            )
            status = "unknown"

        if status == "unknown":
            return self._run_tool_with_tx5_tx6(
                session_id, turn_id, call_id, tc_req, side_effect, probe_meta,
                attempts=row["attempt_count"], recovering=True,
            )

        # 4. Normal intent path (fresh or F3 recovery)
        if status == "intent":
            if perm != "allow":
                decision = self.hooks.fire_pre_tool(tc_req)
                if not decision.allowed:
                    raw_reason = decision.reason or f"Permission denied ({decision.decision})"
                    if decision.decision == "pending_human":
                        self.store.tx4_record_pre_tool_block(
                            session_id=session_id,
                            turn_id=turn_id,
                            call_id=call_id,
                            new_status="waiting_human",
                            permission_decision="pending_human",
                            result_text=raw_reason,
                        )
                        return "waiting_human", ""
                    processed, _, _, _ = self._process_and_extract_artifact(
                        session_id, call_id, tool_name, raw_reason, blocked=True
                    )
                    self.store.tx4_record_pre_tool_block(
                        session_id=session_id,
                        turn_id=turn_id,
                        call_id=call_id,
                        new_status="blocked_by_hook",
                        permission_decision=decision.decision,
                        result_text=processed,
                    )
                    return "blocked_by_hook", processed

            if self.fault_injector is not None:
                self.fault_injector.maybe_crash("after_intent_before_exec")

            # TX-3 metadata may precede earlier calls in the same turn. Capture
            # file tool state immediately before TX-5 instead; unknown calls
            # above must retain their previously persisted execution snapshot.
            initial_meta = None if tool_name in {"write_file", "edit_file"} else probe_meta
            return self._run_tool_with_tx5_tx6(
                session_id, turn_id, call_id, tc_req, side_effect, initial_meta, attempts=row["attempt_count"],
            )

        return "failed", f"Unexpected tool call status: {status}"

    def _resolve_unknown(
        self, session_id: str, turn_id: str, call_id: str, tc_req: ToolCallRequest,
        side_effect: str, probe_meta: dict[str, Any] | None, attempts: int, max_retries: int,
    ) -> tuple[str, str] | None:
        """Only return None when an automatic replay is allowed."""
        assert self.store is not None
        if side_effect == "idempotent":
            return None
        if side_effect != "keyed-idempotent":
            self.store.mark_waiting_human(session_id, turn_id)
            return "waiting_human", ""

        tool_name = tc_req.name
        try:
            probe_res = self.tools.probe(tool_name, tc_req.input, probe_meta)
        except Exception as exc:
            self.store.mark_waiting_human(
                session_id, turn_id, call_id=call_id, reason=f"Recovery probe failed: {type(exc).__name__}"
            )
            return "waiting_human", ""
        if probe_res.status == "applied":
            # The original result was lost during the interruption.  Make
            # the probe's conclusion visible without claiming the task is
            # correct or reproducing potentially sensitive tool arguments.
            replay_note = (
                "this tool call was not executed again during recovery."
                if attempts == 1 else f"{attempts} attempts recorded; no further replay is needed."
            )
            recovery_result = (
                f"{probe_res.detail}\n"
                "[Recovery: the tool's effect was verified as already applied; "
                f"{replay_note} "
                "Verify the current state and task requirements before further changes.]"
            )
            processed, apath, abytes, asha = self._process_and_extract_artifact(
                session_id, call_id, tool_name, recovery_result, blocked=False
            )
            self.store.tx6_record_tool_result(
                session_id=session_id,
                turn_id=turn_id,
                call_id=call_id,
                new_status="succeeded",
                result_text=processed,
                artifact_path=apath,
                artifact_bytes=abytes,
                artifact_sha256=asha,
            )
            return "succeeded", processed
        if probe_res.status != "not_applied":
            self.store.mark_waiting_human(session_id, turn_id, call_id=call_id, reason=probe_res.detail)
            return "waiting_human", ""
        # Always probe the final attempt: an interrupted write may have succeeded.
        if attempts >= 1 + max_retries:
            error = f"Error: tool effect not applied after {attempts} attempts; retry limit reached"
            self.store.tx6_record_tool_result(
                session_id=session_id, turn_id=turn_id, call_id=call_id,
                new_status="failed", result_text=error, error_text=error,
            )
            return "failed", error
        return None

    def _run_tool_with_tx5_tx6(
        self,
        session_id: str,
        turn_id: str,
        call_id: str,
        tc_req: ToolCallRequest,
        side_effect: str,
        existing_probe_meta: dict[str, Any] | None,
        *,
        attempts: int,
        recovering: bool = False,
    ) -> tuple[str, str]:
        assert self.store is not None
        spec = self.tools.get_spec(tc_req.name)
        max_retries = spec.max_retries if spec else 0
        probe_meta = existing_probe_meta
        if not recovering and probe_meta is None:
            probe_meta = self.tools.build_probe_meta(tc_req.name, tc_req.input)

        read_retries = 0
        while True:
            if recovering:
                resolution = self._resolve_unknown(
                    session_id, turn_id, call_id, tc_req, side_effect, probe_meta, attempts, max_retries,
                )
                if resolution is not None:
                    return resolution
            # Read-only retries use the original executing row. Each keyed
            # replay starts a new persisted attempt with the original snapshot.
            if read_retries == 0:
                self.store.tx5_mark_executing(call_id, probe_meta=probe_meta)
                attempts += 1
                if self.fault_injector is not None:
                    self.fault_injector.maybe_crash("during_tool_exec")
            recovering = False
            try:
                if self.fault_injector is not None:
                    self.fault_injector.maybe_timeout("tool_timeout")
                succeeded, raw_output = self._execute_tool(tc_req.name, tc_req.input)
                break
            except TimeoutError as exc:
                if side_effect == "idempotent" and read_retries < max_retries:
                    read_retries += 1
                    continue
                if side_effect == "idempotent":
                    err_msg = f"Error: TimeoutError: {exc}"
                    self.store.tx6_record_tool_result(
                        session_id=session_id,
                        turn_id=turn_id,
                        call_id=call_id,
                        new_status="failed",
                        result_text=err_msg,
                        error_text=err_msg,
                    )
                    return "failed", err_msg
                self.store.tx6_record_tool_result(
                    session_id=session_id, turn_id=turn_id, call_id=call_id,
                    new_status="unknown", error_text=f"TimeoutError: {exc}",
                )
                recovering = True

        # F5 crash injection: tool already executed on disk, crash before TX-6 commits!
        if self.fault_injector is not None:
            self.fault_injector.maybe_crash("after_tool_before_tx6")

        processed, apath, abytes, asha = self._process_and_extract_artifact(
            session_id, call_id, tc_req.name, raw_output,
            blocked=self._preserve_pagination_error(tc_req.name, succeeded, raw_output),
            failed=not succeeded,
        )
        final_status = "succeeded" if succeeded else "failed"
        self.store.tx6_record_tool_result(
            session_id=session_id,
            turn_id=turn_id,
            call_id=call_id,
            new_status=final_status,
            result_text=processed,
            artifact_path=apath,
            artifact_bytes=abytes,
            artifact_sha256=asha,
            error_text=None if succeeded else raw_output,
        )

        # PostToolUse hook failures are logged as events(error), NEVER mutating tool_calls.status (C3/P1-3).
        # HookManager.fire_post_tool already catches hook exceptions and returns their messages.
        for hook_error in self.hooks.fire_post_tool(tc_req, succeeded, raw_output):
            self.store.record_post_tool_error(session_id, turn_id, call_id, hook_error)

        return final_status, processed

    def run(self, user_prompt: str, session_id: str | None = None) -> RunSummary:
        sid = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        self.hooks.fire_user_prompt(user_prompt)

        frozen_tools = self.tools.llm_schemas()
        pinned_messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        history: list[dict[str, Any]] = []

        if self.store is not None:
            self.store.create_session(
                session_id=sid,
                workdir=str(self.workdir),
                model=self.model_name,
                system_prompt_hash=sha256_hex(self.system_prompt),
                tools_schema_hash=sha256_hex(canonical_json(frozen_tools)),
                strategy=self.context_strategy.name,
            )

        return self._run_loop(
            session_id=sid,
            frozen_tools=frozen_tools,
            pinned_messages=pinned_messages,
            history=history,
            start_turn_index=1,
            initial_user_prompt=user_prompt,
            resume_turn=None,
            resume_info=None,
        )

    def resume(self, session_id: str) -> RunSummary:
        """Crash-consistent resume from SQLite checkpoint + event replay + tool ledger."""
        if self.store is None:
            raise RuntimeError("SQLiteStore is required for resume()")

        t0 = time.monotonic()
        sess = self.store.get_session(session_id)
        if sess is None:
            raise KeyError(f"Unknown session_id: {session_id}")

        frozen_tools = self.tools.llm_schemas()
        cp = self.store.get_latest_checkpoint(session_id)
        loaded_seq = int(cp["event_seq"]) if cp is not None else 0
        replayed_events = self.store.get_events_after(session_id, loaded_seq)

        if cp is not None:
            cp_msgs: list[dict[str, Any]] = json.loads(str(cp["messages_json"]))
            pinned_messages = cp_msgs[:1]
            history = cp_msgs[1:]
        else:
            user_evts = [e for e in replayed_events if e["event_type"] == "user_input"]
            if not user_evts:
                raise RuntimeError(f"Cannot resume session {session_id}: no checkpoint or user_input event")
            first_user = json.loads(str(user_evts[0]["payload_json"]))["content"]
            pinned_messages = [{"role": "user", "content": first_user}]
            history = []

        latest_turn = self.store.get_latest_turn(session_id)
        pending_calls = 0
        unknown_unsafe: list[dict[str, Any]] = []

        resume_turn: dict[str, Any] | None = None
        finalized_turn: dict[str, Any] | None = None
        if latest_turn is None:
            start_turn_index = 1
        elif latest_turn["status"] == "completed":
            # M1: completed is not enough. Only a committed TX-7 checkpoint proves
            # the turn (including a text-only final answer) is durable.
            cp_for_turn = self.store.get_checkpoint_for_turn(
                session_id, str(latest_turn["turn_id"])
            )
            if cp_for_turn is not None:
                # A completed *tool* turn also has a checkpoint, but the session is
                # not finished: continue with the next turn. Only a text-only
                # (no tool_use) turn can finalize the session.
                turn_calls = self.store.get_turn_tool_calls(str(latest_turn["turn_id"]))
                is_tool_turn = bool(turn_calls) or str(latest_turn.get("stop_reason") or "") == "tool_use"
                if is_tool_turn:
                    start_turn_index = int(latest_turn["turn_index"]) + 1
                else:
                    if str(sess["status"]) != "completed":
                        self.store.update_session_status(session_id, "completed")
                    finalized_turn = latest_turn
                    start_turn_index = int(latest_turn["turn_index"]) + 1
            else:
                # TX-3 committed but TX-7 rolled back: reuse the persisted
                # llm_response and finish TX-7 without another LLM call.
                resume_turn = latest_turn
                start_turn_index = int(latest_turn["turn_index"])
        else:
            resume_turn = latest_turn
            start_turn_index = int(latest_turn["turn_index"])
            tcalls = self.store.get_turn_tool_calls(str(latest_turn["turn_id"]))
            for tc in tcalls:
                if tc["status"] not in TERMINAL_TOOL_STATUSES:
                    pending_calls += 1
                if tc["status"] in ("unknown", "waiting_human") and tc["side_effect"] == "unsafe":
                    unknown_unsafe.append(tc)

        resume_ms = round((time.monotonic() - t0) * 1000.0, 3)
        rinfo = ResumeInfo(
            session_id=session_id,
            loaded_checkpoint_seq=loaded_seq,
            replayed_events=len(replayed_events),
            pending_tool_calls=pending_calls,
            unknown_unsafe_calls=unknown_unsafe,
            resume_ms=resume_ms,
        )

        if finalized_turn is not None:
            # Already fully checkpointed: resume is a no-op, never extra LLM/tool work.
            evt = self.store.get_turn_llm_response_event(str(finalized_turn["turn_id"]))
            final_text = str(evt["payload"].get("text", "")) if evt else ""
            return RunSummary(
                session_id=session_id,
                status="completed",
                turns=0,
                total_input_tokens=0,
                total_output_tokens=0,
                total_cache_hit_tokens=None,
                total_cache_miss_tokens=None,
                prefix_stable_rate=1.0,
                cache_hit_rate=None,
                total_cost_usd=0.0,
                final_text=final_text,
                resume_info=rinfo,
            )

        return self._run_loop(
            session_id=session_id,
            frozen_tools=frozen_tools,
            pinned_messages=pinned_messages,
            history=history,
            start_turn_index=start_turn_index,
            initial_user_prompt=None,
            resume_turn=resume_turn,
            resume_info=rinfo,
        )

    def _run_loop(
        self,
        session_id: str,
        frozen_tools: list[dict[str, Any]],
        pinned_messages: list[dict[str, Any]],
        history: list[dict[str, Any]],
        start_turn_index: int,
        initial_user_prompt: str | None,
        resume_turn: dict[str, Any] | None,
        resume_info: ResumeInfo | None,
    ) -> RunSummary:
        if isinstance(self.context_strategy, CacheStableStrategy):
            self.context_strategy.reset_session()
        prev_core_hash: str | None = None
        prev_full_hash: str | None = None
        metrics_list: list[TurnMetrics] = []
        total_broken_pairs = 0
        final_text = ""
        status = "completed"
        waiting_calls: list[dict[str, Any]] = []

        for turn_index in range(start_turn_index, self.max_turns + 1):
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

            # Determine whether we are resuming an existing incomplete turn in SQLite.
            reusing_turn = resume_turn is not None and turn_index == start_turn_index
            turn_id: str | None = None
            persisted_llm_evt: dict[str, Any] | None = None

            if self.store is not None:
                if reusing_turn and resume_turn is not None:
                    turn_id = str(resume_turn["turn_id"])
                    persisted_llm_evt = self.store.get_turn_llm_response_event(turn_id)
                else:
                    turn_id = self.store.tx1_start_turn(
                        session_id=session_id,
                        turn_index=turn_index,
                        user_input=initial_user_prompt if turn_index == 1 else None,
                    )

            if persisted_llm_evt is not None and self.store is not None and turn_id is not None:
                # TX-3 already committed before crash -> DO NOT re-call LLM!
                payload = persisted_llm_evt["payload"]
                history.append({"role": "assistant", "content": payload["raw_content"]})
                persisted_calls = self.store.get_turn_tool_calls(turn_id)
                if not persisted_calls:
                    final_text = str(payload.get("text", ""))
                    self.store.tx7_save_checkpoint(
                        session_id=session_id,
                        turn_id=turn_id,
                        messages=pinned_messages + history,
                        core_prefix_hash=core_hash,
                        full_prefix_hash=full_hash,
                        compaction_state={"compaction_count": self.context_strategy.stats.compaction_count},
                        fault_injector=self.fault_injector,
                    )
                    self.store.update_session_status(session_id, "completed")
                    break
                tool_results: list[dict[str, Any]] = []
                blocked_on_human = False
                for row in persisted_calls:
                    tstatus, out_text = self._execute_persisted_call(session_id, turn_id, row)
                    if tstatus == "waiting_human":
                        blocked_on_human = True
                        waiting_calls.append(next(r for r in self.store.get_turn_tool_calls(turn_id) if r["call_id"] == row["call_id"]))
                        break
                    if isinstance(self.context_strategy, CacheStableStrategy):
                        target = json.loads(row["args_json"]).get("path")
                        self.context_strategy.record_recovery(
                            row["call_id"], row["tool_name"], tstatus,
                            target=target if isinstance(target, str) else None,
                        )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": str(row["tool_use_id"]),
                            "content": out_text,
                            **({"is_error": True} if tstatus in {"failed", "blocked_by_hook"} else {}),
                        }
                    )
                if blocked_on_human:
                    status = "waiting_human"
                    break
                history.append({"role": "user", "content": tool_results})
                self.store.tx7_save_checkpoint(
                    session_id=session_id,
                    turn_id=turn_id,
                    messages=pinned_messages + history,
                    core_prefix_hash=core_hash,
                    full_prefix_hash=full_hash,
                    compaction_state={"compaction_count": self.context_strategy.stats.compaction_count},
                    fault_injector=self.fault_injector,
                )
                continue

            # Fresh LLM call (or F1 / F2-before-TX3 retry)
            if self.store is not None and turn_id is not None:
                self.store.tx2_mark_llm_calling(turn_id, core_hash, full_hash)

            if self.fault_injector is not None:
                self.fault_injector.maybe_crash("before_llm")

            req = LLMRequest(
                system_prompt=prepared.system_prompt,
                tools=frozen_tools,
                messages=list(prepared.messages),
                turn_index=turn_index,
                core_prefix_hash=core_hash,
                full_prefix_hash=full_hash,
            )
            resp = self.llm.complete(req)
            if isinstance(self.context_strategy, CacheStableStrategy):
                self.context_strategy.budget_command_result(req, resp, getattr(self.llm, "max_tokens", 4096))

            if self.fault_injector is not None:
                self.fault_injector.maybe_crash("after_llm_before_tx3")

            cost = estimate_cost_usd(resp.usage, self.pricing)
            tools_called = [tc.name for tc in resp.tool_calls]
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

            if self.store is not None and turn_id is not None:
                probe_metas = {}
                for tc in resp.tool_calls:
                    meta = self.tools.build_probe_meta(tc.name, tc.input)
                    if meta is not None:
                        probe_metas[tc.id] = meta
                self.store.tx3_record_llm_response(
                    session_id=session_id,
                    turn_id=turn_id,
                    response=resp,
                    provider=self.provider_name,
                    model=self.model_name,
                    core_prefix_hash=core_hash,
                    full_prefix_hash=full_hash,
                    core_prefix_changed=core_changed,
                    full_prefix_changed=full_changed,
                    estimated_cost_usd=cost,
                    tool_side_effects=self.tools.side_effect_map(),
                    probe_metas=probe_metas,
                )

            history.append({"role": "assistant", "content": resp.raw_content})

            if not resp.tool_calls:
                force_continue = self.hooks.fire_stop(pinned_messages + history)
                if force_continue:
                    history.append({"role": "user", "content": force_continue})
                    continue
                final_text = resp.text
                if self.store is not None and turn_id is not None:
                    self.store.tx7_save_checkpoint(
                        session_id=session_id,
                        turn_id=turn_id,
                        messages=pinned_messages + history,
                        core_prefix_hash=core_hash,
                        full_prefix_hash=full_hash,
                        compaction_state={"compaction_count": self.context_strategy.stats.compaction_count},
                        fault_injector=self.fault_injector,
                    )
                    self.store.update_session_status(session_id, "completed")
                break

            if self.store is not None and turn_id is not None:
                persisted_calls = self.store.get_turn_tool_calls(turn_id)
                tool_results = []
                blocked_on_human = False
                for row in persisted_calls:
                    tstatus, out_text = self._execute_persisted_call(session_id, turn_id, row)
                    if tstatus == "waiting_human":
                        blocked_on_human = True
                        waiting_calls.append(next(r for r in self.store.get_turn_tool_calls(turn_id) if r["call_id"] == row["call_id"]))
                        break
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": str(row["tool_use_id"]),
                            "content": out_text,
                            **({"is_error": True} if tstatus in {"failed", "blocked_by_hook"} else {}),
                        }
                    )
                if blocked_on_human:
                    status = "waiting_human"
                    break
                history.append({"role": "user", "content": tool_results})
                self.store.tx7_save_checkpoint(
                    session_id=session_id,
                    turn_id=turn_id,
                    messages=pinned_messages + history,
                    core_prefix_hash=core_hash,
                    full_prefix_hash=full_hash,
                    compaction_state={"compaction_count": self.context_strategy.stats.compaction_count},
                    fault_injector=self.fault_injector,
                )
            else:
                # In-memory v0.1/v0.2 fast path (no SQLite store)
                tool_results = []
                for call in resp.tool_calls:
                    decision = self.hooks.fire_pre_tool(call)
                    if not decision.allowed:
                        raw_output = decision.reason or f"Permission denied ({decision.decision})"
                        processed = self.context_strategy.process_tool_result(
                            session_id=session_id,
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
                                "is_error": True,
                            }
                        )
                        continue

                    succeeded, raw_output = self._execute_tool(call.name, call.input)
                    self.hooks.fire_post_tool(call, succeeded, raw_output)
                    processed, _, _, _ = self._process_and_extract_artifact(
                        session_id, call.id, call.name, raw_output,
                        blocked=self._preserve_pagination_error(call.name, succeeded, raw_output),
                        failed=not succeeded,
                    )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": processed,
                            **({"is_error": True} if not succeeded else {}),
                        }
                    )
                history.append({"role": "user", "content": tool_results})
        else:
            status = "max_turns_reached"

        total_broken_pairs += verify_tool_pairs(pinned_messages + history)
        total_in = sum(m.usage.input_tokens for m in metrics_list)
        total_out = sum(m.usage.output_tokens for m in metrics_list)
        total_cost = round(sum(m.estimated_cost_usd for m in metrics_list), 8)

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
            session_id=session_id,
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
            resume_info=resume_info,
            waiting_calls=waiting_calls,
        )
