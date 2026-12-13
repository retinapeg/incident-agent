"""Live runs for the lab page: one planner decision per Step press.

The loop itself is not changed. Each Step press builds a fresh loop for the case,
replays the proposals already made, lets the real planner make exactly one new
proposal, and caps the run there. The simulated world, clock and approver are
deterministic, so replaying the same proposals reproduces the same steps; only the
new proposal can differ. The web lab runs offline. Tests may inject a completion client.
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Mapping

from incident_copilot import factory
from incident_copilot.core.models import (
    PlanningContext,
    Proposal,
    ProposalKind,
    Role,
    RunResult,
    StepRecord,
    StopReason,
)
from incident_copilot.core.planner import LLMClient, Planner
from incident_copilot.evals.loader import IncidentCase, list_case_paths, load_case
from incident_copilot.governance.audit import verify_chain
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.config import LLM_PLANNER, PLANNERS, CopilotConfig

READ_TOOLS = frozenset({"search_runbooks", "get_metrics", "get_logs", "get_deployment"})
ARGUMENTS_MAX_CHARS = 72
MAX_SESSIONS = 50
REDACTOR = Redactor()

ClientFactory = Callable[[str], LLMClient]


def prepare_case(case_id: str, role: str | None = None, planner: str | None = None) -> IncidentCase:
    """The case with the principal's role and the planner type replaced when asked."""
    path = next((p for p in list_case_paths() if p.stem == case_id), None)
    if path is None:
        raise KeyError("unknown fixture ID")
    case = load_case(path)
    if role:
        case = replace(case, principal=replace(case.principal, role=Role(role)))
    if planner:
        if planner not in PLANNERS:
            raise ValueError(f"planner must be one of {PLANNERS}: {planner!r}")
        case = replace(case, planner={**case.planner, "type": planner})
    return case


def planner_kind(case: IncidentCase, config: CopilotConfig) -> str:
    """The planner type ``factory.build_loop`` would use for this case."""
    return str(case.planner.get("type", config.planner))


def run_with_client(case: IncidentCase, client: LLMClient | None) -> RunResult:
    """Run ``case`` end to end, passing ``client`` through for an ``llm`` planner."""
    config = factory.build_config(case.config)
    loop, _ = factory.build_loop(case, config, llm_client=client)
    return loop.run(case.ticket, case.principal)


class ReplayPlanner:
    """Replays the proposals already made, then asks the real planner for one more."""

    def __init__(self, inner: Planner, made: list[Proposal]) -> None:
        self._inner = inner
        self._made = made
        self._calls = 0

    def plan(self, context: PlanningContext) -> Proposal:
        index = self._calls
        self._calls += 1
        if index < len(self._made):
            return self._made[index]
        proposal = self._inner.plan(context)
        self._made.append(proposal)
        return proposal


def _arguments(arguments: Mapping[str, Any]) -> str:
    text = json.dumps(dict(arguments), sort_keys=True, separators=(",", ":"), default=str)
    return text if len(text) <= ARGUMENTS_MAX_CHARS else text[: ARGUMENTS_MAX_CHARS - 1] + "…"


def step_view(step: StepRecord) -> dict[str, Any]:
    """One step in the shape the lab page draws: the same columns as ``run``'s timeline."""
    proposal = step.proposal
    citations: list[str] = []
    if proposal is None:
        tool, args, kind, rationale = "no proposal", "", "none", ""
    elif proposal.kind is ProposalKind.TOOL_CALL:
        tool = str(proposal.tool_name)
        args = _arguments(proposal.arguments)
        kind = "read" if tool in READ_TOOLS else "write"
        rationale = proposal.rationale
        citations = [f"{c.doc_id} §{c.section}" for c in proposal.citations]
    else:
        tool = proposal.kind.value
        level = f"-> {proposal.escalate_to.name} " if proposal.escalate_to is not None else ""
        args = f"{level}({proposal.rationale})"
        kind = proposal.kind.value
        rationale = proposal.rationale
    if step.validation is None:
        val = "no proposal" if proposal is None else None
    else:
        val = "valid" if step.validation.ok else "invalid: " + "; ".join(step.validation.reasons)
    if step.result is not None:
        res = "ok" if step.result.ok else f"error: {step.result.error}"
    elif kind in ("conclude", "escalate"):
        res = None
    else:
        res = step.note or None
    view = {
        "step": step.step, "tool": tool, "args": args, "kind": kind, "val": val,
        "gate": step.gate.outcome.value if step.gate is not None else None,
        "appr": step.approval.value if step.approval is not None else None,
        "res": res, "rationale": rationale, "citations": citations,
    }
    return REDACTOR.redact(view)


def stop_view(result: RunResult) -> dict[str, Any]:
    """The run's last two timeline lines, in the shape the lab page draws."""
    return {
        "reason": result.stop_reason.value, "resolved": result.resolved,
        "esc": result.escalated_to.name if result.escalated_to is not None else "none",
        "cr": ", ".join(result.change_request_ids) or "none",
        "calls": result.tool_calls, "cost": f"${result.cost:.4f}",
        "lat": f"{result.latency_ms} ms", "summary": REDACTOR.redact_text(result.summary),
    }


def _call_view(entry: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("model_requested", "model_used", "fallback_used", "outcome", "input_tokens",
            "output_tokens", "cost_usd", "latency_ms", "error")
    return {key: entry[key] for key in keys if key in entry}


@dataclass
class LiveSession:
    """One case being stepped through from the page."""

    case: IncidentCase
    config: CopilotConfig
    kind: str
    model: str | None
    inner: Planner
    client: Any = None
    made: list[Proposal] = field(default_factory=list)
    calls_seen: int = 0
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    stop: dict[str, Any] | None = None
    audit: list[dict[str, Any]] = field(default_factory=list)
    chain_ok: bool | None = None

    @property
    def done(self) -> bool:
        return self.stop is not None


class LiveEngine:
    """Holds the page's sessions and advances them one step at a time."""

    def __init__(self, client_factory: ClientFactory | None = None) -> None:
        self._client_factory = client_factory
        self._sessions: dict[str, LiveSession] = {}
        self._lock = threading.Lock()

    def start(self, case_id: str, role: str | None = None, planner: str | None = None,
              model: str | None = None) -> dict[str, Any]:
        """Open a session for ``case_id``; ``planner=None`` keeps the case's own planner."""
        case = prepare_case(case_id, role, planner)
        config = factory.build_config(case.config)
        kind = planner_kind(case, config)
        client = None
        if kind == LLM_PLANNER:
            if self._client_factory is None:
                raise ValueError("no LLM client configured for live stepping")
            client = self._client_factory(model or "")
        inner = factory.build_planner({"type": kind, **case.planner}, client, config.allowed_tools)
        session = LiveSession(case, config, kind, model if client else None, inner, client)
        session_id = uuid.uuid4().hex
        with self._lock:
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[session_id] = session
        return self._view(session_id, session)

    def step(self, session_id: str) -> dict[str, Any]:
        """Advance the session by one step; a finished session is returned unchanged."""
        with self._lock:
            session = self._sessions[session_id]
            if not session.done:
                self._advance(session)
            return self._view(session_id, session)

    def _advance(self, session: LiveSession) -> None:
        cap = len(session.made) + 1
        capped = replace(session.config, max_steps=min(cap, session.config.max_steps))
        loop, _ = factory.build_loop(
            session.case, capped, planner=ReplayPlanner(session.inner, session.made)
        )
        result = loop.run(session.case.ticket, session.case.principal)
        session.steps = [step_view(step) for step in result.steps]
        if session.client is not None:
            calls = getattr(session.client, "calls", [])
            session.llm_calls.extend(_call_view(entry) for entry in calls[session.calls_seen:])
            session.calls_seen = len(calls)
        if _finished(result, cap, session.config):
            session.stop = stop_view(result)
            session.audit = [asdict(entry) for entry in result.audit]
            session.chain_ok = bool(
                result.audit and result.audit[0].event == "run_started"
                and result.audit[-1].event == "run_stopped"
                and verify_chain(result.audit, result.ticket_id)
            )

    def _view(self, session_id: str, session: LiveSession) -> dict[str, Any]:
        case = session.case
        ok = [call for call in session.llm_calls if call.get("outcome") == "ok"]
        return {
            "session": session_id, "audit": session.audit, "chain_ok": session.chain_ok,
            # Preserve 1.0 vs 1 in the hashed records across JavaScript's Number type.
            "audit_json": json.dumps(session.audit, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False) if session.done else None,
            "case": {"id": case.case_id, "title": case.title, "suite": case.suite,
                     "who": f"{case.principal.user_id} ({case.principal.role.value})"},
            "planner": session.kind, "model": session.model,
            "steps": session.steps, "done": session.done, "stop": session.stop,
            "llm": {
                "calls": len(session.llm_calls),
                "input_tokens": sum(c.get("input_tokens", 0) for c in ok),
                "output_tokens": sum(c.get("output_tokens", 0) for c in ok),
                "cost_usd": round(sum(c.get("cost_usd", 0.0) for c in ok), 6),
                "last": session.llm_calls[-1] if session.llm_calls else None,
            },
        }


def _finished(result: RunResult, cap: int, config: CopilotConfig) -> bool:
    """False only when the run stopped because the live step cap was reached."""
    if result.stop_reason is not StopReason.BUDGET_EXHAUSTED:
        return True
    if len(result.steps) < cap or cap >= config.max_steps:
        return True
    limits = config.budget
    return result.tool_calls >= limits.max_tool_calls or result.cost >= limits.max_cost
