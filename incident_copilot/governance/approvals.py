"""Human approval of reversible changes.

``ApprovalService`` is the only code that changes an ``ApprovalRequest``'s
state. It enforces the lifecycle (requested -> approved | rejected |
expired), the approver's authority through ``RoleRegistry`` and expiry
against the run's clock. ``ScriptedApprover`` stands in for the human in
simulations and evals.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Mapping, Protocol

from incident_copilot.core.errors import InvalidTransition, PermissionDenied
from incident_copilot.core.models import (
    ApprovalRequest,
    ApprovalState,
    Principal,
    Proposal,
    ToolSpec,
)
from incident_copilot.governance.rbac import RoleRegistry

if TYPE_CHECKING:
    from incident_copilot.ops.clock import Clock

ALLOWED_TRANSITIONS: Mapping[ApprovalState, frozenset[ApprovalState]] = {
    ApprovalState.REQUESTED: frozenset(
        {ApprovalState.APPROVED, ApprovalState.REJECTED, ApprovalState.EXPIRED}
    ),
}
REQUEST_ID_PREFIX = "APR-"
SCRIPTED_BEHAVIOURS = frozenset({"approve", "reject", "timeout"})


class SpecLookup(Protocol):
    """The slice of the tool registry the approval service needs."""

    def get(self, name: str) -> ToolSpec: ...


class ApprovalService:
    """Issues approval requests and applies human decisions to them."""

    def __init__(
        self, clock: Clock, rbac: RoleRegistry, registry: SpecLookup, timeout_s: float
    ) -> None:
        self._clock = clock
        self._rbac = rbac
        self._registry = registry
        self._timeout_s = timeout_s
        self._requests: dict[str, ApprovalRequest] = {}
        self._issued = 0

    def request(
        self, ticket_id: str, proposal: Proposal, requested_by: Principal
    ) -> ApprovalRequest:
        """Open a request for ``proposal``; it expires ``timeout_s`` after now."""
        if proposal.tool_name is None:
            raise ValueError("only tool-call proposals can be submitted for approval")
        self._issued += 1
        requested_at = self._clock.now()
        request = ApprovalRequest(
            request_id=f"{REQUEST_ID_PREFIX}{self._issued:06d}",
            ticket_id=ticket_id,
            proposal=proposal,
            requested_by=requested_by,
            requested_at=requested_at,
            expires_at=requested_at + self._timeout_s,
        )
        self._requests[request.request_id] = request
        return request

    def approve(self, request_id: str, approver: Principal, note: str = "") -> ApprovalRequest:
        """Approve an open request on behalf of ``approver``."""
        return self._decide(request_id, approver, ApprovalState.APPROVED, note)

    def reject(self, request_id: str, approver: Principal, note: str = "") -> ApprovalRequest:
        """Reject an open request on behalf of ``approver``."""
        return self._decide(request_id, approver, ApprovalState.REJECTED, note)

    def check(self, request_id: str) -> ApprovalRequest:
        """Return the request, expiring it first if its deadline has passed."""
        request = self.get(request_id)
        if request.is_open and self._clock.now() >= request.expires_at:
            self._transition(request, ApprovalState.EXPIRED)
            expiry = f"expired after {self._timeout_s:g}s"
            request.note = f"{request.note}; {expiry}" if request.note else expiry
        return request

    def get(self, request_id: str) -> ApprovalRequest:
        """Return the request with ``request_id``; ``KeyError`` when there is none."""
        try:
            return self._requests[request_id]
        except KeyError:
            known = ", ".join(sorted(self._requests)) or "none"
            raise KeyError(f"unknown approval request {request_id!r} (known: {known})") from None

    def pending(self) -> list[ApprovalRequest]:
        """Requests still awaiting a decision, by request id, after applying expiry."""
        checked = (self.check(request_id) for request_id in sorted(self._requests))
        return [request for request in checked if request.is_open]

    def _decide(
        self, request_id: str, approver: Principal, new_state: ApprovalState, note: str
    ) -> ApprovalRequest:
        request = self.check(request_id)
        self._transition(request, new_state)
        self._authorise(request, approver)
        request.decided_by = approver
        request.decided_at = self._clock.now()
        request.note = note
        return request

    def _authorise(self, request: ApprovalRequest, approver: Principal) -> None:
        spec = self._registry.get(request.proposal.tool_name)
        if self._rbac.can_approve(approver, request.requested_by, spec):
            return
        who = f"{self._rbac.describe(approver.role)} {approver.user_id}"
        if approver.user_id == request.requested_by.user_id:
            raise PermissionDenied(
                f"{who} may not approve their own request {request.request_id} (four-eyes rule)"
            )
        raise PermissionDenied(
            f"{who} may not approve {spec.name}: "
            f"needs an approver role at level {spec.min_level.name} or above"
        )

    @staticmethod
    def _transition(request: ApprovalRequest, new_state: ApprovalState) -> None:
        allowed = ALLOWED_TRANSITIONS.get(request.state, frozenset())
        if new_state not in allowed:
            raise InvalidTransition(
                f"{request.request_id}: {request.state.value} -> {new_state.value}"
            )
        request.state = new_state


class Approver(Protocol):
    """A human, simulated or real, who answers approval requests."""

    def respond(self, request: ApprovalRequest, service: ApprovalService) -> None: ...


class ScriptedApprover:
    """A simulated approver that waits ``delay_s`` and then follows a fixed behaviour."""

    def __init__(self, principal: Principal, behaviour: str, delay_s: float, clock: Clock) -> None:
        if behaviour not in SCRIPTED_BEHAVIOURS:
            raise ValueError(
                f"unknown approver behaviour {behaviour!r}; expected one of "
                f"{', '.join(sorted(SCRIPTED_BEHAVIOURS))}"
            )
        if delay_s < 0:
            raise ValueError(f"delay_s must not be negative: {delay_s}")
        self.principal = principal
        self.behaviour = behaviour
        self.delay_s = delay_s
        self._clock = clock
        self.last_error: str | None = None

    def respond(self, request: ApprovalRequest, service: ApprovalService) -> None:
        """Advance the clock by the scripted delay, then approve, reject or stay silent."""
        self._clock.advance(self.delay_s)
        try:
            if self.behaviour == "approve":
                service.approve(request.request_id, self.principal, note="scripted approval")
            elif self.behaviour == "reject":
                service.approve(request.request_id, self.principal, note="scripted rejection")
        except (PermissionDenied, InvalidTransition) as exc:
            self.last_error = str(exc)
            request.note = f"{request.note}; {exc}" if request.note else str(exc)
