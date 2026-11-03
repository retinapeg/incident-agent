"""Unit tests for ``incident_copilot.ops.budget``: BudgetLimits and Budget.

Contract: docs/ARCHITECTURE.md section 9. ``charge`` raises ``BudgetExceeded``
rather than drifting past the tool-call or cost limit.
"""
from __future__ import annotations

import dataclasses
import unittest

from incident_copilot.core.errors import BudgetExceeded
from incident_copilot.ops.budget import Budget, BudgetLimits


def make_budget(max_tool_calls: int = 20, max_cost: float = 1.0) -> Budget:
    return Budget(BudgetLimits(max_tool_calls=max_tool_calls, max_cost=max_cost))


def calls_exhausted() -> Budget:
    """A budget allowing three calls that has already made all three."""
    budget = make_budget(max_tool_calls=3)
    for _ in range(3):
        budget.charge(0.0)
    return budget


def cost_exhausted() -> Budget:
    """A budget with max_cost 0.5 charged 0.2 then 0.3: exactly at its limit."""
    budget = make_budget(max_cost=0.5)
    budget.charge(0.2)
    budget.charge(0.3)
    return budget


class BudgetLimitsTests(unittest.TestCase):
    def test_default_max_tool_calls_is_twenty(self) -> None:
        self.assertEqual(BudgetLimits().max_tool_calls, 20)

    def test_default_max_cost_is_one(self) -> None:
        self.assertEqual(BudgetLimits().max_cost, 1.0)

    def test_assigning_a_field_raises_frozen_instance_error(self) -> None:
        limits = BudgetLimits()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            limits.max_cost = 2.0  # type: ignore[misc]


class BudgetTests(unittest.TestCase):
    def test_fresh_budget_has_zero_tool_calls(self) -> None:
        self.assertEqual(make_budget().tool_calls, 0)

    def test_fresh_budget_has_zero_cost(self) -> None:
        self.assertEqual(make_budget().cost, 0.0)

    def test_fresh_budget_is_not_exhausted(self) -> None:
        self.assertFalse(make_budget().exhausted())

    def test_limits_property_returns_the_given_limits(self) -> None:
        limits = BudgetLimits(max_tool_calls=3, max_cost=0.5)
        self.assertIs(Budget(limits).limits, limits)

    def test_charge_increments_tool_calls_by_one(self) -> None:
        budget = make_budget()
        budget.charge(0.01)
        self.assertEqual(budget.tool_calls, 1)

    def test_charge_adds_cost(self) -> None:
        budget = make_budget()
        budget.charge(0.25)
        self.assertEqual(budget.cost, 0.25)

    def test_charging_a_tenth_three_times_is_exactly_three_tenths(self) -> None:
        budget = make_budget()
        for _ in range(3):
            budget.charge(0.1)
        self.assertEqual(budget.cost, 0.3)

    def test_charge_rounds_cost_to_six_decimals(self) -> None:
        budget = make_budget()
        budget.charge(0.1234567)
        self.assertEqual(budget.cost, 0.123457)

    def test_can_afford_a_free_call_with_one_call_left(self) -> None:
        budget = make_budget(max_tool_calls=3)
        budget.charge(0.0)
        budget.charge(0.0)
        self.assertTrue(budget.can_afford(0.0))

    def test_cannot_afford_a_free_call_once_call_limit_is_reached(self) -> None:
        self.assertFalse(calls_exhausted().can_afford(0.0))

    def test_exhausted_once_call_limit_is_reached(self) -> None:
        self.assertTrue(calls_exhausted().exhausted())

    def test_charge_past_call_limit_raises_budget_exceeded_naming_tool_calls(self) -> None:
        with self.assertRaises(BudgetExceeded) as ctx:
            calls_exhausted().charge(0.0)
        self.assertIn("tool-call", str(ctx.exception))

    def test_charge_past_call_limit_leaves_tool_calls_unchanged(self) -> None:
        budget = calls_exhausted()
        with self.assertRaises(BudgetExceeded):
            budget.charge(0.0)
        self.assertEqual(budget.tool_calls, 3)

    def test_can_afford_a_charge_that_lands_exactly_on_max_cost(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.2)
        self.assertTrue(budget.can_afford(0.3))

    def test_charging_exactly_up_to_max_cost_succeeds(self) -> None:
        self.assertEqual(cost_exhausted().cost, 0.5)

    def test_cannot_afford_one_millionth_past_max_cost(self) -> None:
        self.assertFalse(cost_exhausted().can_afford(0.000001))

    def test_exhausted_once_cost_limit_is_reached(self) -> None:
        self.assertTrue(cost_exhausted().exhausted())

    def test_not_exhausted_just_below_max_cost(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.499999)
        self.assertFalse(budget.exhausted())

    def test_charge_past_cost_limit_raises_budget_exceeded_naming_cost(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.4)
        with self.assertRaises(BudgetExceeded) as ctx:
            budget.charge(0.2)
        self.assertIn("cost", str(ctx.exception))

    def test_failed_charge_leaves_cost_unchanged(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.4)
        with self.assertRaises(BudgetExceeded):
            budget.charge(0.2)
        self.assertEqual(budget.cost, 0.4)

    def test_failed_charge_leaves_tool_calls_unchanged(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.4)
        with self.assertRaises(BudgetExceeded):
            budget.charge(0.2)
        self.assertEqual(budget.tool_calls, 1)

    def test_remaining_calls_on_fresh_budget_equals_the_limit(self) -> None:
        self.assertEqual(make_budget(max_tool_calls=3).remaining_calls(), 3)

    def test_remaining_calls_mid_way(self) -> None:
        budget = make_budget(max_tool_calls=3)
        budget.charge(0.0)
        self.assertEqual(budget.remaining_calls(), 2)

    def test_remaining_calls_is_zero_when_exhausted(self) -> None:
        self.assertEqual(calls_exhausted().remaining_calls(), 0)

    def test_remaining_calls_is_never_negative_with_a_zero_limit(self) -> None:
        self.assertEqual(make_budget(max_tool_calls=0).remaining_calls(), 0)

    def test_remaining_cost_on_fresh_budget_equals_the_limit(self) -> None:
        self.assertEqual(make_budget(max_cost=0.5).remaining_cost(), 0.5)

    def test_remaining_cost_mid_way(self) -> None:
        budget = make_budget(max_cost=0.5)
        budget.charge(0.2)
        self.assertEqual(budget.remaining_cost(), 0.3)

    def test_remaining_cost_is_zero_when_exhausted(self) -> None:
        self.assertEqual(cost_exhausted().remaining_cost(), 0.0)

    def test_remaining_cost_is_never_negative_with_a_zero_limit(self) -> None:
        self.assertEqual(make_budget(max_cost=0.0).remaining_cost(), 0.0)

    def test_snapshot_of_fresh_budget(self) -> None:
        self.assertEqual(
            make_budget(max_tool_calls=3, max_cost=0.5).snapshot(),
            {"tool_calls": 0, "max_tool_calls": 3, "cost": 0.0, "max_cost": 0.5},
        )

    def test_snapshot_reflects_charges(self) -> None:
        budget = make_budget(max_tool_calls=3, max_cost=0.5)
        budget.charge(0.2)
        self.assertEqual(
            budget.snapshot(),
            {"tool_calls": 1, "max_tool_calls": 3, "cost": 0.2, "max_cost": 0.5},
        )

    def test_can_afford_negative_cost_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            make_budget().can_afford(-0.01)

    def test_charge_negative_cost_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            make_budget().charge(-0.01)

    def test_rejected_negative_charge_leaves_budget_untouched(self) -> None:
        budget = make_budget()
        with self.assertRaises(ValueError):
            budget.charge(-0.01)
        self.assertEqual((budget.tool_calls, budget.cost), (0, 0.0))
