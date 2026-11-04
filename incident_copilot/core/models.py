"""Core data model for the incident copilot.

Every package talks to the others through the types defined here. They are
plain dataclasses and enums with no behaviour beyond small helpers, so the
loop, the risk gate, the validator and the audit trail can each be read and
tested on their own.

Conventions:
    * Timestamps are simulated epoch seconds (``float``) taken from the
      run's clock, never from the wall clock.
    * Money is a simulated cost in USD (``float``).
    * Frozen dataclasses are the default; the only mutable model is
      ``ApprovalRequest`` because it is a state machine.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from types import MappingProxyType
from typing import Any, Mapping


class StopReason(str, Enum):
    """Why a run stopped. Stopping is not the same thing as resolving."""

    CONCLUSION = "conclusion"
    BLOCKED = "blocked"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PLANNER_FAILED = "planner_failed"
    TOOL_FAILED = "tool_failed"


class ActionEffect(str, Enum):
    """What a tool does to the world. The risk gate is keyed on this."""

    READ = "read"
    REVERSIBLE_CHANGE = "reversible_change"
    IRREVERSIBLE_CHANGE = "irreversible_change"


class SupportLevel(IntEnum):
    """Operational support tier. Ordered so levels can be compared."""

    L1 = 1
    L2 = 2
    L3 = 3


class Role(str, Enum):
    """Who is operating or approving. ``ROLE_LEVELS`` maps each role to a level."""

    L1_ANALYST = "l1_analyst"
    L2_ENGINEER = "l2_engineer"
    L3_SRE = "l3_sre"
    CHANGE_APPROVER = "change_approver"


ROLE_LEVELS: Mapping[Role, SupportLevel] = MappingProxyType(
    {
        Role.L1_ANALYST: SupportLevel.L1,
        Role.L2_ENGINEER: SupportLevel.L2,
        Role.L3_SRE: SupportLevel.L3,
        Role.CHANGE_APPROVER: SupportLevel.L2,
    }
)


class ProposalKind(str, Enum):
    TOOL_CALL = "tool_call"
    CONCLUDE = "conclude"
    ESCALATE = "escalate"


class GateOutcome(str, Enum):
    AUTO_APPROVE = "auto_approve"
    REQUIRE_APPROVAL = "require_approval"
    RAISE_CHANGE_REQUEST = "raise_change_request"
    DENY = "deny"


class ApprovalState(str, Enum):
    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Principal:
    """A human (or service account) acting through the copilot."""

    user_id: str
    role: Role


@dataclass(frozen=True)
class MetricTarget:
    """A metric the ticket needs back at or below a threshold."""

    metric: str
    threshold: float

    def is_met(self, value: float) -> bool:
        return value <= self.threshold


@dataclass(frozen=True)
class Ticket:
    """An incident ticket as raised by monitoring or a human.

    ``description`` is untrusted free text: it may contain secrets or
    instructions aimed at the planner. It is data, never an instruction.
    """

    ticket_id: str
    service: str
    title: str
    description: str
    severity: str
    targets: tuple[MetricTarget, ...]
    opened_at: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    """The contract of a tool: name, arguments and declared effect."""

    name: str
    description: str
    effect: ActionEffect
    min_level: SupportLevel
    required_args: tuple[str, ...]
    optional_args: tuple[str, ...] = ()
    cost: float = 0.0
    latency_ms: int = 0

    @property
    def is_remedy(self) -> bool:
        return self.effect is not ActionEffect.READ

    @property
    def all_args(self) -> frozenset[str]:
        return frozenset(self.required_args) | frozenset(self.optional_args)


@dataclass(frozen=True)
class Citation:
    """A pointer to a retrieved runbook section (or catalog row)."""

    doc_id: str
    section: str
    chunk_id: str = ""
    score: float = 0.0

    @property
    def key(self) -> tuple[str, str]:
        return (self.doc_id, self.section)


@dataclass(frozen=True)
class Proposal:
    """What the planner wants to do next.

    Only ``TOOL_CALL`` proposals go through validation and the gate. The
    proposal never carries an effect or an approval flag: those come from
    the tool registry and the approval service respectively.
    """

    kind: ProposalKind
    rationale: str
    tool_name: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    citations: tuple[Citation, ...] = ()
    escalate_to: SupportLevel | None = None

    @classmethod
    def tool_call(
        cls,
        tool_name: str,
        arguments: Mapping[str, Any],
        rationale: str,
        citations: tuple[Citation, ...] = (),
    ) -> "Proposal":
        return cls(ProposalKind.TOOL_CALL, rationale, tool_name, dict(arguments), citations)

    @classmethod
    def conclude(cls, rationale: str) -> "Proposal":
        return cls(ProposalKind.CONCLUDE, rationale)

    @classmethod
    def escalate(cls, level: SupportLevel, rationale: str) -> "Proposal":
        return cls(ProposalKind.ESCALATE, rationale, escalate_to=level)


@dataclass(frozen=True)
class ToolResult:
    """The outcome of one tool invocation, after retries."""

    tool_name: str
    ok: bool
    output: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    cost: float = 0.0
    latency_ms: int = 0
    attempts: int = 1


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateDecision:
    """The risk gate's verdict on one proposal."""

    outcome: GateOutcome
    effect: ActionEffect
    reason: str
    required_level: SupportLevel | None = None
    approver_role: Role | None = None

    @property
    def allows_execution(self) -> bool:
        return self.outcome is GateOutcome.AUTO_APPROVE


@dataclass
class ApprovalRequest:
    """A request for a human to approve a reversible change.

    State machine: requested -> approved | rejected | expired. Only
    ``governance.approvals`` may change ``state``.
    """

    request_id: str
    ticket_id: str
    proposal: Proposal
    requested_by: Principal
    requested_at: float
    expires_at: float
    state: ApprovalState = ApprovalState.REQUESTED
    decided_by: Principal | None = None
    decided_at: float | None = None
    note: str = ""

    @property
    def is_open(self) -> bool:
        return self.state is ApprovalState.REQUESTED


@dataclass(frozen=True)
class AuditRecord:
    """One append-only, hash-chained audit entry. Payloads are pre-redacted."""

    sequence: int
    timestamp: float
    ticket_id: str
    event: str
    actor: str
    payload: Mapping[str, Any]
    previous_hash: str
    record_hash: str


@dataclass(frozen=True)
class PlanningContext:
    """Everything the planner is allowed to see when choosing the next step."""

    ticket: Ticket
    principal: Principal
    step: int
    observations: tuple[ToolResult, ...] = ()
    citations: tuple[Citation, ...] = ()
    remedies_applied: tuple[str, ...] = ()
    last_rejection: ValidationResult | None = None


@dataclass(frozen=True)
class StepRecord:
    """One iteration of the loop, kept for the timeline and the report."""

    step: int
    proposal: Proposal | None = None
    validation: ValidationResult | None = None
    gate: GateDecision | None = None
    approval: ApprovalState | None = None
    result: ToolResult | None = None
    note: str = ""


@dataclass(frozen=True)
class RunResult:
    """The outcome of one incident run. ``resolved`` is only true when the
    loop re-read the ticket's metrics and found every target met."""

    ticket_id: str
    stop_reason: StopReason
    resolved: bool
    summary: str
    steps: tuple[StepRecord, ...]
    audit: tuple[AuditRecord, ...]
    escalated_to: SupportLevel | None = None
    change_request_ids: tuple[str, ...] = ()
    tool_calls: int = 0
    cost: float = 0.0
    latency_ms: int = 0

    @property
    def escalated(self) -> bool:
        return self.escalated_to is not None
