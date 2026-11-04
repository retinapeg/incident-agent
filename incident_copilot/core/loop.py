"""The incident loop: observe -> plan -> validate -> gate -> execute -> record.

``IncidentLoop`` owns only the control flow. Planning, validation, risk
decisions, approvals, change requests, tool execution, budgeting and auditing
are injected, so each can be tested on its own and swapped before production.
Every path through a step records a ``StepRecord`` and lands in the audit
trail, and a run ends with exactly one ``StopReason``.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

from incident_copilot.core.errors import BudgetExceeded, PlannerError, RetryExhausted
from incident_copilot.core.models import (
    ApprovalRequest,
    ApprovalState,
    Citation,
    GateDecision,
    GateOutcome,
    PlanningContext,
    Principal,
    Proposal,
    ProposalKind,
    RunResult,
    StepRecord,
    StopReason,
    SupportLevel,
    Ticket,
    ToolResult,
    ToolSpec,
    ValidationResult,
)
from incident_copilot.ops.retry import retry_call
from incident_copilot.retrieval.citations import citation_from_dict

if TYPE_CHECKING:
    from incident_copilot.core.planner import Planner
    from incident_copilot.core.policy import RiskGate
    from incident_copilot.core.validation import ProposalValidator
    from incident_copilot.governance.approvals import ApprovalService, Approver
    from incident_copilot.governance.audit import AuditTrail
    from incident_copilot.ops.budget import Budget
    from incident_copilot.ops.clock import Clock
    from incident_copilot.ops.retry import RetryPolicy
    from incident_copilot.tools.change_requests import ChangeRequestService
    from incident_copilot.tools.registry import ToolRegistry

COPILOT_ACTOR = "copilot"
SYSTEM_ACTOR = "system"
VERIFY_TOOL = "get_metrics"


@dataclass
class RunState:
    """Mutable state of one run; it never leaves the loop."""

    ticket: Ticket
    principal: Principal
    started_at: float
    steps: list[StepRecord] = field(default_factory=list)
    observations: list[ToolResult] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    remedies_applied: list[str] = field(default_factory=list)
    change_request_ids: list[str] = field(default_factory=list)
    rejections_in_a_row: int = 0


class IncidentLoop:
    """Drives one incident from ticket to ``RunResult``."""

    def __init__(
        self,
        *,
        planner: Planner,
        registry: ToolRegistry,
        validator: ProposalValidator,
        gate: RiskGate,
        approvals: ApprovalService,
        approver: Approver,
        change_requests: ChangeRequestService,
        audit: AuditTrail,
        budget: Budget,
        clock: Clock,
        retry_policy: RetryPolicy,
        max_steps: int = 12,
        max_rejections: int = 3,
    ) -> None:
        self._planner = planner
        self._registry = registry
        self._validator = validator
        self._risk_gate = gate
        self._approvals = approvals
        self._approver = approver
        self._change_requests = change_requests
        self._audit = audit
        self._budget = budget
        self._clock = clock
        self._retry_policy = retry_policy
        self._max_steps = max_steps
        self._max_rejections = max_rejections

    def run(self, ticket: Ticket, principal: Principal) -> RunResult:
        """Run the loop until it stops; expected failures become stop reasons."""
        if self._audit.records():
            raise RuntimeError("an IncidentLoop runs exactly one incident; build a new one")
        state = RunState(ticket, principal, started_at=self._clock.now())
        self._audit.append(
            "run_started", principal.user_id,
            {"ticket": asdict(ticket), "principal": asdict(principal)},
        )
        while len(state.steps) < self._max_steps and not self._budget.exhausted():
            context = self._observe(state)
            try:
                proposal = self._plan(context)
            except PlannerError as exc:
                record = StepRecord(context.step)
                return self._stop(
                    state, record, StopReason.PLANNER_FAILED, f"planner failed: {exc}"
                )
            result = self._step(state, StepRecord(context.step, proposal))
            if result is not None:
                return result
        return self._finish(
            state, StopReason.BUDGET_EXHAUSTED, False, "step, tool-call or cost limit reached"
        )

    def _observe(self, state: RunState) -> PlanningContext:
        """Assemble what the planner may see: ticket, observations, citations, remedies."""
        last_rejection = state.steps[-1].validation if state.rejections_in_a_row else None
        context = PlanningContext(
            ticket=state.ticket,
            principal=state.principal,
            step=len(state.steps) + 1,
            observations=tuple(state.observations),
            citations=tuple(state.citations),
            remedies_applied=tuple(state.remedies_applied),
            last_rejection=last_rejection,
        )
        payload = {"step": context.step, "observations": len(state.observations)}
        self._audit.append("observe", COPILOT_ACTOR, payload)
        return context

    def _plan(self, context: PlanningContext) -> Proposal:
        """Ask the planner; any failure to produce a proposal is a planner failure."""
        try:
            proposal = self._planner.plan(context)
        except PlannerError:
            raise
        except Exception as exc:
            raise PlannerError(f"{type(exc).__name__}: {exc}") from exc
        if proposal is None:
            raise PlannerError("planner returned no proposal")
        self._audit.append(
            "plan", COPILOT_ACTOR, {"step": context.step, "proposal": asdict(proposal)}
        )
        return proposal

    def _step(self, state: RunState, record: StepRecord) -> RunResult | None:
        """Validate one proposal; return a result when the run must stop."""
        proposal = record.proposal
        validation = self._validate(proposal, state)
        record = replace(record, validation=validation)
        if validation.ok and proposal.kind is not ProposalKind.TOOL_CALL:
            self._record(state, record)
            return self._conclude(state, proposal)
        if validation.ok:
            state.rejections_in_a_row = 0
            return self._authorise(state, record)
        state.rejections_in_a_row += 1
        self._record(state, replace(record, note="rejected: " + "; ".join(validation.reasons)))
        if state.rejections_in_a_row < self._max_rejections:
            return None
        summary = f"{self._max_rejections} consecutive proposals failed validation"
        return self._finish(state, StopReason.PLANNER_FAILED, False, summary)

    def _validate(self, proposal: Proposal, state: RunState) -> ValidationResult:
        validation = self._validator.validate(proposal, state.ticket, tuple(state.citations))
        payload = {"tool": proposal.tool_name, "validation": asdict(validation)}
        self._audit.append("validate", COPILOT_ACTOR, payload)
        return validation

    def _authorise(self, state: RunState, record: StepRecord) -> RunResult | None:
        """Gate a valid tool call, seek approval when required, then execute it."""
        proposal = record.proposal
        spec = self._registry.get(proposal.tool_name)
        decision = self._gate(proposal, spec, state.principal)
        record = replace(record, gate=decision)
        if decision.outcome is GateOutcome.DENY:
            return self._stop(
                state, record, StopReason.BLOCKED, decision.reason, decision.required_level
            )
        if decision.outcome is GateOutcome.RAISE_CHANGE_REQUEST:
            return self._raise_change_request(state, record, spec)
        if not self._budget.can_afford(spec.cost):
            summary = f"budget exhausted: cannot afford {spec.name}"
            return self._stop(state, record, StopReason.BUDGET_EXHAUSTED, summary)
        approval = None
        if decision.outcome is GateOutcome.REQUIRE_APPROVAL:
            approval = self._seek_approval(state, record.step, proposal)
            record = replace(record, approval=approval.state)
            if approval.state is not ApprovalState.APPROVED or approval.decided_by is None:
                summary = f"approval {approval.state.value} for {spec.name}"
                return self._stop(state, record, StopReason.BLOCKED, summary)
        elif not decision.allows_execution:
            return self._stop(state, record, StopReason.BLOCKED, decision.reason)
        try:
            result = self._execute(state, record.step, proposal, spec, approval)
        except BudgetExceeded as exc:
            return self._stop(
                state, record, StopReason.BUDGET_EXHAUSTED, f"budget exhausted: {exc}"
            )
        self._record(state, replace(record, result=result))
        if result.ok:
            return None
        return self._finish(
            state, StopReason.TOOL_FAILED, False, f"{spec.name} failed: {result.error}"
        )

    def _gate(self, proposal: Proposal, spec: ToolSpec, principal: Principal) -> GateDecision:
        decision = self._risk_gate.decide(proposal, spec, principal)
        self._audit.append("gate", COPILOT_ACTOR, {"tool": spec.name, "decision": asdict(decision)})
        return decision

    def _raise_change_request(
        self, state: RunState, record: StepRecord, spec: ToolSpec
    ) -> RunResult:
        """Irreversible changes are never executed: file a change request and stop."""
        request = self._change_requests.raise_request(state.ticket, record.proposal, spec)
        state.change_request_ids.append(request.cr_id)
        payload = {"step": record.step, "cr_id": request.cr_id, "tool": spec.name}
        self._audit.append("change_request_raised", COPILOT_ACTOR, payload)
        summary = (
            f"change request {request.cr_id} raised for {spec.name}; "
            "irreversible changes are never executed"
        )
        return self._stop(state, record, StopReason.BLOCKED, summary)

    def _seek_approval(self, state: RunState, step: int, proposal: Proposal) -> ApprovalRequest:
        """Ask the approver, then wait on the clock until the request is decided or expires."""
        request = self._approvals.request(state.ticket.ticket_id, proposal, state.principal)
        payload = {"step": step, "request_id": request.request_id}
        self._audit.append("approval_requested", state.principal.user_id, payload)
        self._approver.respond(request, self._approvals)
        request = self._approvals.check(request.request_id)
        if request.is_open and request.expires_at > self._clock.now():
            self._clock.advance(request.expires_at - self._clock.now())
            request = self._approvals.check(request.request_id)
        actor = request.decided_by.user_id if request.decided_by else SYSTEM_ACTOR
        payload = {
            "step": step, "request_id": request.request_id,
            "state": request.state.value, "note": request.note,
        }
        self._audit.append("approval_decided", actor, payload)
        return request

    def _execute(
        self,
        state: RunState,
        step: int,
        proposal: Proposal,
        spec: ToolSpec,
        approval: ApprovalRequest | None = None,
        event: str = "execute",
    ) -> ToolResult:
        """Invoke one tool with budget, retry, clock and audit accounting."""
        if not self._budget.can_afford(spec.cost):
            raise BudgetExceeded(f"cannot afford {spec.name} (cost {spec.cost:.3f})")
        arguments = dict(proposal.arguments)
        try:
            raw, attempts = retry_call(
                lambda: self._registry.invoke(spec.name, arguments), self._retry_policy, self._clock
            )
        except RetryExhausted as exc:
            raw, attempts = ToolResult(spec.name, ok=False, error=str(exc)), exc.attempts
        result = replace(
            raw, cost=spec.cost if raw.ok else 0.0, latency_ms=spec.latency_ms, attempts=attempts
        )
        self._clock.advance(spec.latency_ms / 1000)
        if result.ok:
            self._budget.charge(spec.cost)
            self._harvest(state, result, spec)
        payload: dict[str, Any] = {
            "step": step, "tool": spec.name, "effect": spec.effect.value, "arguments": arguments,
            "ok": result.ok, "attempts": result.attempts, "cost": result.cost,
            "latency_ms": result.latency_ms,
            "approval_state": approval.state.value if approval else None,
            "approval_request_id": approval.request_id if approval else None,
        }
        self._audit.append(event, COPILOT_ACTOR, payload)
        return result

    def _harvest(self, state: RunState, result: ToolResult, spec: ToolSpec) -> None:
        """Keep a successful result as an observation, with any citations it carried."""
        state.observations.append(result)
        for item in result.output.get("citations", ()):
            state.citations.append(citation_from_dict(item))
        if spec.is_remedy:
            state.remedies_applied.append(spec.name)

    def _record(self, state: RunState, step_record: StepRecord) -> None:
        state.steps.append(step_record)

    def _conclude(self, state: RunState, proposal: Proposal) -> RunResult:
        """Stop with CONCLUSION; only a CONCLUDE whose targets verify as met is resolved."""
        if proposal.kind is ProposalKind.ESCALATE:
            return self._finish(
                state, StopReason.CONCLUSION, False, proposal.rationale, proposal.escalate_to
            )
        if not state.ticket.targets:
            summary = "concluded, but the ticket names no metric target to verify"
            return self._finish(state, StopReason.CONCLUSION, False, summary)
        try:
            breaching = self._verify_targets(state)
        except BudgetExceeded as exc:
            summary = f"concluded, but could not afford verification: {exc}"
            return self._finish(state, StopReason.CONCLUSION, False, summary)
        if breaching:
            summary = f"concluded, but not verified within SLO: {', '.join(breaching)}"
            return self._finish(state, StopReason.CONCLUSION, False, summary)
        return self._finish(state, StopReason.CONCLUSION, True, "every target verified within SLO")

    def _verify_targets(self, state: RunState) -> list[str]:
        """Re-read every target metric through the registry; return the unmet ones."""
        step = len(state.steps)
        spec = self._registry.get(VERIFY_TOOL)
        breaching: list[str] = []
        for target in state.ticket.targets:
            arguments = {"service": state.ticket.service, "metric": target.metric}
            proposal = Proposal.tool_call(VERIFY_TOOL, arguments, "verify")
            result = self._execute(state, step, proposal, spec, event="verify")
            if not result.ok:
                breaching.append(f"{target.metric} (read failed)")
            elif not target.is_met(result.output.get("latest", float("inf"))):
                breaching.append(f"{target.metric} still breaching")
        return breaching

    def _stop(
        self,
        state: RunState,
        record: StepRecord,
        stop_reason: StopReason,
        summary: str,
        escalated_to: SupportLevel | None = None,
    ) -> RunResult:
        """Record the current step with the stop summary, then finish unresolved."""
        self._record(state, replace(record, note=summary))
        return self._finish(state, stop_reason, False, summary, escalated_to)

    def _finish(
        self,
        state: RunState,
        stop_reason: StopReason,
        resolved: bool,
        summary: str,
        escalated_to: SupportLevel | None = None,
    ) -> RunResult:
        payload = {
            "stop_reason": stop_reason.value, "resolved": resolved,
            "summary": summary, "budget": self._budget.snapshot(),
        }
        self._audit.append("run_stopped", state.principal.user_id, payload)
        return RunResult(
            ticket_id=state.ticket.ticket_id,
            stop_reason=stop_reason,
            resolved=resolved,
            summary=summary,
            steps=tuple(state.steps),
            audit=self._audit.records(),
            escalated_to=escalated_to,
            change_request_ids=tuple(state.change_request_ids),
            tool_calls=self._budget.tool_calls,
            cost=self._budget.cost,
            latency_ms=round((self._clock.now() - state.started_at) * 1000),
        )
