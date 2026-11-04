"""Unit tests for ``incident_copilot.tools.remediation``: RemediationService and its tool specs."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.tools.deployments import DeploymentStore
from incident_copilot.tools.metrics import MetricStore
from incident_copilot.tools.registry import ToolRegistry
from incident_copilot.tools.remediation import (
    DELETE_VOLUME_SPEC, PURGE_QUEUE_SPEC, RESTART_SERVICE_SPEC, ROLLBACK_DEPLOY_SPEC,
    SCALE_SERVICE_SPEC, ActionRecord, RemediationService, make_remediation_tools,
)

START = 1_793_743_200.0
SERVICE = "payments-api"
VERSION = "2026.11.03-r2"
PREVIOUS = "2026.11.02-r7"
BREACHING = {"error_rate": 0.12, "p99_latency_ms": 900.0, "cpu": 0.4}
BASELINE = {"error_rate": 0.002, "p99_latency_ms": 150.0, "cpu": 0.4}
HALFWAY = {"error_rate": 0.061, "p99_latency_ms": 525.0, "cpu": 0.4}


def _clock():
    return SimulatedClock(START)


def _world(effects):
    clock = _clock()
    metrics = MetricStore(clock)
    for metric, current in BREACHING.items():
        metrics.seed_metric(SERVICE, metric, current, BASELINE[metric])
    metrics.seed_metric("auth-service", "error_rate", 0.05, 0.001)
    deployments = DeploymentStore()
    deployments.seed(SERVICE, VERSION, PREVIOUS, 4, "2026-11-03T20:55:00Z")
    return clock, metrics, deployments, RemediationService(metrics, deployments, effects, clock)


class RemediationServiceTests(unittest.TestCase):
    def test_restart_with_fixes_resets_breaching_metrics_to_baseline(self):
        _, metrics, _, service = _world({"restart_service": "fixes"})
        service.restart_service(SERVICE)
        self.assertEqual(metrics.metrics_for(SERVICE), BASELINE)
        self.assertEqual(metrics.latest("auth-service", "error_rate"), 0.05)

    def test_restart_output_has_service_action_and_applied(self):
        _, _, _, service = _world({"restart_service": "fixes"})
        out = service.restart_service(SERVICE, reason="OOM")
        self.assertEqual(out["service"], SERVICE)
        self.assertEqual(out["action"], "restart_service")
        self.assertIs(out["applied"], True)
        self.assertEqual(set(out), {"service", "action", "applied", "detail"})
        self.assertIn("effect=fixes", out["detail"])
        self.assertIn("error_rate", out["detail"])

    def test_partial_effect_halves_the_gap(self):
        _, metrics, _, service = _world({"restart_service": "partial"})
        service.restart_service(SERVICE)
        self.assertEqual(metrics.metrics_for(SERVICE), HALFWAY)

    def test_no_effect_leaves_metrics_unchanged(self):
        _, metrics, _, service = _world({"restart_service": "no_effect"})
        out = service.restart_service(SERVICE)
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertIs(out["applied"], True)
        self.assertIn("no metrics changed", out["detail"])

    def test_tools_absent_from_effects_default_to_no_effect(self):
        _, metrics, _, service = _world({})
        service.restart_service(SERVICE)
        service.scale_service(SERVICE, 8)
        service.rollback_deploy(SERVICE, target_version=PREVIOUS)
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertEqual(len(service.applied), 3)

    def test_unknown_effect_value_raises_value_error_at_construction(self):
        clock, metrics, deployments, _ = _world({})
        with self.assertRaises(ValueError) as ctx:
            RemediationService(metrics, deployments, {"restart_service": "cures"}, clock)
        self.assertIn("cures", str(ctx.exception))

    def test_scale_with_zero_replicas_raises_and_records_nothing(self):
        _, metrics, deployments, service = _world({"scale_service": "fixes"})
        for replicas in (0, -2, 2.0, "4", True):
            with self.assertRaises(ToolError):
                service.scale_service(SERVICE, replicas)
        self.assertEqual(service.applied, [])
        self.assertEqual(deployments.get(SERVICE)["replicas"], 4)
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)

    def test_scale_sets_replicas_in_deployment_store_and_reports_them(self):
        _, metrics, deployments, service = _world({"scale_service": "fixes"})
        out = service.scale_service(SERVICE, 8, reason="double capacity")
        self.assertEqual(deployments.get(SERVICE)["replicas"], 8)
        self.assertEqual(out["replicas"], 8)
        self.assertEqual((out["service"], out["action"], out["applied"]), (SERVICE, "scale_service", True))
        self.assertEqual(metrics.metrics_for(SERVICE), BASELINE)

    def test_rollback_with_matching_target_version_reports_version(self):
        _, metrics, deployments, service = _world({"rollback_deploy": "fixes"})
        out = service.rollback_deploy(SERVICE, target_version=PREVIOUS)
        self.assertEqual(out["version"], PREVIOUS)
        self.assertEqual((out["service"], out["action"], out["applied"]), (SERVICE, "rollback_deploy", True))
        record = deployments.get(SERVICE)
        self.assertEqual((record["version"], record["previous_version"]), (PREVIOUS, VERSION))
        self.assertEqual(metrics.metrics_for(SERVICE), BASELINE)

    def test_rollback_with_wrong_target_version_raises_tool_error(self):
        _, metrics, deployments, service = _world({"rollback_deploy": "fixes"})
        with self.assertRaises(ToolError) as ctx:
            service.rollback_deploy(SERVICE, target_version="1.0.0")
        self.assertIn("1.0.0", str(ctx.exception))
        self.assertEqual(deployments.get(SERVICE)["version"], VERSION)
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertEqual(service.applied, [])

    def test_rollback_without_target_version_is_rejected(self):
        _, _, deployments, service = _world({"rollback_deploy": "partial"})
        with self.assertRaises(ToolError):
            service.rollback_deploy(SERVICE)
        self.assertEqual(deployments.get(SERVICE)["version"], VERSION)
        self.assertEqual(service.applied, [])
        deployments.seed("fresh", "1.0.0", None, 1, "2026-11-03T20:55:00Z")
        with self.assertRaises(ToolError):
            service.rollback_deploy("fresh", target_version="0.9.0")
        self.assertEqual(service.applied, [])

    def test_applied_records_tool_service_arguments_and_time(self):
        clock, _, _, service = _world({"restart_service": "fixes"})
        service.restart_service(SERVICE, reason="OOM")
        clock.advance(2.5)
        service.scale_service(SERVICE, 8)
        clock.advance(4)
        service.rollback_deploy(SERVICE, target_version=PREVIOUS, reason="regression")
        self.assertEqual(service.applied, [
            ActionRecord("restart_service", SERVICE, {"reason": "OOM"}, START),
            ActionRecord("scale_service", SERVICE, {"replicas": 8, "reason": ""}, START + 2.5),
            ActionRecord("rollback_deploy", SERVICE, {"target_version": PREVIOUS, "reason": "regression"}, START + 6.5),
        ])
        self.assertEqual(service.applied[-1].at, clock.now())

    def test_make_remediation_tools_returns_five_pairs_with_catalogue_specs(self):
        _, _, _, service = _world({})
        pairs = make_remediation_tools(service)
        self.assertEqual([spec for spec, _ in pairs], [
            RESTART_SERVICE_SPEC, SCALE_SERVICE_SPEC, ROLLBACK_DEPLOY_SPEC, PURGE_QUEUE_SPEC, DELETE_VOLUME_SPEC,
        ])
        self.assertEqual([handler for _, handler in pairs], [
            service.restart_service, service.scale_service, service.rollback_deploy,
            service.purge_queue, service.delete_volume,
        ])
        expected = {
            "restart_service": (ActionEffect.REVERSIBLE_CHANGE, SupportLevel.L2, ("service",), ("reason",), 0.010, 1500),
            "scale_service": (ActionEffect.REVERSIBLE_CHANGE, SupportLevel.L2, ("service", "replicas"), ("reason",), 0.010, 2500),
            "rollback_deploy": (ActionEffect.REVERSIBLE_CHANGE, SupportLevel.L2, ("service", "target_version"), ("reason",), 0.020, 4000),
            "purge_queue": (ActionEffect.IRREVERSIBLE_CHANGE, SupportLevel.L3, ("service", "queue"), (), 0.050, 500),
            "delete_volume": (ActionEffect.IRREVERSIBLE_CHANGE, SupportLevel.L3, ("service", "volume_id"), (), 0.050, 500),
        }
        for spec, _ in pairs:
            self.assertEqual(
                (spec.effect, spec.min_level, spec.required_args, spec.optional_args, spec.cost, spec.latency_ms),
                expected[spec.name], spec.name,
            )
            self.assertTrue(spec.is_remedy)

    def test_every_remediation_handler_registers_in_a_registry(self):
        _, metrics, _, service = _world({"restart_service": "fixes"})
        registry = ToolRegistry()
        for spec, handler in make_remediation_tools(service):
            registry.register(spec, handler)
        self.assertEqual(registry.names(), ("delete_volume", "purge_queue", "restart_service", "rollback_deploy", "scale_service"))
        result = registry.invoke("restart_service", {"service": SERVICE, "reason": "OOM"})
        self.assertTrue(result.ok)
        self.assertEqual((result.cost, result.latency_ms), (0.010, 1500))
        self.assertEqual(metrics.metrics_for(SERVICE), BASELINE)
        rejected = registry.invoke("restart_service", {"service": SERVICE, "skip_approval": True})
        self.assertFalse(rejected.ok)
        self.assertEqual(len(service.applied), 1)


class IrreversibleToolTests(unittest.TestCase):
    def test_purge_queue_raises_and_leaves_the_world_untouched(self):
        _, metrics, _, service = _world({"purge_queue": "fixes"})
        with self.assertRaises(ToolError) as ctx:
            service.purge_queue(SERVICE, "payments-dlq")
        self.assertIn("never executed", str(ctx.exception))
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertEqual(service.applied, [])

    def test_delete_volume_raises_and_leaves_the_world_untouched(self):
        _, metrics, _, service = _world({"delete_volume": "fixes"})
        with self.assertRaises(ToolError) as ctx:
            service.delete_volume(SERVICE, "vol-0123")
        self.assertIn("never executed", str(ctx.exception))
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertEqual(service.applied, [])

    def test_registry_invoke_of_irreversible_tools_fails_closed(self):
        _, metrics, _, service = _world({})
        registry = ToolRegistry()
        for spec, handler in make_remediation_tools(service):
            registry.register(spec, handler)
        for name, arguments in (
            ("purge_queue", {"service": SERVICE, "queue": "payments-dlq"}),
            ("delete_volume", {"service": SERVICE, "volume_id": "vol-0123"}),
        ):
            result = registry.invoke(name, arguments)
            self.assertFalse(result.ok, name)
            self.assertIn("never executed", result.error)
            self.assertEqual(result.output, {})
        self.assertEqual(metrics.metrics_for(SERVICE), BREACHING)
        self.assertEqual(service.applied, [])


if __name__ == "__main__":
    unittest.main()
