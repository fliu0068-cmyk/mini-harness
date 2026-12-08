"""v0.4 / G4: LLM 429/529 exponential backoff + jitter, bounded retries."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from mini_harness.hooks import HookManager
from mini_harness.loop import (
    AgentHarness,
    MockLLMClient,
    RetryPolicy,
    RetryableLLMError,
    RetryingLLMClient,
    ScriptedTurn,
    is_retryable_error,
)
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import LLMRequest, LLMResponse, TokenUsage


class _FlakyLLM:
    """Fails ``failures`` times with ``status_code``, then returns a fixed response."""

    def __init__(self, failures: int, status_code: int = 429, text: str = "OK") -> None:
        self.failures = failures
        self.status_code = status_code
        self.text = text
        self.calls = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self.calls <= self.failures:
            raise RetryableLLMError(f"transient {self.status_code}", self.status_code)
        return LLMResponse(
            text=self.text,
            tool_calls=[],
            raw_content=[{"type": "text", "text": self.text}],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=10, output_tokens=2),
        )


class _FakeAPIStatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"http {status_code}")
        self.status_code = status_code


def _request() -> LLMRequest:
    return LLMRequest(
        system_prompt="sys",
        tools=[],
        messages=[{"role": "user", "content": "hi"}],
        turn_index=1,
        core_prefix_hash="c",
        full_prefix_hash="f",
    )


def test_exponential_backoff_sequence_and_recovery_without_jitter() -> None:
    inner = _FlakyLLM(failures=2, status_code=429)
    delays: list[float] = []
    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=3, base_delay_s=0.5, max_delay_s=8.0, jitter_ratio=0.0),
        sleep=delays.append,
    )
    response = client.complete(_request())

    assert response.text == "OK"
    assert inner.calls == 3
    assert delays == [0.5, 1.0]  # 0.5 -> 1.0 exponential, no jitter
    assert [a.attempt for a in client.history] == [1, 2]
    assert [a.status_code for a in client.history] == [429, 429]
    assert client.stats.attempts == 3
    assert client.stats.retries == 2
    assert client.stats.exhausted is False


def test_529_jitter_stays_within_band_and_delays_are_capped() -> None:
    inner = _FlakyLLM(failures=10, status_code=529)
    delays: list[float] = []
    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=3, base_delay_s=0.5, max_delay_s=1.5, jitter_ratio=0.5),
        sleep=delays.append,
        rng=random.Random(7),
    )
    with pytest.raises(RetryableLLMError):
        client.complete(_request())

    assert inner.calls == 4  # one initial call + max_retries=3, never infinite
    assert len(delays) == 3
    expected_raw = [0.5, 1.0, 1.5]  # third delay capped at max_delay_s
    for delay, raw in zip(delays, expected_raw):
        assert raw * 0.5 <= delay <= raw + 1e-9, (delay, raw)
    # Jitter must actually perturb the deterministic sequence.
    assert any(delay < raw for delay, raw in zip(delays, expected_raw))
    assert sum(delays) == pytest.approx(client.stats.total_sleep_s)


def test_retries_exhausted_raises_after_max_retries() -> None:
    inner = _FlakyLLM(failures=100, status_code=429)
    delays: list[float] = []
    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=3, base_delay_s=0.5, max_delay_s=8.0, jitter_ratio=0.0),
        sleep=delays.append,
    )
    with pytest.raises(RetryableLLMError) as exc_info:
        client.complete(_request())

    assert exc_info.value.status_code == 429
    assert inner.calls == 4  # 1 + 3 retries; clean failure, no infinite loop
    assert delays == [0.5, 1.0, 2.0]
    assert client.stats.attempts == 4
    assert client.stats.retries == 3
    assert client.stats.exhausted is True
    assert client.history[-1].delay_s is None


def test_zero_retries_disables_retry() -> None:
    inner = _FlakyLLM(failures=1, status_code=429)
    delays: list[float] = []
    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=0, base_delay_s=0.5),
        sleep=delays.append,
    )
    with pytest.raises(RetryableLLMError):
        client.complete(_request())
    assert inner.calls == 1
    assert delays == []
    assert client.stats.exhausted is True


def test_non_retryable_errors_are_not_retried() -> None:
    class _Boom:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, request: LLMRequest) -> LLMResponse:
            self.calls += 1
            raise ValueError("bad request")

    inner = _Boom()
    delays: list[float] = []
    client = RetryingLLMClient(inner, RetryPolicy(max_retries=4), sleep=delays.append)
    with pytest.raises(ValueError):
        client.complete(_request())
    assert inner.calls == 1
    assert delays == []
    assert client.stats.retries == 0
    assert client.stats.exhausted is False


def test_only_429_and_529_status_codes_are_retryable() -> None:
    assert is_retryable_error(_FakeAPIStatusError(429))
    assert is_retryable_error(_FakeAPIStatusError(529))
    assert not is_retryable_error(_FakeAPIStatusError(400))
    assert not is_retryable_error(_FakeAPIStatusError(500))

    class _Overloaded(Exception):
        pass

    _Overloaded.__name__ = "OverloadedError"
    assert is_retryable_error(_Overloaded())
    assert not is_retryable_error(ValueError("nope"))


def test_clock_injection_measures_elapsed_and_sleep_stats() -> None:
    inner = _FlakyLLM(failures=2, status_code=429)
    now = [1000.0]
    delays: list[float] = []

    def clock() -> float:
        return now[0]

    def fake_sleep(delay: float) -> None:
        delays.append(delay)
        now[0] += delay

    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=2, base_delay_s=0.5, jitter_ratio=0.0),
        sleep=fake_sleep,
        clock=clock,
    )
    client.complete(_request())

    assert delays == [0.5, 1.0]
    assert [record.elapsed_s for record in client.history] == pytest.approx([0.0, 0.5])
    assert client.stats.total_sleep_s == pytest.approx(1.5)


def test_retrying_client_integrates_with_agent_harness(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    inner = MockLLMClient(
        [
            ScriptedTurn(error=RetryableLLMError("rate limited", 429)),
            ScriptedTurn(text="RECOVERED AFTER RETRY"),
        ]
    )
    delays: list[float] = []
    client = RetryingLLMClient(
        inner,
        RetryPolicy(max_retries=2, base_delay_s=0.01, max_delay_s=0.01, jitter_ratio=0.0),
        sleep=delays.append,
    )
    summary = AgentHarness(
        llm=client, tools=registry, hooks=HookManager(), workdir=tmp_path
    ).run("retry smoke")

    assert summary.status == "completed"
    assert summary.final_text == "RECOVERED AFTER RETRY"
    assert summary.turns == 1
    assert delays == [0.01]
    assert client.stats.retries == 1


def test_retry_policy_validation() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_retries=-1)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay_s=0)
    with pytest.raises(ValueError):
        RetryPolicy(max_delay_s=0)
    with pytest.raises(ValueError):
        RetryPolicy(jitter_ratio=1.5)
    with pytest.raises(ValueError):
        RetryPolicy(retryable_status_codes=())


def test_cli_exposes_v04_configuration_flags() -> None:
    from mini_harness.cli import build_parser

    args = build_parser().parse_args(
        [
            "run",
            "task",
            "--max-concurrency",
            "3",
            "--max-pending",
            "5",
            "--llm-max-retries",
            "2",
            "--llm-base-delay",
            "0.25",
            "--llm-max-delay",
            "2.5",
            "--llm-jitter-ratio",
            "0.4",
        ]
    )
    assert args.max_concurrency == 3
    assert args.max_pending == 5
    assert args.llm_max_retries == 2
    assert args.llm_base_delay == 0.25
    assert args.llm_max_delay == 2.5
    assert args.llm_jitter_ratio == 0.4
