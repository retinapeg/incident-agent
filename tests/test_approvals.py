"""Unit tests for ``incident_copilot.governance.approvals``: the request lifecycle and the scripted approver."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import InvalidTransition, PermissionDenied
from incident_copilot.core.models import (
    ActionEffect, ApprovalRequest, ApprovalState, Principal, Proposal, Role, SupportLevel, ToolSpec,
)
from incident_copilot.governance.approvals import ApprovalService, ScriptedApprover
from incident_copilot.governance.rbac import RoleRegistry
from incident_copilot.ops.clock import SimulatedClock

START = 1_000_000.0
TIMEOUT_S = 900.0


def _spec(name: str = "restart_service", min_level: SupportLevel = SupportLevel.L2) -> ToolSpec:
    return ToolSpec(name, "test tool", ActionEffect.REVERSIBLE_CHANGE, min_level, ("service",))


def _principal(role: Role, user_id: str) -> Principal:
    return Principal(user_id=user_id, role=role)


def _proposal(tool_name: str = "restart_service") -> Proposal:
    return Proposal.tool_call(tool_name, {"service": "payments-api"}, "restart to clear OOM")


class _Registry:
    """The slice of ToolRegistry the service needs: ``get(name) -> ToolSpec``."""

    def __init__(self, *specs: ToolSpec) -> None:
        self._specs = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec:
        return self._specs[name]


def _service(clock: SimulatedClock, timeout_s: float = TIMEOUT_S) -> ApprovalService:
    return ApprovalService(clock, RoleRegistry(), _Registry(_spec()), timeout_s)


REQUESTER = _principal(Role.L2_ENGINEER, "a.kumar")
APPROVER = _principal(Role.CHANGE_APPROVER, "m.weber")
ANALYST = _principal(Role.L1_ANALYST, "j.doe")
SELF_APPROVER = _principal(Role.CHANGE_APPROVER, REQUESTER.user_id)


class ApprovalServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = SimulatedClock(START)
        self.service = _service(self.clock)

    def _open(self) -> ApprovalRequest:
        return self.service.request("INC-1", _proposal(), REQUESTER)

    def test_request_ids_are_sequential_within_an_instance(self) -> None:
        ids = (self._open().request_id, self._open().request_id)
        self.assertEqual(("APR-000001", "APR-000002"), ids)

    def test_request_ids_are_independent_across_instances(self) -> None:
        self._open()
        other = _service(self.clock)
        self.assertEqual("APR-000001", other.request("INC-2", _proposal(), REQUESTER).request_id)

    def test_request_expires_timeout_after_requested_at(self) -> None:
        self.clock.advance(30)
        request = self._open()
        self.assertEqual(START + 30, request.requested_at)
        self.assertEqual(request.requested_at + TIMEOUT_S, request.expires_at)

    def test_request_for_conclude_proposal_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.service.request("INC-1", Proposal.conclude("targets within SLO"), REQUESTER)

    def test_new_request_is_open_and_undecided(self) -> None:
        request = self._open()
        self.assertIs(ApprovalState.REQUESTED, request.state)
        self.assertEqual((None, None, ""), (request.decided_by, request.decided_at, request.note))

    def test_approve_by_change_approver_moves_to_approved(self) -> None:
        request = self._open()
        decided = self.service.approve(request.request_id, APPROVER)
        self.assertIs(request, decided)
        self.assertIs(ApprovalState.APPROVED, request.state)

    def test_approve_stamps_decided_by_decided_at_and_note(self) -> None:
        request = self._open()
        self.clock.advance(45)
        self.service.approve(request.request_id, APPROVER, note="looks good")
        self.assertEqual(APPROVER, request.decided_by)
        self.assertEqual(self.clock.now(), request.decided_at)
        self.assertEqual("looks good", request.note)

    def test_reject_moves_to_rejected(self) -> None:
        request = self._open()
        self.service.reject(request.request_id, APPROVER, note="not during peak")
        self.assertIs(ApprovalState.REJECTED, request.state)
        self.assertEqual("not during peak", request.note)

    def test_approve_twice_raises_invalid_transition(self) -> None:
        request = self._open()
        self.service.approve(request.request_id, APPROVER)
        with self.assertRaises(InvalidTransition):
            self.service.approve(request.request_id, APPROVER)

    def test_reject_after_approve_raises_invalid_transition(self) -> None:
        request = self._open()
        self.service.approve(request.request_id, APPROVER)
        with self.assertRaises(InvalidTransition):
            self.service.reject(request.request_id, APPROVER)
        self.assertIs(ApprovalState.APPROVED, request.state)

    def test_check_at_exactly_expires_at_marks_request_expired(self) -> None:
        request = self._open()
        self.clock.advance(TIMEOUT_S)
        self.assertIs(ApprovalState.EXPIRED, self.service.check(request.request_id).state)

    def test_check_one_second_before_expiry_stays_requested(self) -> None:
        request = self._open()
        self.clock.advance(TIMEOUT_S - 1)
        self.assertIs(ApprovalState.REQUESTED, self.service.check(request.request_id).state)

    def test_approve_after_expiry_raises_and_leaves_request_expired(self) -> None:
        request = self._open()
        self.clock.advance(TIMEOUT_S)
        with self.assertRaises(InvalidTransition):
            self.service.approve(request.request_id, APPROVER)
        self.assertIs(ApprovalState.EXPIRED, request.state)
        self.assertIsNone(request.decided_by)

    def test_l1_analyst_approver_is_denied_and_request_stays_open(self) -> None:
        request = self._open()
        with self.assertRaises(PermissionDenied):
            self.service.approve(request.request_id, ANALYST)
        self.assertIs(ApprovalState.REQUESTED, request.state)

    def test_self_approval_is_denied_and_request_stays_open(self) -> None:
        request = self._open()
        with self.assertRaises(PermissionDenied):
            self.service.approve(request.request_id, SELF_APPROVER)
        self.assertIs(ApprovalState.REQUESTED, request.state)

    def test_pending_lists_open_requests_sorted_by_id(self) -> None:
        ids = [self._open().request_id for _ in range(3)]
        self.assertEqual(ids, [request.request_id for request in self.service.pending()])

    def test_pending_excludes_decided_and_expired_requests(self) -> None:
        approved, rejected, stale = self._open(), self._open(), self._open()
        self.service.approve(approved.request_id, APPROVER)
        self.service.reject(rejected.request_id, APPROVER)
        self.clock.advance(TIMEOUT_S - 1)
        fresh = self._open()
        self.clock.advance(1)
        self.assertEqual([fresh], self.service.pending())
        self.assertIs(ApprovalState.EXPIRED, stale.state)

    def test_get_unknown_request_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            self.service.get("APR-999999")


class ScriptedApproverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = SimulatedClock(START)
        self.service = _service(self.clock)
        self.request = self.service.request("INC-1", _proposal(), REQUESTER)

    def _approver(
        self, behaviour: str, principal: Principal = APPROVER, delay_s: float = 45.0
    ) -> ScriptedApprover:
        return ScriptedApprover(principal, behaviour, delay_s, self.clock)

    def test_approve_behaviour_advances_clock_by_delay_then_approves(self) -> None:
        self._approver("approve").respond(self.request, self.service)
        self.assertEqual(START + 45, self.clock.now())
        self.assertIs(ApprovalState.APPROVED, self.request.state)
        self.assertEqual(START + 45, self.request.decided_at)

    def test_reject_behaviour_rejects_as_its_principal(self) -> None:
        self._approver("reject").respond(self.request, self.service)
        self.assertIs(ApprovalState.REJECTED, self.request.state)
        self.assertEqual(APPROVER, self.request.decided_by)

    def test_timeout_behaviour_leaves_request_open_and_untouched(self) -> None:
        self._approver("timeout").respond(self.request, self.service)
        self.assertEqual(START + 45, self.clock.now())
        self.assertIs(ApprovalState.REQUESTED, self.request.state)
        self.assertEqual(
            (None, None, ""), (self.request.decided_by, self.request.decided_at, self.request.note)
        )

    def test_unknown_behaviour_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self._approver("maybe")

    def test_denied_approver_records_error_and_leaves_request_open(self) -> None:
        approver = self._approver("approve", principal=ANALYST)
        approver.respond(self.request, self.service)
        self.assertIsNotNone(approver.last_error)
        self.assertIn("may not approve restart_service", approver.last_error)
        self.assertIn(approver.last_error, self.request.note)
        self.assertIs(ApprovalState.REQUESTED, self.request.state)

    def test_delay_past_timeout_expires_request_and_records_transition(self) -> None:
        approver = self._approver("approve", delay_s=TIMEOUT_S + 1)
        approver.respond(self.request, self.service)
        self.assertIs(ApprovalState.EXPIRED, self.request.state)
        self.assertIsNone(self.request.decided_by)
        self.assertIn("expired -> approved", approver.last_error)

    def test_negative_delay_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self._approver("approve", delay_s=-1.0)


if __name__ == "__main__":
    unittest.main()
