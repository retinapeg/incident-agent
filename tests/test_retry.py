"""Unit tests for ``incident_copilot.ops.retry``: RetryPolicy, backoff_delay, retry_call.

Contract: docs/ARCHITECTURE.md section 9. Backoff is modelled by advancing
the simulated clock, never by sleeping, so every delay here is asserted as an
exact clock movement.
"""
from __future__ import annotations

import dataclasses
import unittest
from typing import Any, Callable

from incident_copilot.core.errors import RetryExhausted, ToolError, TransientToolError
from incident_copilot.ops.clock import DEFAULT_START, SimulatedClock
from incident_copilot.ops.retry import RetryPolicy, backoff_delay, retry_call


def scripted(errors: list[BaseException], result: Any = "ok") -> tuple[Callable[[], Any], list[int]]:
    """Return ``(fn, calls)``: fn raises each error in turn, then returns ``result``."""
    calls: list[int] = []
    pending = list(errors)

    def fn() -> Any:
        calls.append(len(calls) + 1)
        if pending:
            raise pending.pop(0)
        return result

    return fn, calls


def three_transient_errors() -> list[TransientToolError]:
    return [TransientToolError("first"), TransientToolError("second"), TransientToolError("third")]


class RetryPolicyTests(unittest.TestCase):
    def test_default_attempts_is_three(self) -> None:
        self.assertEqual(RetryPolicy().attempts, 3)

    def test_default_base_delay_is_half_a_second(self) -> None:
        self.assertEqual(RetryPolicy().base_delay_s, 0.5)

    def test_default_multiplier_is_two(self) -> None:
        self.assertEqual(RetryPolicy().multiplier, 2.0)

    def test_default_max_delay_is_eight_seconds(self) -> None:
        self.assertEqual(RetryPolicy().max_delay_s, 8.0)

    def test_zero_attempts_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(attempts=0)

    def test_single_attempt_is_allowed(self) -> None:
        self.assertEqual(RetryPolicy(attempts=1).attempts, 1)

    def test_multiplier_below_one_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(multiplier=0.5)

    def test_multiplier_of_exactly_one_is_allowed(self) -> None:
        self.assertEqual(RetryPolicy(multiplier=1.0).multiplier, 1.0)

    def test_negative_base_delay_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(base_delay_s=-0.1)

    def test_negative_max_delay_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(max_delay_s=-1.0)

    def test_policy_is_frozen(self) -> None:
        with self.assertRaises(dataclasses.FrozenInstanceError):
            RetryPolicy().attempts = 5  # type: ignore[misc]


class BackoffDelayTests(unittest.TestCase):
    def test_first_attempt_waits_the_base_delay(self) -> None:
        self.assertEqual(backoff_delay(RetryPolicy(), 1), 0.5)

    def test_second_attempt_doubles(self) -> None:
        self.assertEqual(backoff_delay(RetryPolicy(), 2), 1.0)

    def test_third_attempt_doubles_again(self) -> None:
        self.assertEqual(backoff_delay(RetryPolicy(), 3), 2.0)

    def test_sixth_attempt_is_capped_at_max_delay(self) -> None:
        self.assertEqual(backoff_delay(RetryPolicy(), 6), 8.0)

    def test_attempt_zero_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            backoff_delay(RetryPolicy(), 0)

    def test_multiplier_of_one_keeps_the_delay_constant(self) -> None:
        self.assertEqual(backoff_delay(RetryPolicy(multiplier=1.0), 4), 0.5)


class RetryCallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = SimulatedClock()
        self.policy = RetryPolicy()

    def elapsed(self) -> float:
        return self.clock.now() - DEFAULT_START

    def test_first_success_returns_result_and_one_attempt(self) -> None:
        fn, _ = scripted([], result=42)
        self.assertEqual(retry_call(fn, self.policy, self.clock), (42, 1))

    def test_first_success_does_not_advance_the_clock(self) -> None:
        fn, _ = scripted([])
        retry_call(fn, self.policy, self.clock)
        self.assertEqual(self.elapsed(), 0.0)

    def test_one_transient_failure_then_success_uses_two_attempts(self) -> None:
        fn, _ = scripted([TransientToolError("blip")])
        self.assertEqual(retry_call(fn, self.policy, self.clock), ("ok", 2))

    def test_one_transient_failure_advances_clock_by_base_delay(self) -> None:
        fn, _ = scripted([TransientToolError("blip")])
        retry_call(fn, self.policy, self.clock)
        self.assertEqual(self.elapsed(), 0.5)

    def test_three_failures_raise_retry_exhausted(self) -> None:
        fn, _ = scripted(three_transient_errors())
        with self.assertRaises(RetryExhausted):
            retry_call(fn, self.policy, self.clock)

    def test_retry_exhausted_reports_three_attempts(self) -> None:
        fn, _ = scripted(three_transient_errors())
        with self.assertRaises(RetryExhausted) as ctx:
            retry_call(fn, self.policy, self.clock)
        self.assertEqual(ctx.exception.attempts, 3)

    def test_retry_exhausted_carries_the_final_error(self) -> None:
        errors = three_transient_errors()
        fn, _ = scripted(errors)
        with self.assertRaises(RetryExhausted) as ctx:
            retry_call(fn, self.policy, self.clock)
        self.assertIs(ctx.exception.last_error, errors[-1])

    def test_retry_exhausted_is_chained_from_the_final_error(self) -> None:
        errors = three_transient_errors()
        fn, _ = scripted(errors)
        with self.assertRaises(RetryExhausted) as ctx:
            retry_call(fn, self.policy, self.clock)
        self.assertIs(ctx.exception.__cause__, errors[-1])

    def test_three_failures_advance_clock_by_the_first_two_delays(self) -> None:
        fn, _ = scripted(three_transient_errors())
        with self.assertRaises(RetryExhausted):
            retry_call(fn, self.policy, self.clock)
        self.assertEqual(self.elapsed(), 1.5)

    def test_non_retryable_tool_error_propagates_untouched(self) -> None:
        error = ToolError("fatal")
        fn, _ = scripted([error])
        with self.assertRaises(ToolError) as ctx:
            retry_call(fn, self.policy, self.clock)
        self.assertIs(ctx.exception, error)

    def test_non_retryable_error_is_raised_after_exactly_one_call(self) -> None:
        fn, calls = scripted([ToolError("fatal")])
        with self.assertRaises(ToolError):
            retry_call(fn, self.policy, self.clock)
        self.assertEqual(len(calls), 1)

    def test_non_retryable_error_does_not_advance_the_clock(self) -> None:
        fn, _ = scripted([ToolError("fatal")])
        with self.assertRaises(ToolError):
            retry_call(fn, self.policy, self.clock)
        self.assertEqual(self.elapsed(), 0.0)

    def test_custom_retry_on_retries_key_error(self) -> None:
        fn, _ = scripted([KeyError("k")])
        result = retry_call(fn, self.policy, self.clock, retry_on=(KeyError,))
        self.assertEqual(result, ("ok", 2))

    def test_custom_retry_on_stops_retrying_transient_tool_error(self) -> None:
        fn, calls = scripted([TransientToolError("blip")])
        with self.assertRaises(TransientToolError):
            retry_call(fn, self.policy, self.clock, retry_on=(KeyError,))
        self.assertEqual(len(calls), 1)

    def test_always_failing_fn_is_called_exactly_attempts_times(self) -> None:
        calls: list[int] = []

        def fn() -> None:
            calls.append(1)
            raise TransientToolError("always")

        with self.assertRaises(RetryExhausted):
            retry_call(fn, RetryPolicy(attempts=4), self.clock)
        self.assertEqual(len(calls), 4)

    def test_single_attempt_policy_never_advances_the_clock(self) -> None:
        fn, _ = scripted([TransientToolError("blip")])
        with self.assertRaises(RetryExhausted):
            retry_call(fn, RetryPolicy(attempts=1), self.clock)
        self.assertEqual(self.elapsed(), 0.0)
