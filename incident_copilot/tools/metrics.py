"""Simulated metric store and the ``get_metrics`` read tool.

Each series keeps a current and a baseline value. A read renders a short
time series ending at the injected clock's ``now()`` whose points are the
current value with deterministic jitter, so repeated reads are reproducible.
Remedies move the current value towards the baseline through
``reset_to_baseline`` and ``halve_gap``.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.registry import ToolHandler

if TYPE_CHECKING:
    from incident_copilot.ops.clock import Clock

POINTS_PER_READ = 12
JITTER_FRACTION = 0.02
DEFAULT_WINDOW_S = 300
VALUE_DECIMALS = 6
TIMESTAMP_DECIMALS = 3

GET_METRICS_SPEC = ToolSpec(
    name="get_metrics",
    description="Read the recent time series of one metric for a service",
    effect=ActionEffect.READ, min_level=SupportLevel.L1,
    required_args=("service", "metric"), optional_args=("window_s",),
    cost=0.001, latency_ms=120,
)


@dataclass
class MetricSeries:
    """One (service, metric) series: where it is now and where it should be."""

    service: str
    metric: str
    current: float
    baseline: float


class MetricStore:
    """In-memory metric series keyed by ``(service, metric)``."""

    def __init__(self, clock: Clock, seed: int = 7) -> None:
        self._clock = clock
        self._seed = seed
        self._series: dict[tuple[str, str], MetricSeries] = {}

    def seed_metric(self, service: str, metric: str, current: float, baseline: float) -> None:
        """Create or replace a series."""
        self._series[(service, metric)] = MetricSeries(
            service, metric, float(current), float(baseline)
        )

    def read(self, service: str, metric: str, window_s: float = DEFAULT_WINDOW_S) -> dict[str, Any]:
        """Render ``POINTS_PER_READ`` points over ``window_s`` ending now."""
        series = self._get(service, metric)
        window = _validated_window(window_s)
        end = self._clock.now()
        rng = random.Random(f"{self._seed}:{service}:{metric}")
        step = window / (POINTS_PER_READ - 1)
        points = [
            [round(end - window + i * step, TIMESTAMP_DECIMALS), _jittered(series.current, rng)]
            for i in range(POINTS_PER_READ - 1)
        ]
        points.append([round(end, TIMESTAMP_DECIMALS), series.current])
        return {"service": service, "metric": metric, "latest": series.current,
                "points": points, "window_s": window_s}

    def latest(self, service: str, metric: str) -> float:
        """The current value of a series."""
        return self._get(service, metric).current

    def set_current(self, service: str, metric: str, value: float) -> None:
        """Overwrite the current value of a series."""
        self._get(service, metric).current = float(value)

    def reset_to_baseline(self, service: str) -> list[str]:
        """Return every series of ``service`` to its baseline; list the metrics changed."""
        return self._close_gap(service, remaining=0.0)

    def halve_gap(self, service: str) -> list[str]:
        """Move every series of ``service`` halfway to baseline; list the metrics changed."""
        return self._close_gap(service, remaining=0.5)

    def _close_gap(self, service: str, remaining: float) -> list[str]:
        changed = []
        for series in self._series_for(service):
            if series.current != series.baseline:
                series.current = series.baseline + remaining * (series.current - series.baseline)
                changed.append(series.metric)
        return changed

    def metrics_for(self, service: str) -> dict[str, float]:
        """Current value of every series of ``service``, keyed by metric."""
        return {series.metric: series.current for series in self._series_for(service)}

    def _get(self, service: str, metric: str) -> MetricSeries:
        try:
            return self._series[(service, metric)]
        except KeyError:
            raise ToolError(f"no series for {service}/{metric}") from None

    def _series_for(self, service: str) -> list[MetricSeries]:
        return [series for series in self._series.values() if series.service == service]


def _validated_window(window_s: Any) -> float:
    if isinstance(window_s, bool) or not isinstance(window_s, (int, float)) or window_s <= 0:
        raise ToolError("window_s must be a positive number")
    return float(window_s)


def _jittered(value: float, rng: random.Random) -> float:
    return round(value * (1 + rng.uniform(-JITTER_FRACTION, JITTER_FRACTION)), VALUE_DECIMALS)


def make_get_metrics_tool(store: MetricStore) -> tuple[ToolSpec, ToolHandler]:
    """Pair ``GET_METRICS_SPEC`` with a handler bound to ``store``."""
    return GET_METRICS_SPEC, store.read
