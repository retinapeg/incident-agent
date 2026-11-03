"""Tests for the shared data model and exception hierarchy."""
from __future__ import annotations

import dataclasses
import json
import unittest

from incident_copilot.core import errors
from incident_copilot.core.models import (
    ActionEffect,
    ApprovalRequest,
    ApprovalState,
    Citation,
    GateDecision,
    GateOutcome,
    MetricTarget,
    Principal,
    Proposal,
    ProposalKind,
    Role,
    RunResult,
    StopReason,
    SupportLevel,
    Ticket,
    ToolSpec,
)


def _spec(effect: ActionEffect = ActionEffect.READ) -> ToolSpec:
    return ToolSpec(
        name="get_metrics",
        description="read a metric",
        effect=effect,
        min_level=SupportLevel.L1,
        required_args=("service", "metric"),
        optional_args=("window_s",),
        cost=0.001,
        latency_ms=120,
    )


class EnumTests(unittest.TestCase):
    def test_support_levels_are_ordered(self) -> None:
        self.assertLess(SupportLevel.L1, SupportLevel.L2)
        self.assertLess(SupportLevel.L2, SupportLevel.L3)
        self.assertEqual(max(SupportLevel), SupportLevel.L3)

    def test_string_enums_serialise_as_their_values(self) -> None:
        payload = {"stop": StopReason.BLOCKED, "role": Role.L3_SRE, "effect": ActionEffect.READ}
        self.assertEqual(
            json.loads(json.dumps(payload)),
            {"stop": "blocked", "role": "l3_sre", "effect": "read"},
        )

    def test_stop_reasons_cover_every_documented_outcome(self) -> None:
        self.assertEqual(
            {reason.value for reason in StopReason},
            {"conclusion", "blocked", "budget_exhausted", "planner_failed", "tool_failed"},
        )

    def test_gate_outcomes_and_approval_states(self) -> None:
        self.assertEqual(len(GateOutcome), 4)
        self.assertEqual(
            [state.value for state in ApprovalState],
            ["requested", "approved", "rejected", "expired"],
        )


class MetricTargetTests(unittest.TestCase):
    def test_target_is_met_at_the_threshold(self) -> None:
        self.assertTrue(MetricTarget("error_rate", 0.01).is_met(0.01))

    def test_target_is_not_met_just_above_the_threshold(self) -> None:
        self.assertFalse(MetricTarget("error_rate", 0.01).is_met(0.0100001))

    def test_target_is_met_below_the_threshold(self) -> None:
        self.assertTrue(MetricTarget("p99_latency_ms", 400).is_met(120.5))


class ToolSpecTests(unittest.TestCase):
    def test_read_tools_are_not_remedies(self) -> None:
        self.assertFalse(_spec(ActionEffect.READ).is_remedy)

    def test_changes_are_remedies(self) -> None:
        self.assertTrue(_spec(ActionEffect.REVERSIBLE_CHANGE).is_remedy)
        self.assertTrue(_spec(ActionEffect.IRREVERSIBLE_CHANGE).is_remedy)

    def test_all_args_joins_required_and_optional(self) -> None:
        self.assertEqual(_spec().all_args, frozenset({"service", "metric", "window_s"}))

    def test_spec_is_frozen(self) -> None:
        with self.assertRaises(dataclasses.FrozenInstanceError):
            _spec().cost = 1.0  # type: ignore[misc]


class ProposalTests(unittest.TestCase):
    def test_tool_call_factory_copies_arguments(self) -> None:
        arguments = {"service": "payments-api", "metric": "error_rate"}
        proposal = Proposal.tool_call("get_metrics", arguments, "read the metric")
        arguments["metric"] = "cpu_utilisation"
        self.assertEqual(proposal.arguments["metric"], "error_rate")
        self.assertIs(proposal.kind, ProposalKind.TOOL_CALL)
        self.assertEqual(proposal.citations, ())

    def test_conclude_factory_has_no_tool(self) -> None:
        proposal = Proposal.conclude("targets met")
        self.assertIs(proposal.kind, ProposalKind.CONCLUDE)
        self.assertIsNone(proposal.tool_name)
        self.assertIsNone(proposal.escalate_to)

    def test_escalate_factory_records_the_level(self) -> None:
        proposal = Proposal.escalate(SupportLevel.L3, "needs an SRE")
        self.assertIs(proposal.kind, ProposalKind.ESCALATE)
        self.assertIs(proposal.escalate_to, SupportLevel.L3)

    def test_citation_key_ignores_chunk_and_score(self) -> None:
        first = Citation("RB-PAY-001", "Remedy: Restart the service", "a", 1.0)
        second = Citation("RB-PAY-001", "Remedy: Restart the service", "b", 2.0)
        self.assertEqual(first.key, second.key)
        self.assertNotEqual(first, second)


class GateDecisionTests(unittest.TestCase):
    def test_only_auto_approve_allows_execution(self) -> None:
        for outcome in GateOutcome:
            decision = GateDecision(outcome, ActionEffect.READ, "reason")
            self.assertEqual(decision.allows_execution, outcome is GateOutcome.AUTO_APPROVE)


class ApprovalRequestTests(unittest.TestCase):
    def test_new_request_is_open(self) -> None:
        request = ApprovalRequest(
            request_id="APR-000001",
            ticket_id="INC-1",
            proposal=Proposal.conclude("x"),
            requested_by=Principal("a.kumar", Role.L2_ENGINEER),
            requested_at=0.0,
            expires_at=900.0,
        )
        self.assertTrue(request.is_open)
        request.state = ApprovalState.EXPIRED
        self.assertFalse(request.is_open)


class RunResultTests(unittest.TestCase):
    def _result(self, **overrides: object) -> RunResult:
        fields = dict(
            ticket_id="INC-1",
            stop_reason=StopReason.CONCLUSION,
            resolved=False,
            summary="",
            steps=(),
            audit=(),
        )
        fields.update(overrides)
        return RunResult(**fields)  # type: ignore[arg-type]

    def test_escalated_follows_escalated_to(self) -> None:
        self.assertFalse(self._result().escalated)
        self.assertTrue(self._result(escalated_to=SupportLevel.L2).escalated)

    def test_result_serialises_to_json(self) -> None:
        ticket = Ticket(
            ticket_id="INC-1",
            service="payments-api",
            title="t",
            description="d",
            severity="P2",
            targets=(MetricTarget("error_rate", 0.01),),
            opened_at="2026-11-03T21:12:00Z",
        )
        data = dataclasses.asdict(self._result(summary=ticket.title))
        self.assertEqual(json.loads(json.dumps(data))["stop_reason"], "conclusion")


class ErrorHierarchyTests(unittest.TestCase):
    def test_every_error_is_a_copilot_error(self) -> None:
        for name in ("ToolError", "PermissionDenied", "InvalidTransition", "BudgetExceeded", "PlannerError"):
            self.assertTrue(issubclass(getattr(errors, name), errors.CopilotError), name)

    def test_transient_and_unknown_tool_errors_are_tool_errors(self) -> None:
        self.assertTrue(issubclass(errors.TransientToolError, errors.ToolError))
        self.assertTrue(issubclass(errors.UnknownToolError, errors.ToolError))

    def test_retry_exhausted_keeps_attempts_and_cause(self) -> None:
        cause = errors.TransientToolError("outage")
        exc = errors.RetryExhausted(3, cause)
        self.assertEqual(exc.attempts, 3)
        self.assertIs(exc.last_error, cause)
        self.assertIn("3 attempt", str(exc))


if __name__ == "__main__":
    unittest.main()
