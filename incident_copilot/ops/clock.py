"""Simulated time: a clock that only moves when the run advances it.

``iso`` and ``parse_iso`` convert epoch seconds to and from UTC text.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol

DEFAULT_START = 1_793_743_200.0
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
UTC_OFFSET_SUFFIX = "+00:00"


class Clock(Protocol):
    """Source of simulated time."""

    def now(self) -> float:
        """Current time in epoch seconds."""

    def advance(self, seconds: float) -> None:
        """Move time forward by ``seconds``."""


class SimulatedClock:
    """A clock that only moves when told to."""

    def __init__(self, start: float = DEFAULT_START) -> None:
        self._now = float(start)

    def now(self) -> float:
        """Current time in epoch seconds."""
        return self._now

    def advance(self, seconds: float) -> None:
        """Move time forward; negative values are rejected."""
        if seconds < 0:
            raise ValueError(f"cannot advance the clock by {seconds} seconds")
        self._now += seconds


def iso(ts: float) -> str:
    """Format epoch seconds as ``YYYY-MM-DDTHH:MM:SSZ`` (whole seconds, UTC)."""
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime(ISO_FORMAT)


def parse_iso(text: str) -> float:
    """Parse ``YYYY-MM-DDTHH:MM:SSZ`` (or ``...+00:00``) into epoch seconds."""
    normalised = text.strip().replace(UTC_OFFSET_SUFFIX, "Z")
    return datetime.strptime(normalised, ISO_FORMAT).replace(tzinfo=timezone.utc).timestamp()
