"""Unit tests for ``incident_copilot.tools.deployments``: DeploymentStore and the get_deployment tool."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel
from incident_copilot.tools.deployments import GET_DEPLOYMENT_SPEC, DeploymentStore, make_get_deployment_tool
from incident_copilot.tools.registry import ToolRegistry

SERVICE = "payments-api"
VERSION = "2026.11.03-r2"
PREVIOUS = "2026.11.02-r7"
DEPLOYED_AT = "2026-11-03T20:55:00Z"


def _store():
    store = DeploymentStore()
    store.seed(SERVICE, VERSION, PREVIOUS, 4, DEPLOYED_AT)
    return store


class DeploymentStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = _store()

    def test_get_returns_all_five_keys(self):
        self.assertEqual(
            self.store.get(SERVICE),
            {"service": SERVICE, "version": VERSION, "previous_version": PREVIOUS,
             "replicas": 4, "deployed_at": DEPLOYED_AT},
        )

    def test_get_returns_a_copy(self):
        record = self.store.get(SERVICE)
        record["version"] = "tampered"
        record["replicas"] = 99
        self.assertEqual(self.store.get(SERVICE)["version"], VERSION)
        self.assertEqual(self.store.get(SERVICE)["replicas"], 4)

    def test_rollback_returns_new_version_and_swaps_versions(self):
        self.assertEqual(self.store.rollback(SERVICE), PREVIOUS)
        record = self.store.get(SERVICE)
        self.assertEqual(record["version"], PREVIOUS)
        self.assertEqual(record["previous_version"], VERSION)
        self.assertEqual(record["replicas"], 4)
        self.assertEqual(record["deployed_at"], DEPLOYED_AT)

    def test_rollback_twice_swaps_back(self):
        self.store.rollback(SERVICE)
        self.assertEqual(self.store.rollback(SERVICE), VERSION)
        record = self.store.get(SERVICE)
        self.assertEqual((record["version"], record["previous_version"]), (VERSION, PREVIOUS))

    def test_rollback_with_empty_previous_raises_tool_error(self):
        self.store.seed("fresh", "1.0.0", "", 2, DEPLOYED_AT)
        self.store.seed("newer", "1.0.0", None, 2, DEPLOYED_AT)
        for service in ("fresh", "newer"):
            self.assertEqual(self.store.get(service)["previous_version"], "")
            with self.assertRaises(ToolError):
                self.store.rollback(service)
            self.assertEqual(self.store.get(service)["version"], "1.0.0")

    def test_set_replicas_changes_the_count(self):
        self.store.set_replicas(SERVICE, 8)
        self.assertEqual(self.store.get(SERVICE)["replicas"], 8)
        self.store.set_replicas(SERVICE, 1)
        self.assertEqual(self.store.get(SERVICE)["replicas"], 1)

    def test_set_replicas_rejects_invalid_values(self):
        for replicas in (0, -1, 2.0, "4", True, None):
            with self.assertRaises(ToolError):
                self.store.set_replicas(SERVICE, replicas)
        self.assertEqual(self.store.get(SERVICE)["replicas"], 4)

    def test_unknown_service_raises_tool_error(self):
        with self.assertRaises(ToolError):
            self.store.get("ghost")
        with self.assertRaises(ToolError):
            self.store.rollback("ghost")
        with self.assertRaises(ToolError):
            self.store.set_replicas("ghost", 2)

    def test_seeding_again_replaces_the_record(self):
        self.store.seed(SERVICE, "3.0", "2.0", 6, "2026-11-04T00:00:00Z")
        self.assertEqual(
            self.store.get(SERVICE),
            {"service": SERVICE, "version": "3.0", "previous_version": "2.0",
             "replicas": 6, "deployed_at": "2026-11-04T00:00:00Z"},
        )

    def test_seed_coerces_field_types(self):
        self.store.seed("svc", 42, 41, "3", DEPLOYED_AT)
        record = self.store.get("svc")
        self.assertEqual((record["version"], record["previous_version"], record["replicas"]), ("42", "41", 3))

    def test_get_deployment_spec_matches_the_catalogue(self):
        spec = GET_DEPLOYMENT_SPEC
        self.assertEqual(spec.name, "get_deployment")
        self.assertIs(spec.effect, ActionEffect.READ)
        self.assertIs(spec.min_level, SupportLevel.L1)
        self.assertEqual(spec.required_args, ("service",))
        self.assertEqual(spec.optional_args, ())
        self.assertEqual(spec.cost, 0.001)
        self.assertEqual(spec.latency_ms, 90)
        self.assertFalse(spec.is_remedy)

    def test_make_get_deployment_tool_registers_and_invokes(self):
        spec, handler = make_get_deployment_tool(self.store)
        self.assertIs(spec, GET_DEPLOYMENT_SPEC)
        self.assertEqual(handler(service=SERVICE), self.store.get(SERVICE))
        registry = ToolRegistry()
        registry.register(spec, handler)
        result = registry.invoke("get_deployment", {"service": SERVICE})
        self.assertTrue(result.ok)
        self.assertEqual(result.output, self.store.get(SERVICE))
        self.assertEqual((result.cost, result.latency_ms), (0.001, 90))
        failed = registry.invoke("get_deployment", {"service": "ghost"})
        self.assertFalse(failed.ok)
        self.assertEqual(failed.error, "no deployment for ghost")


if __name__ == "__main__":
    unittest.main()
