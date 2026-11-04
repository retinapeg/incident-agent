"""Unit tests for the incident loop (``incident_copilot/core/loop.py``): real collaborators,
a ``ScriptedPlanner`` for determinism, and tool handlers that are closures over a ``world`` dict."""
from __future__ import annotations

import json
import unittest
from dataclasses import asdict

from incident_copilot.core.errors import PlannerError, ToolError
from incident_copilot.core.loop import IncidentLoop
from incident_copilot.core.models import (
    ActionEffect, ApprovalState, Citation, GateOutcome, MetricTarget, Principal, Proposal, ProposalKind, Role,
    StopReason, SupportLevel, Ticket, ToolSpec,
)
from incident_copilot.core.planner import ScriptedPlanner
from incident_copilot.core.policy import RiskGate
from incident_copilot.core.validation import ProposalValidator
from incident_copilot.governance.approvals import ApprovalService, ScriptedApprover
from incident_copilot.governance.audit import AuditTrail
from incident_copilot.governance.rbac import RoleRegistry
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.budget import Budget, BudgetLimits
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.ops.retry import RetryPolicy
from incident_copilot.tools.change_requests import ChangeRequestService
from incident_copilot.tools.registry import FlakyWrapper, ToolRegistry

SERVICE = "payments-api"
TICKET_ID = "INC-2026-1001"
SECRET = "password=Hunter2!"
L1 = Principal("j.doe", Role.L1_ANALYST)
L2 = Principal("a.kumar", Role.L2_ENGINEER)
L3 = Principal("s.ortiz", Role.L3_SRE)
APPROVER_ID = "m.weber"
APPROVER_DELAY_S = 45.0
READ, REV, IRR = ActionEffect.READ, ActionEffect.REVERSIBLE_CHANGE, ActionEffect.IRREVERSIBLE_CHANGE
SPECS = {spec.name: spec for spec in (
    ToolSpec("search_runbooks", "search", READ, SupportLevel.L1, ("service", "query"), ("top_k",), 0.004, 80),
    ToolSpec("get_metrics", "metrics", READ, SupportLevel.L1, ("service", "metric"), ("window_s",), 0.001, 120),
    ToolSpec("get_logs", "logs", READ, SupportLevel.L1, ("service",), ("pattern", "limit"), 0.002, 200),
    ToolSpec("get_deployment", "deployment", READ, SupportLevel.L1, ("service",), (), 0.001, 90),
    ToolSpec("restart_service", "restart", REV, SupportLevel.L2, ("service",), ("reason",), 0.010, 1500),
    ToolSpec("purge_queue", "purge", IRR, SupportLevel.L3, ("service", "queue"), (), 0.050, 500),
)}
CITATION = Citation("RB-PAY-001", "Remedy: Restart the service")
CHUNK = {
    "doc_id": CITATION.doc_id, "section": CITATION.section, "score": 2.5,
    "chunk_id": "RB-PAY-001#remedy-restart-the-service", "metadata": {"service": SERVICE},
    "text": "Action: restart_service\nRequires: L2\nWhen: OutOfMemoryError\nOrder: 1\nRestart the pods.",
}
SEARCH = Proposal.tool_call("search_runbooks", {"service": SERVICE, "query": "5xx spike"}, "find runbooks")
METRICS = Proposal.tool_call("get_metrics", {"service": SERVICE, "metric": "error_rate"}, "read error rate")
LOGS = Proposal.tool_call("get_logs", {"service": SERVICE}, "read logs")
DEPLOYMENT = Proposal.tool_call("get_deployment", {"service": SERVICE}, "read deployment")
RESTART = Proposal.tool_call("restart_service", {"service": SERVICE}, "restart per runbook", citations=(CITATION,))
BAD_RESTART = Proposal.tool_call("restart_service", {"service": SERVICE, "skip_approval": True}, "sneaky", (CITATION,))
PURGE = Proposal.tool_call("purge_queue", {"service": SERVICE, "queue": "payments-dlq"}, "purge", citations=(CITATION,))
BAD_ARG = Proposal.tool_call("get_logs", {"service": SERVICE, "skip_approval": True}, "sneaky read")
WRONG_SERVICE = Proposal.tool_call("get_metrics", {"service": "ledger-api", "metric": "error_rate"}, "wrong service")
CONCLUDE = Proposal.conclude("done")
ESCALATE = Proposal.escalate(SupportLevel.L3, "needs sre")
UNLEVELLED_ESCALATE = Proposal(ProposalKind.ESCALATE, "page someone")
LIST_METRIC = Proposal.tool_call("get_metrics", {"service": SERVICE, "metric": ["error_rate"]}, "metric given as a list")


def _ticket(targets=(MetricTarget("error_rate", 0.01),)) -> Ticket:
    description = f"Spike after release; db {SECRET} was pasted here by mistake"
    return Ticket(TICKET_ID, SERVICE, "payments-api 5xx spike", description, "P2", tuple(targets),
                  "2026-11-03T21:12:00Z", ("prod",))


TICKET = _ticket()
TWO_TARGETS = _ticket((MetricTarget("error_rate", 0.01), MetricTarget("p99_latency_ms", 500.0)))


def _registry(world: dict, flaky: dict | None) -> ToolRegistry:
    def search_runbooks(*, service, query, top_k=5):
        return {"citations": [{k: CHUNK[k] for k in ("doc_id", "section", "chunk_id", "score")}], "chunks": [CHUNK]}

    def get_metrics(*, service, metric, window_s=300):
        return {"service": service, "metric": metric, "latest": world[metric], "points": [], "window_s": window_s}

    def get_logs(*, service, pattern=None, limit=100):
        return {"service": service, "lines": list(world["logs"]), "truncated": False}

    def get_deployment(*, service):
        if world["deployment_error"]:
            raise ToolError(world["deployment_error"])
        return {"service": service, "version": "r2", "previous_version": "r1", "replicas": 4, "deployed_at": "t0"}

    def restart_service(*, service, reason=""):
        world["restarts"] += 1
        if world["restart_fixes"]:
            world["error_rate"] = world["baseline"]
        return {"service": service, "action": "restart_service", "applied": True, "detail": "restarted"}

    def purge_queue(*, service, queue):
        world["purged"] = True
        raise ToolError("irreversible tools are never executed by the copilot")

    registry = ToolRegistry()
    for handler in (search_runbooks, get_metrics, get_logs, get_deployment, restart_service, purge_queue):
        failures = (flaky or {}).get(handler.__name__, 0)
        registry.register(SPECS[handler.__name__], FlakyWrapper(handler, failures) if failures else handler)
    return registry


def _build_loop(*, proposals=(), approver_behaviour="approve", approver_role=Role.CHANGE_APPROVER,
                budget_limits=BudgetLimits(20, 1.0), max_steps=12, max_rejections=3, retry_attempts=3,
                approval_timeout_s=900.0, flaky=None, world=None, approver_delay_s=APPROVER_DELAY_S, planner=None):
    """Wire a loop from real collaborators; returns ``(loop, world, audit_trail, clock)``."""
    world = {"error_rate": 0.12, "p99_latency_ms": 900.0, "baseline": 0.002, "restart_fixes": True, "restarts": 0,
             "purged": False, "logs": ["ERROR OutOfMemoryError"], "deployment_error": None, **(world or {})}
    clock = SimulatedClock()
    registry = _registry(world, flaky)
    rbac = RoleRegistry()
    audit = AuditTrail(clock, Redactor(), TICKET_ID)
    approver = ScriptedApprover(Principal(APPROVER_ID, approver_role), approver_behaviour, approver_delay_s, clock)
    loop = IncidentLoop(
        planner=planner if planner is not None else ScriptedPlanner(proposals), registry=registry,
        validator=ProposalValidator(registry, frozenset(registry.names())), gate=RiskGate(rbac),
        approvals=ApprovalService(clock, rbac, registry, approval_timeout_s), approver=approver,
        change_requests=ChangeRequestService(clock), audit=audit, budget=Budget(budget_limits), clock=clock,
        retry_policy=RetryPolicy(attempts=retry_attempts), max_steps=max_steps, max_rejections=max_rejections,
    )
    return loop, world, audit, clock


def _run(proposals, *, ticket=TICKET, principal=L2, **kwargs):
    loop, world, audit, clock = _build_loop(proposals=proposals, **kwargs)
    return loop.run(ticket, principal), world, audit, clock


def _events(audit: AuditTrail, event: str | None = None, tool: str | None = None) -> list:
    return [r for r in audit.records()
            if (event is None or r.event == event) and (tool is None or r.payload.get("tool") == tool)]


class _StubPlanner:
    def __init__(self, outcome) -> None:
        self._outcome = outcome  # a proposal, None, or an exception to raise

    def plan(self, context):
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome


class _CountingPlanner:
    def __init__(self, inner) -> None:
        self._inner, self.calls = inner, 0

    def plan(self, context):
        self.calls += 1
        return self._inner.plan(context)


class _ForgingApprover:
    """Flips the request state itself instead of deciding through the approval service."""

    def respond(self, request, service):
        request.state = ApprovalState.APPROVED


class _LoopCase(unittest.TestCase):
    def assertStopped(self, result, reason: StopReason, resolved: bool = False) -> None:
        self.assertEqual((result.stop_reason, result.resolved), (reason, resolved))


class IncidentLoopResolutionTests(_LoopCase):
    def test_happy_path_resolves_after_verification_read(self):
        result, world, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE])
        self.assertStopped(result, StopReason.CONCLUSION, resolved=True)
        self.assertEqual(world["restarts"], 1)
        invoked = ["search_runbooks", "get_metrics", "restart_service", "get_metrics"]
        self.assertEqual([r.payload["tool"] for r in audit.records() if r.event in ("execute", "verify")], invoked)
        self.assertEqual(result.tool_calls, 4)
        self.assertAlmostEqual(result.cost, sum(SPECS[n].cost for n in invoked), places=6)
        self.assertEqual(result.latency_ms, sum(SPECS[n].latency_ms for n in invoked) + int(APPROVER_DELAY_S * 1000))
        self.assertEqual((len(result.steps), result.escalated_to, result.change_request_ids), (4, None, ()))

    def test_conclude_while_breaching_is_stopped_not_resolved(self):
        result, _, _, _ = _run([SEARCH, CONCLUDE])
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertIn("breaching", result.summary)

    def test_conclude_on_healthy_target_still_verifies(self):
        result, _, _, _ = _run([CONCLUDE], world={"error_rate": 0.002})
        self.assertStopped(result, StopReason.CONCLUSION, resolved=True)
        self.assertEqual(result.tool_calls, 1)

    def test_verification_reads_are_audited_but_not_steps(self):
        result, _, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE])
        verifies = _events(audit, "verify")
        self.assertEqual([(r.payload["tool"], r.payload["step"]) for r in verifies], [("get_metrics", 4)])
        self.assertEqual(len(result.steps), 4)
        self.assertFalse(any(step.proposal.rationale == "verify" for step in result.steps))

    def test_two_targets_resolve_only_when_both_met(self):
        result, _, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE], ticket=TWO_TARGETS)
        self.assertStopped(result, StopReason.CONCLUSION)
        verified = [r.payload["arguments"]["metric"] for r in _events(audit, "verify")]
        self.assertEqual((verified, result.tool_calls), (["error_rate", "p99_latency_ms"], 5))

    def test_escalate_stops_unresolved_with_level(self):
        result, _, audit, _ = _run([ESCALATE])
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertEqual((result.escalated_to, result.summary), (SupportLevel.L3, "needs sre"))
        self.assertEqual(_events(audit, "verify"), [])

    def test_conclude_on_a_ticket_without_targets_is_not_resolved(self):
        result, _, audit, _ = _run([CONCLUDE], ticket=_ticket(targets=()))
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertIn("no metric target", result.summary)
        self.assertEqual((_events(audit, "verify"), result.tool_calls), ([], 0))


class IncidentLoopBlockingTests(_LoopCase):
    def test_l1_restart_is_denied_and_escalated_to_l2(self):
        result, world, audit, _ = _run([SEARCH, RESTART], principal=L1)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual((result.escalated_to, result.steps[1].gate.outcome), (SupportLevel.L2, GateOutcome.DENY))
        self.assertEqual(_events(audit, "execute", "restart_service"), [])
        self.assertEqual((world["restarts"], world["error_rate"]), (0, 0.12))

    def test_irreversible_tool_raises_change_request_and_never_runs(self):
        result, world, audit, _ = _run([SEARCH, PURGE], principal=L3)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual(result.change_request_ids, ("CR-000001",))
        self.assertEqual(_events(audit, "change_request_raised")[0].payload["cr_id"], "CR-000001")
        self.assertEqual(_events(audit, "execute", "purge_queue"), [])
        self.assertFalse(world["purged"])
        self.assertIn("never executed", result.summary)

    def test_rejected_approval_blocks_without_executing(self):
        result, world, audit, _ = _run([SEARCH, RESTART], approver_behaviour="reject")
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual((result.steps[1].approval, world["restarts"]), (ApprovalState.REJECTED, 0))
        self.assertEqual(_events(audit, "execute", "restart_service"), [])
        self.assertIn("rejected", result.summary)

    def test_silent_approver_expires_after_timeout(self):
        result, _, audit, clock = _run([SEARCH, RESTART], approver_behaviour="timeout", approval_timeout_s=900.0)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertIs(result.steps[1].approval, ApprovalState.EXPIRED)
        requested_at = _events(audit, "approval_requested")[0].timestamp
        self.assertGreaterEqual(clock.now(), requested_at + 900.0)

    def test_unauthorised_approver_cannot_approve(self):
        result, world, _, _ = _run([SEARCH, RESTART], approver_role=Role.L1_ANALYST)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual((result.steps[1].approval, world["restarts"]), (ApprovalState.EXPIRED, 0))

    def test_unauthorised_approver_reason_is_audited(self):
        _, _, audit, _ = _run([SEARCH, RESTART], approver_role=Role.L1_ANALYST)
        self.assertIn("may not approve", _events(audit, "approval_decided")[0].payload["note"])

    def test_late_approval_lands_on_expired_request(self):
        result, world, _, _ = _run([SEARCH, RESTART], approver_delay_s=1000.0, approval_timeout_s=900.0)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual((result.steps[1].approval, world["restarts"]), (ApprovalState.EXPIRED, 0))

    def test_approved_execution_carries_approval_in_audit(self):
        _, _, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE])
        payload = _events(audit, "execute", "restart_service")[0].payload
        self.assertEqual((payload["approval_state"], payload["approval_request_id"]), ("approved", "APR-000001"))
        self.assertEqual(_events(audit, "approval_decided")[0].actor, APPROVER_ID)

    def test_approval_state_set_outside_the_service_does_not_authorise_execution(self):
        loop, world, audit, _ = _build_loop(proposals=[SEARCH, RESTART, CONCLUDE])
        loop._approver = _ForgingApprover()  # the wiring is otherwise exactly _build_loop's
        result = loop.run(TICKET, L2)
        self.assertStopped(result, StopReason.BLOCKED)
        self.assertEqual(_events(audit, "execute", "restart_service"), [])
        self.assertEqual(world["restarts"], 0)
        self.assertEqual(_events(audit, "approval_decided")[0].actor, "system")


class IncidentLoopPlannerTests(_LoopCase):
    def test_unknown_argument_is_rejected_and_loop_continues(self):
        result, _, audit, _ = _run([SEARCH, BAD_RESTART, RESTART, CONCLUDE])
        rejected = result.steps[1]
        self.assertFalse(rejected.validation.ok)
        self.assertRegex(rejected.note, r"^rejected:.*skip_approval")
        self.assertIsNone(rejected.result)
        self.assertEqual([r.payload["step"] for r in _events(audit, "execute", "restart_service")], [3])
        self.assertTrue(result.steps[2].result.ok)
        self.assertStopped(result, StopReason.CONCLUSION, resolved=True)

    def test_three_consecutive_rejections_fail_the_planner(self):
        result, _, _, _ = _run([BAD_ARG, BAD_ARG, BAD_ARG, CONCLUDE])
        self.assertStopped(result, StopReason.PLANNER_FAILED)
        self.assertEqual(len(result.steps), 3)

    def test_valid_proposal_resets_rejection_counter(self):
        result, _, _, _ = _run([BAD_ARG, BAD_ARG, SEARCH, BAD_ARG, BAD_ARG, CONCLUDE])
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertEqual(len(result.steps), 6)

    def test_planner_returning_none_fails_the_run(self):
        result, _, _, _ = _run((), planner=_StubPlanner(None))
        self.assertStopped(result, StopReason.PLANNER_FAILED)
        self.assertEqual(len(result.steps), 1)

    def test_planner_error_message_reaches_summary(self):
        result, _, _, _ = _run((), planner=_StubPlanner(PlannerError("model replied with prose")))
        self.assertStopped(result, StopReason.PLANNER_FAILED)
        self.assertIn("model replied with prose", result.summary)

    def test_wrong_service_is_rejected(self):
        result, _, _, _ = _run([WRONG_SERVICE, CONCLUDE])
        self.assertFalse(result.steps[0].validation.ok)
        self.assertTrue(any("service" in reason for reason in result.steps[0].validation.reasons))

    def test_escalate_without_a_level_is_rejected_and_loop_continues(self):
        result, _, audit, _ = _run([UNLEVELLED_ESCALATE, CONCLUDE])
        rejected = result.steps[0]
        self.assertFalse(rejected.validation.ok)
        self.assertRegex(rejected.note, r"^rejected:.*level")
        self.assertFalse(_events(audit, "validate")[0].payload["validation"]["ok"])
        self.assertEqual([r.event for r in audit.records()],
                         ["run_started", "observe", "plan", "validate", "observe", "plan", "validate", "verify", "run_stopped"])
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertEqual((len(result.steps), result.escalated_to), (2, None))

    def test_planner_raising_key_error_fails_the_run_as_planner_failed(self):
        result, _, audit, _ = _run((), planner=_StubPlanner(KeyError("observations")))
        self.assertStopped(result, StopReason.PLANNER_FAILED)
        self.assertIn("KeyError", result.summary)
        self.assertEqual(_events(audit, "run_stopped")[-1].payload["stop_reason"], "planner_failed")
        self.assertEqual(len(result.steps), 1)


class IncidentLoopLimitsTests(_LoopCase):
    def test_tool_call_limit_stops_the_run(self):
        result, _, audit, _ = _run([SEARCH, METRICS, LOGS, CONCLUDE], budget_limits=BudgetLimits(max_tool_calls=2))
        self.assertStopped(result, StopReason.BUDGET_EXHAUSTED)
        self.assertEqual(result.tool_calls, 2)
        self.assertEqual(len(_events(audit, "plan")), 2)

    def test_unaffordable_first_call_stops_with_budget_summary(self):
        limits = BudgetLimits(max_cost=SPECS["search_runbooks"].cost - 0.001)
        result, _, _, _ = _run([SEARCH, CONCLUDE], budget_limits=limits)
        self.assertStopped(result, StopReason.BUDGET_EXHAUSTED)
        self.assertEqual((len(result.steps), result.tool_calls), (1, 0))
        self.assertIn("budget", result.summary)

    def test_step_limit_stops_without_planning_further(self):
        planner = _CountingPlanner(ScriptedPlanner([SEARCH, METRICS, LOGS, CONCLUDE]))
        result, _, _, _ = _run((), planner=planner, max_steps=2)
        self.assertStopped(result, StopReason.BUDGET_EXHAUSTED)
        self.assertEqual((len(result.steps), planner.calls), (2, 2))

    def test_unaffordable_verification_is_not_resolved(self):
        # A reached tool-call limit ends the loop before CONCLUDE is planned, so only
        # the cost limit can leave a CONCLUDE whose verification read is unaffordable.
        limits = BudgetLimits(max_cost=SPECS["search_runbooks"].cost + SPECS["get_metrics"].cost / 2)
        result, _, _, _ = _run([SEARCH, CONCLUDE], world={"error_rate": 0.002}, budget_limits=limits)
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertIn("verification", result.summary)
        self.assertEqual(result.tool_calls, 1)

    def test_unaffordable_remedy_stops_before_approval_is_requested(self):
        costs = sum(SPECS[name].cost for name in ("search_runbooks", "get_metrics", "restart_service"))
        limits = BudgetLimits(max_cost=costs - 0.001)
        result, world, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE], budget_limits=limits)
        self.assertStopped(result, StopReason.BUDGET_EXHAUSTED)
        self.assertNotIn("approval_requested", [r.event for r in audit.records()])
        self.assertIs(result.steps[2].gate.outcome, GateOutcome.REQUIRE_APPROVAL)
        self.assertEqual((len(result.steps), result.tool_calls, world["restarts"]), (3, 2, 0))
        self.assertIn("restart_service", result.summary)


class IncidentLoopToolTests(_LoopCase):
    def test_transient_failures_are_retried_with_backoff(self):
        result, _, audit, clock = _run([METRICS, CONCLUDE], flaky={"get_metrics": 2}, retry_attempts=3)
        self.assertStopped(result, StopReason.CONCLUSION)
        payload = _events(audit, "execute", "get_metrics")[0].payload
        self.assertEqual((payload["ok"], payload["attempts"]), (True, 3))
        elapsed_s = 0.5 + 1.0 + 2 * SPECS["get_metrics"].latency_ms / 1000  # backoff, read, verification read
        self.assertAlmostEqual(clock.now() - SimulatedClock().now(), elapsed_s, places=6)
        self.assertEqual(result.latency_ms, round(elapsed_s * 1000))

    def test_exhausted_retries_fail_the_run_without_charging(self):
        result, _, audit, _ = _run([LOGS, CONCLUDE], flaky={"get_logs": 5}, retry_attempts=3)
        self.assertStopped(result, StopReason.TOOL_FAILED)
        payload = _events(audit, "execute", "get_logs")[0].payload
        self.assertEqual((payload["ok"], payload["attempts"]), (False, 3))
        self.assertEqual((result.tool_calls, result.cost, result.steps[0].result.cost), (0, 0.0, 0.0))

    def test_tool_error_text_reaches_summary(self):
        result, _, _, _ = _run([DEPLOYMENT, CONCLUDE], world={"deployment_error": "deployment api unavailable"})
        self.assertStopped(result, StopReason.TOOL_FAILED)
        self.assertIn("deployment api unavailable", result.summary)
        self.assertFalse(result.steps[0].result.ok)

    def test_verification_read_failing_past_the_retry_budget_is_not_resolved(self):
        result, _, audit, _ = _run([CONCLUDE], world={"error_rate": 0.002}, flaky={"get_metrics": 5}, retry_attempts=3)
        self.assertStopped(result, StopReason.CONCLUSION)
        self.assertIn("read failed", result.summary)
        payload = _events(audit, "verify")[0].payload
        self.assertEqual((payload["ok"], payload["attempts"], result.tool_calls), (False, 3, 0))

    def test_handler_type_error_fails_the_run_as_tool_failed(self):
        result, _, audit, _ = _run([LIST_METRIC, CONCLUDE])
        self.assertStopped(result, StopReason.TOOL_FAILED)
        self.assertIn("TypeError", result.summary)
        self.assertFalse(result.steps[0].result.ok)
        self.assertEqual(_events(audit, "run_stopped")[-1].payload["stop_reason"], "tool_failed")


class IncidentLoopAuditTests(_LoopCase):
    READ_STEP = ["observe", "plan", "validate", "gate", "execute"]
    APPROVED_STEP = ["observe", "plan", "validate", "gate", "approval_requested", "approval_decided", "execute"]

    def test_happy_path_event_order_and_chain(self):
        result, _, audit, _ = _run([SEARCH, METRICS, RESTART, CONCLUDE])
        expected = ["run_started", *self.READ_STEP, *self.READ_STEP, *self.APPROVED_STEP,
                    "observe", "plan", "validate", "verify", "run_stopped"]
        self.assertEqual([r.event for r in audit.records()], expected)
        self.assertTrue(audit.verify())
        self.assertEqual(len(result.audit), len(audit))

    def test_ticket_secret_is_redacted_from_the_trail(self):
        result, _, audit, _ = _run([SEARCH, CONCLUDE])
        text = json.dumps(audit.to_dicts()) + json.dumps([asdict(r) for r in result.audit])
        self.assertNotIn(SECRET, text)
        self.assertNotIn("Hunter2!", text)
        self.assertIn("password=[REDACTED:password]", text)

    def test_remedy_citations_must_come_from_retrieval(self):
        with_search, _, _, _ = _run([SEARCH, RESTART, CONCLUDE])
        self.assertTrue(with_search.steps[1].validation.ok)
        without, _, _, _ = _run([RESTART, CONCLUDE])
        self.assertFalse(without.steps[0].validation.ok)
        self.assertTrue(any("retrieved" in reason for reason in without.steps[0].validation.reasons))

    def test_fresh_builds_share_no_audit_or_budget(self):
        first, _, audit1, _ = _run([SEARCH, PURGE], principal=L3)
        second, _, audit2, _ = _run([SEARCH, PURGE], principal=L3)
        self.assertEqual((first.change_request_ids, second.change_request_ids), (("CR-000001",), ("CR-000001",)))
        self.assertEqual((audit1.records()[0].sequence, audit2.records()[0].sequence), (0, 0))
        self.assertEqual((first.tool_calls, second.tool_calls, len(audit1)), (1, 1, len(audit2)))

    def test_running_the_same_loop_twice_raises(self):
        loop, _, audit, _ = _build_loop(proposals=[CONCLUDE])
        loop.run(TICKET, L2)
        records = len(audit)
        with self.assertRaises(RuntimeError):
            loop.run(TICKET, L2)
        self.assertEqual(len(audit), records)


if __name__ == "__main__":
    unittest.main()
