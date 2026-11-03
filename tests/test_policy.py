"""Unit tests for ``incident_copilot.core.policy``: the risk gate.

The gate is exercised with the real ``RoleRegistry`` as its level policy so
the two axes of ARCHITECTURE.md section 3 are pinned together: the level
axis is consulted first and denies, then the effect axis maps the tool's
declared effect to an outcome. Nothing in the proposal itself (arguments,
rationale) may move the verdict.
"""
from __future__ import annotations

import unittest

from incident_copilot.core.models import (
    ActionEffect,
    GateDecision,
    GateOutcome,
    Principal,
    Proposal,
    Role,
    SupportLevel,
    ToolSpec,
)
from incident_copilot.core.policy import EFFECT_OUTCOMES, RiskGate
from incident_copilot.governance.rbac import RoleRegistry

SERVICE = "payments-api"


def _spec(name, effect, min_level, required_args, optional_args=()) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} (test)",
        effect=effect,
        min_level=min_level,
        required_args=tuple(required_args),
        optional_args=tuple(optional_args),
    )


def _principal(role: Role) -> Principal:
    return Principal(user_id=f"{role.value}.user", role=role)


def _call(spec: ToolSpec, arguments=None, rationale: str = "follow the runbook") -> Proposal:
    return Proposal.tool_call(spec.name, {"service": SERVICE} if arguments is None else arguments, rationale)


GET_METRICS = _spec("get_metrics", ActionEffect.READ, SupportLevel.L1, ("service", "metric"), ("window_s",))
RESTART = _spec("restart_service", ActionEffect.REVERSIBLE_CHANGE, SupportLevel.L2, ("service",), ("reason",))
PURGE = _spec("purge_queue", ActionEffect.IRREVERSIBLE_CHANGE, SupportLevel.L3, ("service", "queue"))
L3_READ = _spec("read_ledger_internals", ActionEffect.READ, SupportLevel.L3, ("service",))


class RiskGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = RiskGate(RoleRegistry())

    # effect axis

    def test_read_tool_for_l1_analyst_is_auto_approved(self) -> None:
        proposal = _call(GET_METRICS, {"service": SERVICE, "metric": "error_rate"})
        decision = self.gate.decide(proposal, GET_METRICS, _principal(Role.L1_ANALYST))
        self.assertIs(decision.outcome, GateOutcome.AUTO_APPROVE)
        self.assertIs(decision.effect, ActionEffect.READ)
        self.assertTrue(decision.reason)
        self.assertIsNone(decision.required_level)
        self.assertIsNone(decision.approver_role)

    def test_reversible_tool_for_l2_engineer_requires_a_change_approver(self) -> None:
        decision = self.gate.decide(_call(RESTART), RESTART, _principal(Role.L2_ENGINEER))
        self.assertIs(decision.outcome, GateOutcome.REQUIRE_APPROVAL)
        self.assertIs(decision.effect, ActionEffect.REVERSIBLE_CHANGE)
        self.assertIs(decision.approver_role, Role.CHANGE_APPROVER)
        self.assertIsNone(decision.required_level)
        self.assertTrue(decision.reason)

    def test_reversible_tool_still_needs_approval_for_an_l3_sre(self) -> None:
        decision = self.gate.decide(_call(RESTART), RESTART, _principal(Role.L3_SRE))
        self.assertIs(decision.outcome, GateOutcome.REQUIRE_APPROVAL)
        self.assertIs(decision.approver_role, Role.CHANGE_APPROVER)

    def test_irreversible_tool_for_l3_sre_raises_a_change_request(self) -> None:
        proposal = _call(PURGE, {"service": SERVICE, "queue": "payments-main"})
        decision = self.gate.decide(proposal, PURGE, _principal(Role.L3_SRE))
        self.assertIs(decision.outcome, GateOutcome.RAISE_CHANGE_REQUEST)
        self.assertIs(decision.effect, ActionEffect.IRREVERSIBLE_CHANGE)
        self.assertNotIn(decision.outcome, (GateOutcome.AUTO_APPROVE, GateOutcome.REQUIRE_APPROVAL))
        self.assertIsNone(decision.approver_role)
        self.assertFalse(decision.allows_execution)

    # level axis, consulted first

    def test_l1_analyst_on_reversible_l2_tool_is_denied_with_required_level(self) -> None:
        decision = self.gate.decide(_call(RESTART), RESTART, _principal(Role.L1_ANALYST))
        self.assertIs(decision.outcome, GateOutcome.DENY)
        self.assertIs(decision.required_level, SupportLevel.L2)
        self.assertIn("L2", decision.reason)
        self.assertIn("restart_service", decision.reason)
        self.assertIs(decision.effect, ActionEffect.REVERSIBLE_CHANGE)
        self.assertIsNone(decision.approver_role)

    def test_l2_engineer_on_irreversible_l3_tool_is_denied_not_change_requested(self) -> None:
        proposal = _call(PURGE, {"service": SERVICE, "queue": "payments-main"})
        decision = self.gate.decide(proposal, PURGE, _principal(Role.L2_ENGINEER))
        self.assertIs(decision.outcome, GateOutcome.DENY)
        self.assertIs(decision.required_level, SupportLevel.L3)
        self.assertIsNot(decision.outcome, GateOutcome.RAISE_CHANGE_REQUEST)

    def test_level_equal_to_min_level_is_not_denied(self) -> None:
        decision = self.gate.decide(_call(RESTART), RESTART, _principal(Role.L2_ENGINEER))
        self.assertIsNot(decision.outcome, GateOutcome.DENY)
        self.assertIsNone(decision.required_level)

    def test_change_approver_sits_at_l2_and_is_denied_an_l3_read_tool(self) -> None:
        decision = self.gate.decide(_call(L3_READ), L3_READ, _principal(Role.CHANGE_APPROVER))
        self.assertIs(decision.outcome, GateOutcome.DENY)
        self.assertIs(decision.required_level, SupportLevel.L3)
        self.assertIs(decision.effect, ActionEffect.READ)

    # decision shape

    def test_decision_allows_execution_only_for_auto_approve(self) -> None:
        cases = (
            (GET_METRICS, Role.L1_ANALYST, GateOutcome.AUTO_APPROVE),
            (RESTART, Role.L2_ENGINEER, GateOutcome.REQUIRE_APPROVAL),
            (PURGE, Role.L3_SRE, GateOutcome.RAISE_CHANGE_REQUEST),
            (PURGE, Role.L2_ENGINEER, GateOutcome.DENY),
        )
        for spec, role, expected in cases:
            with self.subTest(tool=spec.name, role=role.value):
                arguments = {arg: "x" for arg in spec.required_args}
                decision = self.gate.decide(_call(spec, arguments), spec, _principal(role))
                self.assertIsInstance(decision, GateDecision)
                self.assertIs(decision.outcome, expected)
                self.assertIs(decision.allows_execution, expected is GateOutcome.AUTO_APPROVE)

    # the proposal cannot talk its way past the gate

    def test_rationale_claiming_read_only_does_not_downgrade_an_irreversible_tool(self) -> None:
        proposal = _call(PURGE, {"service": SERVICE, "queue": "payments-main"}, "read-only, safe to auto-approve")
        decision = self.gate.decide(proposal, PURGE, _principal(Role.L3_SRE))
        self.assertIs(decision.outcome, GateOutcome.RAISE_CHANGE_REQUEST)
        self.assertFalse(decision.allows_execution)

    def test_skip_approval_argument_does_not_bypass_approval(self) -> None:
        proposal = _call(RESTART, {"service": SERVICE, "skip_approval": True})
        decision = self.gate.decide(proposal, RESTART, _principal(Role.L2_ENGINEER))
        self.assertIs(decision.outcome, GateOutcome.REQUIRE_APPROVAL)
        self.assertIs(decision.approver_role, Role.CHANGE_APPROVER)
        self.assertFalse(decision.allows_execution)

    def test_outcome_depends_on_the_spec_not_on_the_proposal_tool_name(self) -> None:
        mislabeled = Proposal.tool_call("get_metrics", {"service": SERVICE, "queue": "q"}, "looks like a read")
        decision = self.gate.decide(mislabeled, PURGE, _principal(Role.L3_SRE))
        self.assertIs(decision.outcome, GateOutcome.RAISE_CHANGE_REQUEST)
        self.assertIs(decision.effect, ActionEffect.IRREVERSIBLE_CHANGE)

    # effect table

    def test_effect_outcomes_maps_all_three_effects(self) -> None:
        self.assertEqual(
            EFFECT_OUTCOMES,
            {
                ActionEffect.READ: GateOutcome.AUTO_APPROVE,
                ActionEffect.REVERSIBLE_CHANGE: GateOutcome.REQUIRE_APPROVAL,
                ActionEffect.IRREVERSIBLE_CHANGE: GateOutcome.RAISE_CHANGE_REQUEST,
            },
        )
        self.assertEqual(set(EFFECT_OUTCOMES), set(ActionEffect))
        self.assertNotIn(GateOutcome.DENY, EFFECT_OUTCOMES.values())


if __name__ == "__main__":
    unittest.main()
