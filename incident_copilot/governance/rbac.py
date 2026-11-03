"""Role-based access control: the level axis of the risk gate.

Roles map to support levels; a tool declares the minimum level that may
invoke it. Approval authority is stricter than invocation: only approver
roles count, they must meet the tool's level, and an approver may never
approve their own request (four-eyes).
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from incident_copilot.core.errors import PermissionDenied
from incident_copilot.core.models import Principal, Role, SupportLevel, ToolSpec

ROLE_LEVELS: Mapping[Role, SupportLevel] = MappingProxyType(
    {
        Role.L1_ANALYST: SupportLevel.L1,
        Role.L2_ENGINEER: SupportLevel.L2,
        Role.L3_SRE: SupportLevel.L3,
        Role.CHANGE_APPROVER: SupportLevel.L2,
    }
)
APPROVER_ROLES: frozenset[Role] = frozenset({Role.CHANGE_APPROVER, Role.L3_SRE})
UNKNOWN_LEVEL = "unknown level"


class RoleRegistry:
    """Answers level and authority questions for a fixed role-to-level mapping."""

    def __init__(self, levels: Mapping[Role, SupportLevel] = ROLE_LEVELS) -> None:
        self._levels: dict[Role, SupportLevel] = dict(levels)

    def level_of(self, role: Role) -> SupportLevel:
        """Support level of ``role``; ``PermissionDenied`` for a role not in the mapping."""
        try:
            return self._levels[role]
        except KeyError:
            raise PermissionDenied(f"unknown role {role!r}: no support level assigned") from None

    def can_invoke(self, role: Role, spec: ToolSpec) -> bool:
        """True when the role's level meets the tool's minimum level."""
        return self.level_of(role) >= spec.min_level

    def can_approve(self, approver: Principal, requester: Principal, spec: ToolSpec) -> bool:
        """True for an approver role at the tool's level who is not the requester."""
        if approver.role not in APPROVER_ROLES:
            return False
        if self.level_of(approver.role) < spec.min_level:
            return False
        return approver.user_id != requester.user_id

    def describe(self, role: Role) -> str:
        """Role and level in one phrase, e.g. ``"l2_engineer (L2)"``, for audit reasons."""
        level = self._levels.get(role)
        return f"{role.value} ({level.name if level is not None else UNKNOWN_LEVEL})"
