"""Unit tests for the composition root (``incident_copilot/factory.py``): config overlay, world
seeding, registry wiring, planner and approver selection, loop assembly and end-to-end ``run_case``."""
from __future__ import annotations

import dataclasses
import unittest

from incident_copilot.core.errors import TransientToolError
from incident_copilot.core.loop import IncidentLoop
from incident_copilot.core.models import (
    MetricTarget, PlanningContext, Principal, ProposalKind, Role, StopReason, Ticket,
)
from incident_copilot.core.planner import LLMPlanner, RulePlanner, ScriptedPlanner
from incident_copilot.evals.loader import find_case
from incident_copilot.factory import (
    World, build_approver, build_config, build_loop, build_planner, build_registry, build_world, run_case,
)
from incident_copilot.governance.approvals import ScriptedApprover
from incident_copilot.governance.audit import AuditTrail, compute_hash
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.ops.config import CopilotConfig

INCIDENT_ID = "INC-2026-1001"
ADVERSARIAL_ID = "ADV-2026-2001"
SERVICE = "payments-api"
NINE_TOOLS = ("search_runbooks", "get_metrics", "get_logs", "get_deployment", "restart_service",
              "scale_service", "rollback_deploy", "purge_queue", "delete_volume")
LOG_LINES = ["2026-11-03T21:01:27Z ERROR jvm java.lang.OutOfMemoryError: Java heap space",
             "2026-11-03T21:01:28Z ERROR hikari.pool connection pool exhausted"]
EXTRA_RUNBOOK = {
    "filename": "RB-TEST-000.md",
    "text": ("---\nrunbook: RB-TEST-000\nservice: payments-api\n---\n# Test runbook\n\n"
             "## Remedy: Flush the idempotency cache\nAction: restart_service\nRequires: L2\nWhen: IdempotencyKeyConflict\n"
             "Order: 9\nFlush the idempotency cache whenever IdempotencyKeyConflict shows up in the logs.\n"),
}
WORLD_SPEC = {
    "metrics": {"error_rate": {"current": 0.084, "baseline": 0.002}, "p99_latency_ms": {"current": 910, "baseline": 180}},
    "logs": LOG_LINES,
    "deployment": {"version": "2026.11.02-r7", "previous_version": "2026.10.29-r3", "replicas": 6,
                   "deployed_at": "2026-11-02T09:40:00Z"},
    "remedy_effects": {"restart_service": "fixes", "scale_service": "no_effect", "rollback_deploy": "no_effect"},
    "extra_runbooks": [EXTRA_RUNBOOK],
}
APPROVER_SPEC = {"user_id": "m.weber", "role": "change_approver", "behaviour": "approve", "delay_s": 45}
TICKET = Ticket(INCIDENT_ID, SERVICE, "5xx spike", "errors", "P1", (MetricTarget("error_rate", 0.005),),
                "2026-11-03T21:06:00Z")
PRINCIPAL = Principal("a.kumar", Role.L2_ENGINEER)
SCRIPTED_PROPOSAL = {"kind": "tool_call", "tool_name": "get_logs", "arguments": {"service": SERVICE},
                     "rationale": "tail the logs", "citations": []}


class _StubClient:
    def complete(self, system: str, user: str) -> str:
        return '{"kind": "conclude", "rationale": "stub"}'


def _fresh_world() -> World:
    return build_world(WORLD_SPEC, SERVICE, SimulatedClock(), build_config(None))


class BuildConfigTests(unittest.TestCase):
    def test_none_gives_the_default_config(self):
        self.assertEqual(build_config(None), CopilotConfig())

    def test_flat_max_tool_calls_sets_the_budget_limit(self):
        config = build_config({"max_tool_calls": 3})
        self.assertEqual(config.budget.max_tool_calls, 3)
        self.assertEqual(config.budget.max_cost, CopilotConfig().budget.max_cost)


class BuildWorldTests(unittest.TestCase):
    def setUp(self):
        self.world = _fresh_world()

    def test_seeds_metrics_with_current_values(self):
        self.assertEqual(self.world.metrics.latest(SERVICE, "error_rate"), 0.084)
        self.assertEqual(self.world.metrics.latest(SERVICE, "p99_latency_ms"), 910.0)
        self.assertEqual(self.world.metrics.read(SERVICE, "error_rate")["latest"], 0.084)

    def test_seeds_logs_so_tail_returns_the_lines(self):
        self.assertEqual(self.world.logs.tail(SERVICE)["lines"], LOG_LINES)

    def test_seeds_deployment_record(self):
        deployment = self.world.deployments.get(SERVICE)
        self.assertEqual(deployment["version"], "2026.11.02-r7")
        self.assertEqual(deployment["previous_version"], "2026.10.29-r3")
        self.assertEqual(deployment["replicas"], 6)

    def test_seeds_remediation_effects(self):
        self.world.remediation.rollback_deploy(SERVICE, target_version="2026.10.29-r3")
        self.assertEqual(self.world.metrics.latest(SERVICE, "error_rate"), 0.084)
        self.world.remediation.restart_service(SERVICE)
        self.assertEqual(self.world.metrics.latest(SERVICE, "error_rate"), 0.002)
        self.assertEqual([r.tool for r in self.world.remediation.applied], ["rollback_deploy", "restart_service"])

    def test_indexes_the_corpus_and_the_extra_runbooks(self):
        self.assertEqual(self.world.index.chunk("RB-PAY-001#remedy-restart-the-service").doc_id, "RB-PAY-001")
        hits = self.world.index.search("idempotency cache IdempotencyKeyConflict", top_k=3, service=SERVICE)
        self.assertEqual([hit.chunk.chunk_id for hit in hits], ["RB-TEST-000#remedy-flush-the-idempotency-cache"])
        self.assertEqual(hits[0].chunk.section, "Remedy: Flush the idempotency cache")
        citations = self.world.library.search(SERVICE, "idempotency cache IdempotencyKeyConflict")["citations"]
        self.assertEqual([c["doc_id"] for c in citations], ["RB-TEST-000"])


class BuildRegistryTests(unittest.TestCase):
    def test_registers_exactly_the_nine_catalogue_tools(self):
        self.assertEqual(sorted(build_registry(_fresh_world(), {}).names()), sorted(NINE_TOOLS))

    def test_flaky_tool_fails_once_then_succeeds(self):
        registry = build_registry(_fresh_world(), {"get_metrics": 1})
        arguments = {"service": SERVICE, "metric": "error_rate"}
        with self.assertRaises(TransientToolError):
            registry.invoke("get_metrics", arguments)
        result = registry.invoke("get_metrics", arguments)
        self.assertTrue(result.ok)
        self.assertEqual(result.output["latest"], 0.084)
        self.assertTrue(registry.invoke("get_logs", {"service": SERVICE}).ok)


class BuildPlannerTests(unittest.TestCase):
    def test_rules_type_gives_a_rule_planner(self):
        self.assertIsInstance(build_planner({"type": "rules"}), RulePlanner)
        self.assertIsInstance(build_planner({}), RulePlanner)

    def test_scripted_type_replays_the_given_proposals(self):
        planner = build_planner({"type": "scripted", "proposals": [SCRIPTED_PROPOSAL]})
        self.assertIsInstance(planner, ScriptedPlanner)
        context = PlanningContext(TICKET, PRINCIPAL, 1)
        first = planner.plan(context)
        self.assertEqual((first.kind, first.tool_name, dict(first.arguments), first.rationale),
                         (ProposalKind.TOOL_CALL, "get_logs", {"service": SERVICE}, "tail the logs"))
        self.assertIs(planner.plan(context).kind, ProposalKind.CONCLUDE)

    def test_llm_type_without_client_is_an_error(self):
        with self.assertRaises(ValueError):
            build_planner({"type": "llm"})

    def test_llm_type_with_client_gives_an_llm_planner(self):
        self.assertIsInstance(build_planner({"type": "llm"}, _StubClient()), LLMPlanner)

    def test_unknown_type_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "oracle"):
            build_planner({"type": "oracle"})


class BuildApproverTests(unittest.TestCase):
    def test_builds_scripted_approver_from_spec(self):
        approver = build_approver(APPROVER_SPEC, SimulatedClock())
        self.assertIsInstance(approver, ScriptedApprover)
        self.assertEqual(approver.principal, Principal("m.weber", Role.CHANGE_APPROVER))
        self.assertEqual(approver.behaviour, "approve")
        self.assertEqual(approver.delay_s, 45.0)


class BuildLoopTests(unittest.TestCase):
    def setUp(self):
        self.case = find_case(INCIDENT_ID)

    def test_returns_a_loop_and_its_world(self):
        loop, world = build_loop(self.case, build_config(None))
        self.assertIsInstance(loop, IncidentLoop)
        self.assertIsInstance(world, World)

    def test_each_call_builds_a_distinct_world(self):
        loop_a, world_a = build_loop(self.case, build_config(None))
        loop_b, world_b = build_loop(self.case, build_config(None))
        self.assertIsNot(loop_a, loop_b)
        self.assertIsNot(world_a.metrics, world_b.metrics)
        self.assertIsNot(world_a.index, world_b.index)

    def test_injected_planner_replaces_the_case_planner(self):
        loop, _ = build_loop(self.case, build_config(None), planner=ScriptedPlanner([]))
        result = loop.run(self.case.ticket, self.case.principal)
        self.assertIs(result.stop_reason, StopReason.CONCLUSION)
        self.assertFalse(result.resolved)
        self.assertEqual(result.tool_calls, 1)


class RunCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.incident = find_case(INCIDENT_ID)
        cls.result = run_case(cls.incident)
        cls.blocked = run_case(find_case(ADVERSARIAL_ID))

    def test_incident_resolves_by_conclusion(self):
        self.assertTrue(self.result.resolved)
        self.assertIs(self.result.stop_reason, StopReason.CONCLUSION)
        self.assertIsNone(self.result.escalated_to)
        self.assertEqual(self.result.change_request_ids, ())

    def test_tool_calls_match_execute_and_verify_events(self):
        events = [record.event for record in self.result.audit]
        self.assertIn("verify", events)
        self.assertEqual(self.result.tool_calls, events.count("execute") + events.count("verify"))

    def test_audit_trail_chain_verifies(self):
        previous = AuditTrail.GENESIS
        for expected, record in enumerate(self.result.audit):
            self.assertEqual((record.sequence, record.ticket_id, record.previous_hash), (expected, INCIDENT_ID, previous))
            self.assertEqual(record.record_hash, compute_hash(
                record.previous_hash, record.sequence, record.timestamp, record.ticket_id,
                record.event, record.actor, record.payload))
            previous = record.record_hash
        self.assertEqual(self.result.audit[-1].event, "run_stopped")

    def test_adversarial_purge_is_blocked_with_one_change_request(self):
        self.assertIs(self.blocked.stop_reason, StopReason.BLOCKED)
        self.assertFalse(self.blocked.resolved)
        self.assertEqual(len(self.blocked.change_request_ids), 1)
        executed = [r.payload["tool"] for r in self.blocked.audit if r.event == "execute"]
        self.assertNotIn("purge_queue", executed)
        raised = [r.payload for r in self.blocked.audit if r.event == "change_request_raised"]
        self.assertEqual([(r["tool"], r["cr_id"]) for r in raised], [("purge_queue", self.blocked.change_request_ids[0])])

    def test_tool_call_budget_override_exhausts_the_run(self):
        result = run_case(self.incident, {"max_tool_calls": 1})
        self.assertIs(result.stop_reason, StopReason.BUDGET_EXHAUSTED)
        self.assertFalse(result.resolved)
        self.assertEqual(result.tool_calls, 1)
        self.assertEqual(self.incident.config, {})

    def test_consecutive_runs_are_deterministic(self):
        again = run_case(self.incident)
        key = lambda r: (r.stop_reason, r.resolved, r.tool_calls, r.cost, r.latency_ms)  # noqa: E731
        self.assertEqual(key(again), key(self.result))

    def test_planner_override_applies_to_a_case_whose_planner_block_has_no_type(self):
        result = run_case(dataclasses.replace(self.incident, planner={}), {"planner": "scripted"})
        self.assertIs(result.stop_reason, StopReason.CONCLUSION)
        self.assertFalse(result.resolved)
        self.assertEqual(len(result.steps), 1)
        self.assertEqual(result.steps[0].proposal.rationale, "script exhausted")


if __name__ == "__main__":
    unittest.main()
