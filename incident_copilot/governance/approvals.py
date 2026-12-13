"""Human approval of reversible changes.

``ApprovalService`` is the only code that changes an ``ApprovalRequest``'s
state. It enforces the lifecycle (requested -> approved | rejected |
expired), the approver's authority through ``RoleRegistry`` and expiry
against the run's clock. ``ScriptedApprover`` stands in for the human in
simulations and evals.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from math import isfinite
from typing import TYPE_CHECKING, Mapping, Protocol

from incident_copilot.core.errors import InvalidTransition, PermissionDenied
from incident_copilot.core.models import (
    ActionEffect,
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
        self, clock: Clock, rbac: RoleRegistry, registry: SpecLookup, timeout_s: float,
        *, request_prefix: str = REQUEST_ID_PREFIX,
    ) -> None:
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("approval timeout must be finite and positive")
        self._clock = clock
        self._rbac = rbac
        self._registry = registry
        self._timeout_s = timeout_s
        self._request_prefix = request_prefix
        self._requests: dict[str, ApprovalRequest] = {}
        # Callers hold mutable requests. Keep an independent record of the
        # last transition made by this service, including the exact proposal.
        self._receipts: dict[str, ApprovalRequest] = {}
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
            request_id=f"{self._request_prefix}{self._issued:06d}",
            ticket_id=ticket_id,
            proposal=deepcopy(proposal),
            requested_by=requested_by,
            requested_at=requested_at,
            expires_at=requested_at + self._timeout_s,
        )
        self._requests[request.request_id] = request
        self._receipts[request.request_id] = deepcopy(request)
        return request

    def authorises(
        self, request_id: str, ticket_id: str, proposal: Proposal, requested_by: Principal
    ) -> bool:
        """Recheck the exact approved action and its deadline at dispatch, including retries."""
        receipt = self._receipts.get(request_id)
        if receipt is None or receipt.state is not ApprovalState.APPROVED:
            return False
        spec = self._registry.get(receipt.proposal.tool_name)
        return (
            self._unchanged(request_id)
            and receipt.ticket_id == ticket_id
            and receipt.requested_by == requested_by
            and _same_proposal(receipt.proposal, proposal)
            and receipt.decided_by is not None
            and receipt.decided_at is not None
            and receipt.requested_at <= receipt.decided_at <= self._clock.now() < receipt.expires_at
            and spec.effect is ActionEffect.REVERSIBLE_CHANGE
            and self._rbac.can_invoke(requested_by.role, spec)
            and self._rbac.can_approve(receipt.decided_by, requested_by, spec)
        )

    def _unchanged(self, request_id: str) -> bool:
        receipt = self._receipts[request_id]
        request = self._requests[request_id]
        # ScriptedApprover may append a refusal note. Notes grant no authority.
        return (
            replace(request, note=receipt.note) == receipt
            and request.state is receipt.state
            and _same_proposal(request.proposal, receipt.proposal)
        )

    def approve(self, request_id: str, approver: Principal, note: str = "") -> ApprovalRequest:
        """Approve an open request on behalf of ``approver``."""
        return self._decide(request_id, approver, ApprovalState.APPROVED, note)

    def reject(self, request_id: str, approver: Principal, note: str = "") -> ApprovalRequest:
        """Reject an open request on behalf of ``approver``."""
        return self._decide(request_id, approver, ApprovalState.REJECTED, note)

    def check(self, request_id: str) -> ApprovalRequest:
        """Return the request, expiring it first if its deadline has passed."""
        request = self.get(request_id)
        if not self._unchanged(request_id):
            raise InvalidTransition(f"{request_id}: approval record modified outside the service")
        if request.is_open and self._clock.now() >= request.expires_at:
            self._transition(request, ApprovalState.EXPIRED)
            expiry = f"expired after {self._timeout_s:g}s"
            request.note = f"{request.note}; {expiry}" if request.note else expiry
            self._receipts[request_id] = deepcopy(request)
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
        self._authorise(request, approver)
        self._transition(request, new_state)
        request.decided_by = approver
        request.decided_at = self._clock.now()
        request.note = note
        self._receipts[request_id] = deepcopy(request)
        return request

    def _authorise(self, request: ApprovalRequest, approver: Principal) -> None:
        spec = self._registry.get(request.proposal.tool_name)
        if not approver.user_id.strip() or not request.requested_by.user_id.strip():
            raise PermissionDenied("an approval needs a named requester and approver")
        who = f"{self._rbac.describe(approver.role)} {approver.user_id}"
        if approver.user_id.strip() == request.requested_by.user_id.strip():
            raise PermissionDenied(
                f"{who} may not approve their own request {request.request_id} (four-eyes rule)"
            )
        if self._rbac.can_approve(approver, request.requested_by, spec):
            return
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


def _same_proposal(first: Proposal, second: Proposal) -> bool:
    """Tool arguments are scalar. Distinguish e.g. one replica from a boolean true."""
    return first == second and all(
        type(value) is type(second.arguments[key]) for key, value in first.arguments.items()
    )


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
                service.reject(request.request_id, self.principal, note="scripted rejection")
        except (PermissionDenied, InvalidTransition) as exc:
            self.last_error = str(exc)
            request.note = f"{request.note}; {exc}" if request.note else str(exc)
