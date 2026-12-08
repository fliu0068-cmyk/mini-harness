"""SQLite persistence, idempotency ledger, and fault injection (v0.3 / G3)."""

from mini_harness.storage.faults import FaultInjector, SimulatedCrashError
from mini_harness.storage.sqlite_store import (
    TERMINAL_TOOL_STATUSES,
    TOOL_CALL_TRANSITIONS,
    InvalidStateTransitionError,
    ResolveOutcome,
    SQLiteStore,
    compute_idempotency_key,
)

__all__ = [
    "FaultInjector",
    "InvalidStateTransitionError",
    "ResolveOutcome",
    "SQLiteStore",
    "SimulatedCrashError",
    "TERMINAL_TOOL_STATUSES",
    "TOOL_CALL_TRANSITIONS",
    "compute_idempotency_key",
]
