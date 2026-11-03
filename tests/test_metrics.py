"""Unit tests for ``incident_copilot.tools.metrics``: MetricStore and the get_metrics tool."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.tools.metrics import GET_METRICS_SPEC, MetricStore, make_get_metrics_tool
from incident_copilot.tools.registry import ToolRegistry

START = 1_793_743_200.0
SERVICE = "payments-api"


def _clock():
    return SimulatedClock(START)


def _seeded_metrics(clock=None):
    store = MetricStore(clock or _clock())
    store.seed_metric(SERVICE, "error_rate", 0.12, 0.002)
    store.seed_metric(SERVICE, "p99_latency_ms", 900.0, 150.0)
    store.seed_metric(SERVICE, "cpu", 0.4, 0.4)
    store.seed_metric("auth-service", "error_rate", 0.05, 0.001)
    return store


class MetricStoreTests(unittest.TestCase):
    def setUp(self):
        self.clock = _clock()
        self.store = _seeded_metrics(self.clock)

    def test_read_returns_twelve_points(self):
        out = self.store.read(SERVICE, "error_rate")
        self.assertEqual(len(out["points"]), 12)
        self.assertEqual(out["service"], SERVICE)
        self.assertEqual(out["metric"], "error_rate")
        self.assertEqual(out["window_s"], 300)
        self.assertEqual(set(out), {"service", "metric", "latest", "points", "window_s"})

    def test_last_point_is_latest_at_clock_now(self):
        out = self.store.read(SERVICE, "error_rate")
        self.assertEqual(out["latest"], 0.12)
        self.assertEqual(out["points"][-1], [self.clock.now(), 0.12])

    def test_first_timestamp_is_now_minus_window(self):
        out = self.store.read(SERVICE, "error_rate")
        self.assertEqual(out["points"][0][0], self.clock.now() - 300)
        custom = self.store.read(SERVICE, "error_rate", window_s=60)
        self.assertEqual(custom["points"][0][0], self.clock.now() - 60)
        self.assertEqual(custom["window_s"], 60)

    def test_read_moves_with_the_clock(self):
        self.clock.advance(120)
        out = self.store.read(SERVICE, "error_rate")
        self.assertEqual(out["points"][-1][0], START + 120)
        self.assertEqual(out["points"][0][0], START + 120 - 300)

    def test_points_are_deterministic_for_the_same_clock(self):
        first = self.store.read(SERVICE, "error_rate")
        second = self.store.read(SERVICE, "error_rate")
        self.assertEqual(first, second)
        other = _seeded_metrics(_clock()).read(SERVICE, "error_rate")
        self.assertEqual(first, other)

    def test_points_are_within_two_percent_of_current(self):
        for _, value in self.store.read(SERVICE, "error_rate")["points"]:
            self.assertLessEqual(abs(value - 0.12), 0.02 * 0.12)
        for _, value in self.store.read(SERVICE, "p99_latency_ms")["points"]:
            self.assertLessEqual(abs(value - 900.0), 0.02 * 900.0)

    def test_seeding_again_overwrites(self):
        self.store.seed_metric(SERVICE, "error_rate", 0.5, 0.01)
        self.assertEqual(self.store.latest(SERVICE, "error_rate"), 0.5)
        self.store.reset_to_baseline(SERVICE)
        self.assertEqual(self.store.latest(SERVICE, "error_rate"), 0.01)

    def test_latest_for_unknown_series_raises_tool_error(self):
        with self.assertRaises(ToolError):
            self.store.latest(SERVICE, "memory")
        with self.assertRaises(ToolError):
            self.store.latest("ghost", "error_rate")
        with self.assertRaises(ToolError):
            self.store.read("ghost", "error_rate")

    def test_set_current_changes_latest(self):
        self.store.set_current(SERVICE, "error_rate", 0.03)
        self.assertEqual(self.store.latest(SERVICE, "error_rate"), 0.03)
        self.assertEqual(self.store.read(SERVICE, "error_rate")["latest"], 0.03)

    def test_reset_to_baseline_lists_changed_metrics_only(self):
        changed = self.store.reset_to_baseline(SERVICE)
        self.assertEqual(changed, ["error_rate", "p99_latency_ms"])
        self.assertEqual(self.store.latest(SERVICE, "error_rate"), 0.002)
        self.assertEqual(self.store.latest(SERVICE, "p99_latency_ms"), 150.0)
        self.assertEqual(self.store.latest(SERVICE, "cpu"), 0.4)
        self.assertEqual(self.store.latest("auth-service", "error_rate"), 0.05)
        self.assertEqual(self.store.reset_to_baseline(SERVICE), [])

    def test_halve_gap_moves_current_halfway_to_baseline(self):
        changed = self.store.halve_gap(SERVICE)
        self.assertEqual(changed, ["error_rate", "p99_latency_ms"])
        self.assertEqual(self.store.latest(SERVICE, "error_rate"), 0.061)
        self.assertEqual(self.store.latest(SERVICE, "p99_latency_ms"), 525.0)
        self.assertEqual(self.store.latest(SERVICE, "cpu"), 0.4)
        self.store.halve_gap(SERVICE)
        self.assertEqual(self.store.latest(SERVICE, "p99_latency_ms"), 337.5)

    def test_metrics_for_returns_current_values_of_that_service(self):
        self.assertEqual(
            self.store.metrics_for(SERVICE),
            {"error_rate": 0.12, "p99_latency_ms": 900.0, "cpu": 0.4},
        )
        self.assertEqual(self.store.metrics_for("ghost"), {})

    def test_invalid_window_raises_tool_error(self):
        for window in (0, -5, "300", True, None):
            with self.assertRaises(ToolError):
                self.store.read(SERVICE, "error_rate", window_s=window)


class GetMetricsToolTests(unittest.TestCase):
    def test_spec_matches_the_catalogue(self):
        spec, _ = make_get_metrics_tool(_seeded_metrics())
        self.assertIs(spec, GET_METRICS_SPEC)
        self.assertEqual(spec.name, "get_metrics")
        self.assertIs(spec.effect, ActionEffect.READ)
        self.assertIs(spec.min_level, SupportLevel.L1)
        self.assertEqual(spec.required_args, ("service", "metric"))
        self.assertEqual(spec.optional_args, ("window_s",))
        self.assertEqual(spec.cost, 0.001)
        self.assertEqual(spec.latency_ms, 120)
        self.assertFalse(spec.is_remedy)

    def test_handler_output_matches_read(self):
        store = _seeded_metrics()
        _, handler = make_get_metrics_tool(store)
        self.assertEqual(handler(service=SERVICE, metric="error_rate"), store.read(SERVICE, "error_rate"))
        self.assertEqual(
            handler(service=SERVICE, metric="error_rate", window_s=60),
            store.read(SERVICE, "error_rate", window_s=60),
        )

    def test_registers_and_invokes_through_registry(self):
        store = _seeded_metrics()
        registry = ToolRegistry()
        registry.register(*make_get_metrics_tool(store))
        result = registry.invoke("get_metrics", {"service": SERVICE, "metric": "error_rate"})
        self.assertTrue(result.ok)
        self.assertEqual(result.output, store.read(SERVICE, "error_rate"))
        self.assertEqual((result.cost, result.latency_ms), (0.001, 120))
        failed = registry.invoke("get_metrics", {"service": SERVICE, "metric": "memory"})
        self.assertFalse(failed.ok)
        self.assertEqual(failed.error, f"no series for {SERVICE}/memory")


if __name__ == "__main__":
    unittest.main()
