"""SQLite single-source-of-truth persistence, state machine, and TX-1..TX-7 (docs/02)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from mini_harness.storage.faults import FaultInjector
from mini_harness.types import LLMResponse, TokenUsage, canonical_json, sha256_hex


class InvalidStateTransitionError(RuntimeError):
    """Raised when a ToolCall attempts an illegal state machine transition."""


# Exact state machine transitions from docs/02-state-model.md §3.1
TOOL_CALL_TRANSITIONS: dict[str, set[str]] = {
    "intent": {"blocked_by_hook", "waiting_human", "executing"},
    # waiting_human can be resolved by a human: deny, approve-execute, or reset-to-intent.
    "waiting_human": {"blocked_by_hook", "executing", "intent", "succeeded", "failed"},
    "executing": {"succeeded", "failed", "unknown"},
    # unknown may be resolved by probe/manual decision, or explicitly retried by a human.
    "unknown": {"succeeded", "failed", "executing", "intent"},
    "blocked_by_hook": set(),  # terminal
    "succeeded": set(),  # terminal
    "failed": set(),  # terminal
}

TERMINAL_TOOL_STATUSES = {"blocked_by_hook", "succeeded", "failed"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_idempotency_key(
    session_id: str,
    turn_id: str,
    tool_use_id: str,
    tool_name: str,
    args: dict[str, Any],
) -> str:
    """docs/03-tool-contract.md §4 idempotency key specification."""
    canonical_args = canonical_json(args)
    return sha256_hex(f"{session_id}|{turn_id}|{tool_use_id}|{tool_name}|{canonical_args}")


@dataclass(frozen=True)
class ResolveOutcome:
    session_id: str
    call_id: str
    tool_name: str
    prev_status: str
    new_status: str
    decision: str
    audit_event_seq: int
    next_action: str


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    workdir TEXT NOT NULL,
    model TEXT NOT NULL,
    system_prompt_hash TEXT NOT NULL,
    tools_schema_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    current_turn_index INTEGER NOT NULL DEFAULT 0,
    last_checkpoint_id TEXT,
    strategy TEXT NOT NULL DEFAULT 'full-history',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turns (
    turn_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_index INTEGER NOT NULL,
    status TEXT NOT NULL,
    core_prefix_hash TEXT,
    full_prefix_hash TEXT,
    llm_request_id TEXT,
    stop_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, turn_index)
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_id TEXT REFERENCES turns(turn_id),
    seq INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, seq)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    call_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    tool_use_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    side_effect TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    args_json TEXT NOT NULL,
    status TEXT NOT NULL,
    permission_decision TEXT,
    result_text TEXT,
    artifact_path TEXT,
    artifact_bytes INTEGER,
    artifact_sha256 TEXT,
    error_text TEXT,
    probe_meta_json TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, tool_use_id),
    UNIQUE(session_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    event_seq INTEGER NOT NULL,
    messages_json TEXT NOT NULL,
    core_prefix_hash TEXT NOT NULL,
    full_prefix_hash TEXT NOT NULL,
    compaction_state_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usages (
    usage_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    core_prefix_hash TEXT NOT NULL,
    full_prefix_hash TEXT NOT NULL,
    core_prefix_changed INTEGER NOT NULL,
    full_prefix_changed INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    prompt_cache_hit_tokens INTEGER,
    prompt_cache_miss_tokens INTEGER,
    estimated_cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""


class SQLiteStore:
    """WAL-mode SQLite persistence with BEGIN IMMEDIATE transaction boundaries (TX-1..TX-7)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    @contextmanager
    def _tx_immediate(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except BaseException:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _append_event_in_tx(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str | None,
        event_type: str,
        payload: dict[str, Any],
    ) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM events WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        next_seq = int(row["max_seq"]) + 1
        conn.execute(
            """
            INSERT INTO events (event_id, session_id, turn_id, seq, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"evt_{uuid.uuid4().hex[:12]}",
                session_id,
                turn_id,
                next_seq,
                event_type,
                canonical_json(payload),
                utc_now_iso(),
            ),
        )
        return next_seq

    @staticmethod
    def _validate_transition(prev_status: str, new_status: str) -> None:
        allowed = TOOL_CALL_TRANSITIONS.get(prev_status, set())
        if new_status not in allowed:
            raise InvalidStateTransitionError(
                f"Illegal ToolCall state transition: {prev_status} -> {new_status}"
            )

    def integrity_check(self) -> str:
        conn = self._connect()
        try:
            row = conn.execute("PRAGMA integrity_check;").fetchone()
            return str(row[0]) if row else "error"
        finally:
            conn.close()

    def create_session(
        self,
        session_id: str,
        workdir: str,
        model: str,
        system_prompt_hash: str,
        tools_schema_hash: str,
        strategy: str = "full-history",
    ) -> None:
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, workdir, model, system_prompt_hash, tools_schema_hash,
                    status, current_turn_index, last_checkpoint_id, strategy, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'active', 0, NULL, ?, ?, ?)
                """,
                (
                    session_id,
                    workdir,
                    model,
                    system_prompt_hash,
                    tools_schema_hash,
                    strategy,
                    now,
                    now,
                ),
            )

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def update_session_status(self, session_id: str, status: str) -> None:
        with self._tx_immediate() as conn:
            conn.execute(
                "UPDATE sessions SET status = ?, updated_at = ? WHERE session_id = ?",
                (status, utc_now_iso(), session_id),
            )

    def tx1_start_turn(
        self,
        session_id: str,
        turn_index: int,
        user_input: str | None = None,
    ) -> str:
        """TX-1: atomically create turn(pending) + optional user_input event + update session."""
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            conn.execute(
                """
                INSERT INTO turns (turn_id, session_id, turn_index, status, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', ?, ?)
                """,
                (turn_id, session_id, turn_index, now, now),
            )
            if user_input is not None:
                self._append_event_in_tx(
                    conn, session_id, turn_id, "user_input", {"content": user_input}
                )
            conn.execute(
                "UPDATE sessions SET current_turn_index = ?, status = 'active', updated_at = ? WHERE session_id = ?",
                (turn_index, now, session_id),
            )
        return turn_id

    def tx2_mark_llm_calling(
        self,
        turn_id: str,
        core_prefix_hash: str,
        full_prefix_hash: str,
    ) -> None:
        """TX-2: mark turn llm_calling and persist dual prefix hashes."""
        with self._tx_immediate() as conn:
            conn.execute(
                """
                UPDATE turns
                SET status = 'llm_calling', core_prefix_hash = ?, full_prefix_hash = ?, updated_at = ?
                WHERE turn_id = ?
                """,
                (core_prefix_hash, full_prefix_hash, utc_now_iso(), turn_id),
            )

    def tx3_record_llm_response(
        self,
        session_id: str,
        turn_id: str,
        response: LLMResponse,
        provider: str,
        model: str,
        core_prefix_hash: str,
        full_prefix_hash: str,
        core_prefix_changed: bool,
        full_prefix_changed: bool,
        estimated_cost_usd: float,
        tool_side_effects: dict[str, str],
        probe_metas: dict[str, dict[str, Any]] | None = None,
    ) -> list[str]:
        """TX-3: atomically persist llm_response event, usages, tool_calls(intent), and turn status."""
        now = utc_now_iso()
        call_ids: list[str] = []
        next_turn_status = "tool_phase" if response.tool_calls else "completed"
        metas = probe_metas or {}

        with self._tx_immediate() as conn:
            self._append_event_in_tx(
                conn,
                session_id,
                turn_id,
                "llm_response",
                {
                    "text": response.text,
                    "raw_content": response.raw_content,
                    "stop_reason": response.stop_reason,
                    "request_id": response.request_id,
                },
            )
            usage: TokenUsage = response.usage
            conn.execute(
                """
                INSERT INTO usages (
                    usage_id, session_id, turn_id, provider, model,
                    core_prefix_hash, full_prefix_hash, core_prefix_changed, full_prefix_changed,
                    input_tokens, output_tokens, prompt_cache_hit_tokens, prompt_cache_miss_tokens,
                    estimated_cost_usd, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"use_{uuid.uuid4().hex[:12]}",
                    session_id,
                    turn_id,
                    provider,
                    model,
                    core_prefix_hash,
                    full_prefix_hash,
                    int(core_prefix_changed),
                    int(full_prefix_changed),
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cache_hit_tokens,
                    usage.cache_miss_tokens,
                    estimated_cost_usd,
                    response.latency_ms,
                    now,
                ),
            )
            for tc in response.tool_calls:
                call_id = f"call_{uuid.uuid4().hex[:10]}"
                call_ids.append(call_id)
                ikey = compute_idempotency_key(session_id, turn_id, tc.id, tc.name, tc.input)
                side_effect = tool_side_effects.get(tc.name, "unsafe")
                pmeta = canonical_json(metas[tc.id]) if tc.id in metas else None
                conn.execute(
                    """
                    INSERT INTO tool_calls (
                        call_id, session_id, turn_id, tool_use_id, tool_name, side_effect,
                        idempotency_key, args_json, status, probe_meta_json, attempt_count,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'intent', ?, 0, ?, ?)
                    """,
                    (
                        call_id,
                        session_id,
                        turn_id,
                        tc.id,
                        tc.name,
                        side_effect,
                        ikey,
                        canonical_json(tc.input),
                        pmeta,
                        now,
                        now,
                    ),
                )
                self._append_event_in_tx(
                    conn,
                    session_id,
                    turn_id,
                    "tool_intent",
                    {
                        "call_id": call_id,
                        "tool_use_id": tc.id,
                        "tool_name": tc.name,
                        "side_effect": side_effect,
                        "idempotency_key": ikey,
                    },
                )
            conn.execute(
                """
                UPDATE turns
                SET status = ?, llm_request_id = ?, stop_reason = ?, updated_at = ?
                WHERE turn_id = ?
                """,
                (next_turn_status, response.request_id, response.stop_reason, now, turn_id),
            )
        return call_ids

    def tx4_record_pre_tool_block(
        self,
        session_id: str,
        turn_id: str,
        call_id: str,
        new_status: str,
        permission_decision: str,
        result_text: str,
    ) -> None:
        """TX-4: persist PreToolUse denial (blocked_by_hook) or pending confirmation (waiting_human)."""
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            row = conn.execute(
                "SELECT status FROM tool_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown call_id: {call_id}")
            self._validate_transition(str(row["status"]), new_status)
            conn.execute(
                """
                UPDATE tool_calls
                SET status = ?, permission_decision = ?, result_text = ?, updated_at = ?
                WHERE call_id = ?
                """,
                (new_status, permission_decision, result_text, now, call_id),
            )
            self._append_event_in_tx(
                conn,
                session_id,
                turn_id,
                "tool_blocked",
                {
                    "call_id": call_id,
                    "status": new_status,
                    "permission_decision": permission_decision,
                    "result_text": result_text,
                },
            )
            if new_status == "waiting_human":
                conn.execute(
                    "UPDATE turns SET status = 'waiting_human', updated_at = ? WHERE turn_id = ?",
                    (now, turn_id),
                )
                conn.execute(
                    "UPDATE sessions SET status = 'waiting_human', updated_at = ? WHERE session_id = ?",
                    (now, session_id),
                )

    def tx5_mark_executing(self, call_id: str, probe_meta: dict[str, Any] | None = None) -> None:
        """TX-5: transition tool_call to executing and increment attempt_count."""
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            row = conn.execute(
                "SELECT status FROM tool_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown call_id: {call_id}")
            self._validate_transition(str(row["status"]), "executing")
            if probe_meta is not None:
                conn.execute(
                    """
                    UPDATE tool_calls
                    SET status = 'executing', permission_decision = COALESCE(permission_decision, 'allow'),
                        probe_meta_json = ?, attempt_count = attempt_count + 1, updated_at = ?
                    WHERE call_id = ?
                    """,
                    (canonical_json(probe_meta), now, call_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE tool_calls
                    SET status = 'executing', permission_decision = COALESCE(permission_decision, 'allow'),
                        attempt_count = attempt_count + 1, updated_at = ?
                    WHERE call_id = ?
                    """,
                    (now, call_id),
                )

    def tx6_record_tool_result(
        self,
        session_id: str,
        turn_id: str,
        call_id: str,
        new_status: str,
        result_text: str | None = None,
        artifact_path: str | None = None,
        artifact_bytes: int | None = None,
        artifact_sha256: str | None = None,
        error_text: str | None = None,
    ) -> None:
        """TX-6: atomically persist tool execution result & C2 artifact metadata."""
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            row = conn.execute(
                "SELECT status FROM tool_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown call_id: {call_id}")
            self._validate_transition(str(row["status"]), new_status)
            conn.execute(
                """
                UPDATE tool_calls
                SET status = ?, result_text = ?, artifact_path = ?, artifact_bytes = ?,
                    artifact_sha256 = ?, error_text = ?, updated_at = ?
                WHERE call_id = ?
                """,
                (
                    new_status,
                    result_text,
                    artifact_path,
                    artifact_bytes,
                    artifact_sha256,
                    error_text,
                    now,
                    call_id,
                ),
            )
            self._append_event_in_tx(
                conn,
                session_id,
                turn_id,
                "tool_result",
                {
                    "call_id": call_id,
                    "status": new_status,
                    "artifact_path": artifact_path,
                    "artifact_bytes": artifact_bytes,
                    "artifact_sha256": artifact_sha256,
                    "error_text": error_text,
                },
            )

    def record_post_tool_error(
        self,
        session_id: str,
        turn_id: str,
        call_id: str,
        error_text: str,
    ) -> None:
        """Record PostToolUse failure as events(error) WITHOUT mutating tool_calls.status (C3/P1-3)."""
        with self._tx_immediate() as conn:
            self._append_event_in_tx(
                conn,
                session_id,
                turn_id,
                "error",
                {"source": "post_tool_hook", "call_id": call_id, "error": error_text},
            )

    def mark_waiting_human(self, session_id: str, turn_id: str, *, call_id: str | None = None, reason: str | None = None) -> None:
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            if call_id is not None and reason is not None:
                conn.execute("UPDATE tool_calls SET error_text = ?, updated_at = ? WHERE call_id = ? AND status = 'unknown'", (reason, now, call_id))
                self._append_event_in_tx(conn, session_id, turn_id, "error", {"source": "recovery_probe", "call_id": call_id, "error": reason})
            conn.execute(
                "UPDATE turns SET status = 'waiting_human', updated_at = ? WHERE turn_id = ?",
                (now, turn_id),
            )
            conn.execute(
                "UPDATE sessions SET status = 'waiting_human', updated_at = ? WHERE session_id = ?",
                (now, session_id),
            )

    def tx7_save_checkpoint(
        self,
        session_id: str,
        turn_id: str,
        messages: list[dict[str, Any]],
        core_prefix_hash: str,
        full_prefix_hash: str,
        compaction_state: dict[str, Any],
        fault_injector: FaultInjector | None = None,
    ) -> str:
        """TX-7: atomically persist checkpoint, event, turn=completed, and session pointer."""
        cp_id = f"cp_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._tx_immediate() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM events WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            event_seq = int(row["max_seq"])
            conn.execute(
                """
                INSERT INTO checkpoints (
                    checkpoint_id, session_id, turn_id, event_seq, messages_json,
                    core_prefix_hash, full_prefix_hash, compaction_state_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cp_id,
                    session_id,
                    turn_id,
                    event_seq,
                    canonical_json(messages),
                    core_prefix_hash,
                    full_prefix_hash,
                    canonical_json(compaction_state),
                    now,
                ),
            )
            # F6 crash injection point: mid-TX-7 before COMMIT -> full WAL rollback!
            if fault_injector is not None:
                fault_injector.maybe_crash("during_tx7_checkpoint")

            self._append_event_in_tx(
                conn,
                session_id,
                turn_id,
                "checkpoint_saved",
                {"checkpoint_id": cp_id, "event_seq": event_seq},
            )
            conn.execute(
                "UPDATE turns SET status = 'completed', updated_at = ? WHERE turn_id = ?",
                (now, turn_id),
            )
            conn.execute(
                "UPDATE sessions SET last_checkpoint_id = ?, updated_at = ? WHERE session_id = ?",
                (cp_id, now, session_id),
            )
        return cp_id

    def record_human_resolution(
        self,
        session_id: str,
        call_id: str,
        decision: str,
        note: str = "",
    ) -> ResolveOutcome:
        """CLI `resolve` handler: resolve unknown / waiting_human call with audit event (C4)."""
        if decision not in ("succeeded", "failed", "retry"):
            raise ValueError(f"Invalid decision: {decision}")

        now = utc_now_iso()
        with self._tx_immediate() as conn:
            row = conn.execute(
                "SELECT * FROM tool_calls WHERE session_id = ? AND call_id = ?",
                (session_id, call_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Tool call not found: session={session_id}, call_id={call_id}")

            prev_status = str(row["status"])
            if prev_status not in ("unknown", "waiting_human"):
                raise InvalidStateTransitionError(
                    f"Tool call {call_id} is in status '{prev_status}', cannot resolve"
                )

            if decision == "retry":
                new_status = "intent"
            elif decision == "succeeded":
                new_status = "succeeded"
            else:
                new_status = "failed"

            # M2: every resolve transition must go through the same state-machine validator.
            self._validate_transition(prev_status, new_status)

            if decision == "retry":
                # Explicit human sign-off resets to intent with allow so next resume executes once.
                conn.execute(
                    """
                    UPDATE tool_calls
                    SET status = 'intent', permission_decision = 'allow', error_text = NULL, updated_at = ?
                    WHERE call_id = ?
                    """,
                    (now, call_id),
                )
                next_action = "run `mini-harness resume` to execute approved call"
            elif decision == "succeeded":
                result_text = note or "Resolved by human as succeeded."
                conn.execute(
                    """
                    UPDATE tool_calls
                    SET status = 'succeeded', result_text = ?, error_text = NULL, updated_at = ?
                    WHERE call_id = ?
                    """,
                    (result_text, now, call_id),
                )
                next_action = "run `mini-harness resume` to continue session"
            else:
                result_text = note or "Resolved by human as failed."
                conn.execute(
                    """
                    UPDATE tool_calls
                    SET status = 'failed', result_text = ?, error_text = ?, updated_at = ?
                    WHERE call_id = ?
                    """,
                    (result_text, result_text, now, call_id),
                )
                next_action = "run `mini-harness resume` to continue session"

            seq = self._append_event_in_tx(
                conn,
                session_id,
                str(row["turn_id"]),
                "human_decision",
                {
                    "call_id": call_id,
                    "tool_name": str(row["tool_name"]),
                    "prev_status": prev_status,
                    "new_status": new_status,
                    "decision": decision,
                    "note": note,
                },
            )
            conn.execute(
                "UPDATE turns SET status = 'tool_phase', updated_at = ? WHERE turn_id = ?",
                (now, str(row["turn_id"])),
            )
            conn.execute(
                "UPDATE sessions SET status = 'active', updated_at = ? WHERE session_id = ?",
                (now, session_id),
            )

        return ResolveOutcome(
            session_id=session_id,
            call_id=call_id,
            tool_name=str(row["tool_name"]),
            prev_status=prev_status,
            new_status=new_status,
            decision=decision,
            audit_event_seq=seq,
            next_action=next_action,
        )

    def get_latest_checkpoint(self, session_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM checkpoints
                WHERE session_id = ?
                ORDER BY event_seq DESC, rowid DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_checkpoint_for_turn(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        """Return the checkpoint for a specific turn, if TX-7 committed it (M1)."""
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM checkpoints
                WHERE session_id = ? AND turn_id = ?
                ORDER BY event_seq DESC, rowid DESC
                LIMIT 1
                """,
                (session_id, turn_id),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_events_after(self, session_id: str, seq: int) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq ASC",
                (session_id, seq),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_latest_turn(self, session_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY turn_index DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_turn_tool_calls(self, turn_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM tool_calls WHERE turn_id = ? ORDER BY rowid ASC",
                (turn_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_session_tool_calls(self, session_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM tool_calls WHERE session_id = ? ORDER BY rowid ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_tool_call_by_idempotency_key(
        self, session_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM tool_calls WHERE session_id = ? AND idempotency_key = ?",
                (session_id, idempotency_key),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_turn_llm_response_event(self, turn_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM events WHERE turn_id = ? AND event_type = 'llm_response' ORDER BY seq DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
            if row is None:
                return None
            out = dict(row)
            out["payload"] = json.loads(out["payload_json"])
            return out
        finally:
            conn.close()

    def get_session_usages(self, session_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM usages WHERE session_id = ? ORDER BY rowid ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_session_stats(self, session_id: str) -> dict[str, Any] | None:
        sess = self.get_session(session_id)
        if sess is None:
            return None
        usages = self.get_session_usages(session_id)
        total_in = sum(int(u["input_tokens"]) for u in usages)
        total_cost = round(sum(float(u["estimated_cost_usd"]) for u in usages), 6)
        if len(usages) <= 1:
            prefix_stable_rate = 1.0
        else:
            follow = usages[1:]
            prefix_stable_rate = sum(1 for u in follow if int(u["core_prefix_changed"]) == 0) / len(follow)
        if usages and all(u["prompt_cache_hit_tokens"] is not None for u in usages):
            hit = sum(int(u["prompt_cache_hit_tokens"]) for u in usages)
            miss = sum(int(u["prompt_cache_miss_tokens"] or 0) for u in usages)
            cache_hit_rate: float | None = (hit / (hit + miss)) if (hit + miss) > 0 else 0.0
        else:
            cache_hit_rate = None
        return {
            "strategy": sess["strategy"],
            "runs": 1,
            "median_in_tok": total_in,
            "prefix_stable_rate": round(prefix_stable_rate, 4),
            "cache_hit_rate": round(cache_hit_rate, 4) if cache_hit_rate is not None else None,
            "median_cost_usd": total_cost,
            "success_rate": 1.0 if sess["status"] == "completed" else 0.0,
            # M4: these require execution-level counters not present in the ledger.
            # Do NOT fabricate 0; report N/A until v0.3 has a real measurement source.
            "broken_pairs": None,
            "dup_side_effects": None,
            "lost_results": None,
            "measurement_note": "N/A: no execution-level duplicate/lost counter yet; fault matrix asserts behavior via pass/fail",
        }
