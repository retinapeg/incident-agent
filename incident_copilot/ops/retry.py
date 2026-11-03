"""Bounded retries with exponential backoff on the simulated clock.

Retrying a tool call must not touch the wall clock: backoff is modelled by
advancing the run's ``Clock``, so latency stays reproducible and the audit
trail shows exactly how long each recovery took.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from incident_copilot.core.errors import RetryExhausted, TransientToolError
from incident_copilot.ops.clock import Clock

DEFAULT_RETRY_ON: tuple[type[BaseException], ...] = (TransientToolError,)


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try and how long to wait between attempts."""

    attempts: int = 3
    base_delay_s: float = 0.5
    multiplier: float = 2.0
    max_delay_s: float = 8.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError(f"attempts must be >= 1: {self.attempts}")
        if self.base_delay_s < 0 or self.max_delay_s < 0:
            raise ValueError("base_delay_s and max_delay_s must not be negative")
        if self.multiplier < 1:
            raise ValueError(f"multiplier must be >= 1: {self.multiplier}")


def backoff_delay(policy: RetryPolicy, attempt: int) -> float:
    """Delay after the 1-based ``attempt`` fails, capped at ``max_delay_s``."""
    if attempt < 1:
        raise ValueError(f"attempt must be >= 1: {attempt}")
    delay = policy.base_delay_s * policy.multiplier ** (attempt - 1)
    return min(delay, policy.max_delay_s)


def retry_call(
    fn: Callable[[], Any],
    policy: RetryPolicy,
    clock: Clock,
    retry_on: tuple[type[BaseException], ...] = DEFAULT_RETRY_ON,
) -> tuple[Any, int]:
    """Call ``fn`` until it succeeds or ``policy.attempts`` is used up.

    Returns ``(result, attempts_used)``. Exceptions not listed in
    ``retry_on`` propagate untouched; after the final retryable failure
    ``RetryExhausted`` is raised with the last error attached.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn(), attempt
        except retry_on as exc:
            if attempt >= policy.attempts:
                raise RetryExhausted(attempt, exc) from exc
            clock.advance(backoff_delay(policy, attempt))
