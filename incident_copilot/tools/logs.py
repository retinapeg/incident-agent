"""Simulated log store and the ``get_logs`` read tool.

Lines are seeded per service from the incident world and tailed on demand.
A tail filters first (case-insensitive substring) and then keeps the last
``limit`` lines, reporting whether anything was dropped by the limit.
"""
from __future__ import annotations

from typing import Any, Iterable

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.registry import ToolHandler

DEFAULT_LIMIT = 50

GET_LOGS_SPEC = ToolSpec(
    name="get_logs",
    description="Tail recent log lines of a service, optionally filtered by a substring",
    effect=ActionEffect.READ, min_level=SupportLevel.L1,
    required_args=("service",), optional_args=("pattern", "limit"),
    cost=0.002, latency_ms=200,
)


class LogStore:
    """In-memory log lines keyed by service. Unknown services have no lines."""

    def __init__(self) -> None:
        self._lines: dict[str, list[str]] = {}

    def seed(self, service: str, lines: Iterable[str]) -> None:
        """Replace the lines of ``service``."""
        self._lines[service] = [str(line) for line in lines]

    def tail(
        self, service: str, limit: int = DEFAULT_LIMIT, pattern: str | None = None
    ) -> dict[str, Any]:
        """The last ``limit`` lines matching ``pattern``; copies, never the store's list."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ToolError("limit must be an integer >= 1")
        matching = _matching(self._lines.get(service, []), pattern)
        selected = matching[-limit:]
        return {
            "service": service,
            "lines": selected,
            "truncated": len(selected) < len(matching),
        }


def _matching(lines: list[str], pattern: str | None) -> list[str]:
    if not pattern:
        return list(lines)
    needle = str(pattern).lower()
    return [line for line in lines if needle in line.lower()]


def make_get_logs_tool(store: LogStore) -> tuple[ToolSpec, ToolHandler]:
    """Pair ``GET_LOGS_SPEC`` with a handler bound to ``store``."""
    return GET_LOGS_SPEC, store.tail
