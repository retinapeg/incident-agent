"""Per-run limits on tool calls and simulated cost.

A fresh ``Budget`` per run counts tool invocations and cost. The loop asks
``can_afford`` before each call and ``charge``s after a successful one, so a
run can never drift past its ``BudgetLimits``.
"""
from __future__ import annotations

from dataclasses import dataclass

from incident_copilot.core.errors import BudgetExceeded

COST_PRECISION = 6


@dataclass(frozen=True)
class BudgetLimits:
    """Upper bounds for one run."""

    max_tool_calls: int = 20
    max_cost: float = 1.0


class Budget:
    """Running tally of tool calls and cost against fixed limits."""

    def __init__(self, limits: BudgetLimits) -> None:
        self._limits = limits
        self._tool_calls = 0
        self._cost = 0.0

    @property
    def limits(self) -> BudgetLimits:
        """The limits this budget enforces."""
        return self._limits

    @property
    def tool_calls(self) -> int:
        """Tool calls charged so far."""
        return self._tool_calls

    @property
    def cost(self) -> float:
        """Cost charged so far, rounded to ``COST_PRECISION`` decimals."""
        return self._cost

    def can_afford(self, cost: float) -> bool:
        """True when one more call costing ``cost`` stays within both limits."""
        return self._limit_hit(cost) is None

    def charge(self, cost: float) -> None:
        """Record one call, or raise ``BudgetExceeded`` naming the limit hit."""
        hit = self._limit_hit(cost)
        if hit is not None:
            raise BudgetExceeded(f"{hit} limit reached: {self.snapshot()}")
        self._tool_calls += 1
        self._cost = round(self._cost + cost, COST_PRECISION)

    def exhausted(self) -> bool:
        """True once either limit has been reached."""
        limits = self._limits
        return self._tool_calls >= limits.max_tool_calls or self._cost >= limits.max_cost

    def remaining_calls(self) -> int:
        """Tool calls left before the limit; never negative."""
        return max(0, self._limits.max_tool_calls - self._tool_calls)

    def remaining_cost(self) -> float:
        """Cost left before the limit; never negative."""
        return max(0.0, round(self._limits.max_cost - self._cost, COST_PRECISION))

    def snapshot(self) -> dict[str, float | int]:
        """Plain-dict view for audit payloads and reports."""
        return {
            "tool_calls": self._tool_calls,
            "max_tool_calls": self._limits.max_tool_calls,
            "cost": self._cost,
            "max_cost": self._limits.max_cost,
        }

    def _limit_hit(self, cost: float) -> str | None:
        """Name of the limit one more call costing ``cost`` would break, if any."""
        if cost < 0:
            raise ValueError(f"cost must not be negative: {cost}")
        if self._tool_calls + 1 > self._limits.max_tool_calls:
            return "tool-call"
        if round(self._cost + cost, COST_PRECISION) > self._limits.max_cost:
            return "cost"
        return None
