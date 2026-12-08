"""LLM rate-limit / overload retry with exponential backoff + jitter (v0.4 / G4).

Contract (see docs/08-v0.4-concurrency.md):

- Only transient provider errors (HTTP 429 ``rate_limit`` and 529 ``overloaded``)
  are retried; every other error is surfaced immediately.
- Retries are bounded by ``RetryPolicy.max_retries`` and each delay is capped by
  ``RetryPolicy.max_delay_s``. There is no path that retries forever.
- ``sleep``, ``clock`` and the RNG are injectable so tests are deterministic and
  never actually wait on the wall clock.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from mini_harness.types import LLMRequest, LLMResponse

DEFAULT_RETRYABLE_STATUS_CODES: tuple[int, ...] = (429, 529)

# Fallback for exceptions whose status code is not exposed as an attribute but
# whose class is unambiguously a transient provider failure (Anthropic SDK,
# DeepSeek-compatible SDKs, httpx wrappers).
_RETRYABLE_ERROR_NAMES = frozenset(
    {
        "RateLimitError",
        "OverloadedError",
        "ServiceUnavailableError",
    }
)


class RetryableLLMError(RuntimeError):
    """Provider-shaped transient error usable by Mock clients and unit tests."""

    def __init__(self, message: str, status_code: int = 429) -> None:
        super().__init__(message)
        self.status_code = status_code


def is_retryable_error(
    exc: BaseException,
    retryable_status_codes: tuple[int, ...] = DEFAULT_RETRYABLE_STATUS_CODES,
) -> bool:
    """Return True only for transient 429/529-style failures.

    Deliberately conservative: an ``APIStatusError`` with 400/401/500 is not
    retried here. Only the status codes in the policy (429/529 by default) are
    considered transient, and class-name matching is used only when no status
    code is available at all.
    """
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return False

    code = getattr(exc, "status_code", None)
    if code is None:
        response = getattr(exc, "response", None)
        code = getattr(response, "status_code", None)
    if code is not None:
        try:
            return int(code) in retryable_status_codes
        except (TypeError, ValueError):
            return False

    return type(exc).__name__ in _RETRYABLE_ERROR_NAMES


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff policy for LLM calls.

    ``max_retries`` is the number of *additional* attempts after the first one;
    total provider calls are at most ``max_retries + 1``.
    """

    max_retries: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter_ratio: float = 0.5
    retryable_status_codes: tuple[int, ...] = DEFAULT_RETRYABLE_STATUS_CODES

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.base_delay_s <= 0:
            raise ValueError("base_delay_s must be > 0")
        if self.max_delay_s <= 0:
            raise ValueError("max_delay_s must be > 0")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be within [0, 1]")
        if not self.retryable_status_codes:
            raise ValueError("retryable_status_codes cannot be empty")

    def raw_delay_s(self, retry_index: int) -> float:
        """Un-jittered exponential delay before retry ``retry_index`` (0-based)."""
        if retry_index < 0:
            raise ValueError("retry_index must be >= 0")
        if retry_index >= 32:  # avoid absurd exponentiation; cap dominates anyway
            return self.max_delay_s
        return min(self.max_delay_s, self.base_delay_s * (2.0**retry_index))

    def delay_s(self, retry_index: int, rng: random.Random) -> float:
        """Jittered delay in ``[raw * (1 - jitter_ratio), raw]``, capped by max_delay."""
        raw = self.raw_delay_s(retry_index)
        if self.jitter_ratio == 0.0:
            return raw
        low = raw * (1.0 - self.jitter_ratio)
        return low + (raw - low) * rng.random()


@dataclass(frozen=True)
class RetryAttempt:
    """One failed provider call, plus the delay that preceded the next attempt."""

    attempt: int  # 1-based provider call number that failed
    error_type: str
    status_code: int | None
    retryable: bool
    delay_s: float | None  # None on the final (exhausted / non-retryable) attempt
    elapsed_s: float


@dataclass
class RetryStats:
    attempts: int = 0
    retries: int = 0
    total_sleep_s: float = 0.0
    exhausted: bool = False
    last_error_type: str | None = None


class LLMClientProtocol(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse: ...


class RetryingLLMClient:
    """Wrap any ``LLMClient`` with bounded 429/529 retry and backoff.

    Example::

        client = RetryingLLMClient(
            AnthropicLLMClient(),
            RetryPolicy(max_retries=4, base_delay_s=0.5, max_delay_s=8.0),
        )

    Tests inject ``sleep`` to record delays without waiting::

        client = RetryingLLMClient(inner, policy, sleep=delays.append, rng=random.Random(7))
    """

    def __init__(
        self,
        inner: LLMClientProtocol,
        policy: RetryPolicy | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.inner = inner
        self.policy = policy or RetryPolicy()
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()
        self.history: list[RetryAttempt] = []
        self.stats = RetryStats()

    def complete(self, request: LLMRequest) -> LLMResponse:
        started = self._clock()
        for attempt_index in range(self.policy.max_retries + 1):
            self.stats.attempts += 1
            try:
                return self.inner.complete(request)
            except Exception as exc:
                retryable = is_retryable_error(exc, self.policy.retryable_status_codes)
                status_code = self._status_code(exc)
                has_budget = attempt_index < self.policy.max_retries
                if retryable and has_budget:
                    delay = self.policy.delay_s(attempt_index, self._rng)
                    self.history.append(
                        RetryAttempt(
                            attempt=attempt_index + 1,
                            error_type=type(exc).__name__,
                            status_code=status_code,
                            retryable=True,
                            delay_s=delay,
                            elapsed_s=round(self._clock() - started, 6),
                        )
                    )
                    self.stats.retries += 1
                    self.stats.total_sleep_s += delay
                    self._sleep(delay)
                    continue

                self.history.append(
                    RetryAttempt(
                        attempt=attempt_index + 1,
                        error_type=type(exc).__name__,
                        status_code=status_code,
                        retryable=retryable,
                        delay_s=None,
                        elapsed_s=round(self._clock() - started, 6),
                    )
                )
                self.stats.exhausted = retryable
                self.stats.last_error_type = type(exc).__name__
                raise

        # Unreachable: the loop always returns or raises on the final attempt.
        raise RuntimeError("retry loop exited without a result")

    @staticmethod
    def _status_code(exc: BaseException) -> int | None:
        code = getattr(exc, "status_code", None)
        if code is None:
            response = getattr(exc, "response", None)
            code = getattr(response, "status_code", None)
        try:
            return int(code) if code is not None else None
        except (TypeError, ValueError):
            return None
