"""Context compaction and artifact externalization package (v0.2 / G2)."""

from mini_harness.context.artifacts import ArtifactPointer, ArtifactStore
from mini_harness.context.compactor import (
    CacheStableStrategy,
    CompactionStats,
    ContextStrategy,
    FullHistoryStrategy,
    NaiveTruncateStrategy,
    PreparedContext,
    build_context_strategy,
    estimate_messages_tokens,
)

__all__ = [
    "ArtifactPointer",
    "ArtifactStore",
    "CacheStableStrategy",
    "CompactionStats",
    "ContextStrategy",
    "FullHistoryStrategy",
    "NaiveTruncateStrategy",
    "PreparedContext",
    "build_context_strategy",
    "estimate_messages_tokens",
]
