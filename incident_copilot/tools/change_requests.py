"""Change requests for irreversible actions.

When the risk gate meets an irreversible tool the copilot executes nothing:
it raises a change request here for a human change board to handle outside
the copilot. The service only records requests. It holds no tool handlers
and has no way to run one.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from incident_copilot.core.models import Citation, Proposal, Ticket, ToolSpec

if TYPE_CHECKING:
    from incident_copilot.ops.clock import Clock

STATE_SUBMITTED = "submitted"
CR_ID_WIDTH = 6
NO_RATIONALE = "no rationale given"


@dataclass(frozen=True)
class ChangeRequest:
    """A recorded request for a human to carry out an irreversible change."""

    cr_id: str
    ticket_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    justification: str
    citations: tuple[Citation, ...]
    state: str = STATE_SUBMITTED
    created_at: float = 0.0


class ChangeRequestService:
    """Raises and keeps change requests in memory for one run."""

    def __init__(self, clock: Clock, prefix: str = "CR") -> None:
        self._clock = clock
        self._prefix = prefix
        self._counter = 0
        self._requests: dict[str, ChangeRequest] = {}

    def raise_request(self, ticket: Ticket, proposal: Proposal, spec: ToolSpec) -> ChangeRequest:
        """Record a request for ``spec`` on behalf of ``ticket``; nothing is executed."""
        self._counter += 1
        request = ChangeRequest(
            cr_id=f"{self._prefix}-{self._counter:0{CR_ID_WIDTH}d}",
            ticket_id=ticket.ticket_id,
            tool_name=spec.name,
            arguments=dict(proposal.arguments),
            justification=_justification(proposal, spec),
            citations=tuple(proposal.citations),
            created_at=self._clock.now(),
        )
        self._requests[request.cr_id] = request
        return request

    def get(self, cr_id: str) -> ChangeRequest:
        """The request with ``cr_id``; ``KeyError`` if there is none."""
        return self._requests[cr_id]

    def all(self) -> tuple[ChangeRequest, ...]:
        """Every request raised so far, in order."""
        return tuple(self._requests.values())


def _justification(proposal: Proposal, spec: ToolSpec) -> str:
    rationale = proposal.rationale.strip() or NO_RATIONALE
    return f"{spec.name} ({spec.description}): {rationale}"
