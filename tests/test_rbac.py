"""Unit tests for ``incident_copilot.governance.rbac``: the level axis of the risk gate."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import PermissionDenied
from incident_copilot.core.models import ActionEffect, Principal, Role, SupportLevel, ToolSpec
from incident_copilot.governance.rbac import RoleRegistry


def _spec(
    effect: ActionEffect = ActionEffect.REVERSIBLE_CHANGE,
    min_level: SupportLevel = SupportLevel.L2,
    name: str = "restart_service",
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="test tool",
        effect=effect,
        min_level=min_level,
        required_args=("service",),
    )


def _principal(role: Role, user_id: str = "someone") -> Principal:
    return Principal(user_id=user_id, role=role)


L2_TOOL = _spec()
L3_TOOL = _spec(effect=ActionEffect.IRREVERSIBLE_CHANGE, min_level=SupportLevel.L3, name="purge_queue")
REQUESTER = _principal(Role.L2_ENGINEER, "a.kumar")


class RoleRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rbac = RoleRegistry()

    # level_of

    def test_level_of_l1_analyst_is_l1(self) -> None:
        self.assertIs(SupportLevel.L1, self.rbac.level_of(Role.L1_ANALYST))

    def test_level_of_l2_engineer_is_l2(self) -> None:
        self.assertIs(SupportLevel.L2, self.rbac.level_of(Role.L2_ENGINEER))

    def test_level_of_l3_sre_is_l3(self) -> None:
        self.assertIs(SupportLevel.L3, self.rbac.level_of(Role.L3_SRE))

    def test_level_of_change_approver_is_l2(self) -> None:
        self.assertIs(SupportLevel.L2, self.rbac.level_of(Role.CHANGE_APPROVER))

    def test_level_of_unknown_role_raises_permission_denied(self) -> None:
        partial = RoleRegistry({Role.L1_ANALYST: SupportLevel.L1})
        with self.assertRaises(PermissionDenied):
            partial.level_of(Role.L3_SRE)

    # can_invoke

    def test_can_invoke_when_level_equals_min_level(self) -> None:
        self.assertIs(True, self.rbac.can_invoke(Role.L2_ENGINEER, L2_TOOL))

    def test_cannot_invoke_when_level_is_one_below_min_level(self) -> None:
        self.assertIs(False, self.rbac.can_invoke(Role.L1_ANALYST, L2_TOOL))

    # can_approve

    def test_change_approver_can_approve_l2_tool(self) -> None:
        approver = _principal(Role.CHANGE_APPROVER, "m.weber")
        self.assertIs(True, self.rbac.can_approve(approver, REQUESTER, L2_TOOL))

    def test_change_approver_cannot_approve_l3_tool(self) -> None:
        approver = _principal(Role.CHANGE_APPROVER, "m.weber")
        self.assertIs(False, self.rbac.can_approve(approver, REQUESTER, L3_TOOL))

    def test_l3_sre_can_approve_l3_tool(self) -> None:
        approver = _principal(Role.L3_SRE, "s.ito")
        self.assertIs(True, self.rbac.can_approve(approver, REQUESTER, L3_TOOL))

    def test_l2_engineer_can_never_approve_even_at_tool_level(self) -> None:
        approver = _principal(Role.L2_ENGINEER, "b.chen")
        self.assertIs(False, self.rbac.can_approve(approver, REQUESTER, L2_TOOL))

    def test_l1_analyst_can_never_approve(self) -> None:
        approver = _principal(Role.L1_ANALYST, "j.doe")
        l1_tool = _spec(effect=ActionEffect.READ, min_level=SupportLevel.L1, name="get_logs")
        self.assertIs(False, self.rbac.can_approve(approver, REQUESTER, l1_tool))

    def test_same_user_cannot_approve_own_request(self) -> None:
        approver = _principal(Role.CHANGE_APPROVER, REQUESTER.user_id)
        self.assertIs(False, self.rbac.can_approve(approver, REQUESTER, L2_TOOL))

    # describe

    def test_describe_formats_role_value_and_level_name(self) -> None:
        self.assertEqual("l2_engineer (L2)", self.rbac.describe(Role.L2_ENGINEER))

    def test_describe_marks_a_role_without_level_as_unknown(self) -> None:
        partial = RoleRegistry({Role.L1_ANALYST: SupportLevel.L1})
        self.assertEqual("l3_sre (unknown level)", partial.describe(Role.L3_SRE))


if __name__ == "__main__":
    unittest.main()
