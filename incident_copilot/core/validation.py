"""Proposal validation: the first guardrail in front of the risk gate.

The validator checks the shape of a proposal against the registry, the allowlist,
the ticket and what was actually retrieved. It never looks at who is asking (the
gate's job), never mutates the proposal, and reports every failed check.
"""
from __future__ import annotations

from typing import Protocol, Sequence

from incident_copilot.core.catalog import argument_problem
from incident_copilot.core.models import (
    ActionEffect,
    Citation,
    Proposal,
    ProposalKind,
    SupportLevel,
    Ticket,
    ToolResult,
    ToolSpec,
    ValidationResult,
)
from incident_copilot.retrieval.citations import format_citation, missing_citations, parse_remedy

SERVICE_ARG = "service"


class ToolCatalog(Protocol):
    """The slice of the tool registry the validator relies on."""

    def has(self, name: str) -> bool: ...

    def get(self, name: str) -> ToolSpec: ...


class ProposalValidator:
    """Runs every structural check and collects all the reasons that failed."""

    def __init__(
        self, registry: ToolCatalog, allowed_tools: frozenset[str], *, case_service: str | None = None
    ) -> None:
        self._registry = registry
        self._allowed_tools = frozenset(allowed_tools)
        self._case_service = case_service

    def validate(
        self, proposal: Proposal, ticket: Ticket, retrieved: Sequence[Citation],
        *, observations: Sequence[ToolResult] = (),
    ) -> ValidationResult:
        """Validate one proposal against the ticket and the retrieved citations."""
        reasons = [self._check_conclusion(proposal), self._check_tool_allowed(proposal)]
        name = proposal.tool_name
        if proposal.kind is ProposalKind.TOOL_CALL and isinstance(name, str) and self._registry.has(name):
            spec = self._registry.get(name)
            reasons.append(self._check_arguments(proposal, spec))
            reasons.append(self._check_service(proposal, spec, ticket))
            reasons.append(self._check_remedy_cited(proposal, spec))
            reasons.append(self._check_citations_retrieved(proposal, spec, retrieved))
            if self._case_service is not None and not any(reasons):
                reasons.append(argument_problem(self._case_service, spec, proposal.arguments))
                if spec.effect is ActionEffect.REVERSIBLE_CHANGE:
                    reasons.append(self._check_remedy_evidence(proposal, ticket, spec, observations))
                    if not any(reasons):
                        reasons.append(self._check_deployment(proposal, observations))
        failed = tuple(reason for reason in reasons if reason is not None)
        return ValidationResult(ok=not failed, reasons=failed)

    @staticmethod
    def _check_conclusion(proposal: Proposal) -> str | None:
        if not isinstance(proposal.kind, ProposalKind):
            return "unknown proposal kind"
        if proposal.kind is ProposalKind.ESCALATE and not isinstance(proposal.escalate_to, SupportLevel):
            return "escalate proposals must name the level to escalate to"
        if proposal.kind is not ProposalKind.ESCALATE and proposal.escalate_to is not None:
            return "only escalation proposals may name an escalation level"
        if proposal.kind is not ProposalKind.TOOL_CALL and (proposal.tool_name or proposal.arguments):
            return "conclusions and escalations cannot include a tool call"
        return None

    def _check_tool_allowed(self, proposal: Proposal) -> str | None:
        if proposal.kind is not ProposalKind.TOOL_CALL:
            return None
        name = proposal.tool_name
        if not isinstance(name, str) or not name:
            return "tool call proposals must name a tool"
        if not self._registry.has(name):
            return f"tool '{name}' is not registered"
        if name not in self._allowed_tools:
            return f"tool '{name}' is not in the allowlist"
        return None

    @staticmethod
    def _check_arguments(proposal: Proposal, spec: ToolSpec) -> str | None:
        if not all(isinstance(key, str) for key in proposal.arguments):
            return "argument names must be strings"
        given = frozenset(proposal.arguments)
        missing = sorted(frozenset(spec.required_args) - given)
        unexpected = sorted(given - spec.all_args)
        problems = []
        if missing:
            problems.append(f"missing required argument(s): {', '.join(missing)}")
        if unexpected:
            problems.append(f"unexpected argument(s): {', '.join(unexpected)}")
        return "; ".join(problems) or None

    @staticmethod
    def _check_service(proposal: Proposal, spec: ToolSpec, ticket: Ticket) -> str | None:
        if SERVICE_ARG not in spec.all_args or SERVICE_ARG not in proposal.arguments:
            return None
        service = proposal.arguments[SERVICE_ARG]
        if service == ticket.service:
            return None
        return f"service '{service}' does not match the ticket's service '{ticket.service}'"

    @staticmethod
    def _check_remedy_cited(proposal: Proposal, spec: ToolSpec) -> str | None:
        if spec.is_remedy and not proposal.citations:
            return f"remedy '{spec.name}' must cite at least one retrieved runbook section"
        return None

    @staticmethod
    def _check_citations_retrieved(
        proposal: Proposal, spec: ToolSpec, retrieved: Sequence[Citation]
    ) -> str | None:
        """Remedy citations must point at retrieved sections; reads may cite freely."""
        if not spec.is_remedy:
            return None
        unknown = missing_citations(proposal.citations, retrieved)
        if not unknown:
            return None
        listing = ", ".join(format_citation(citation) for citation in unknown)
        return f"citation(s) not among retrieved sections: {listing}"

    @staticmethod
    def _check_remedy_evidence(
        proposal: Proposal, ticket: Ticket, spec: ToolSpec, observations: Sequence[ToolResult]
    ) -> str | None:
        """A retrieved overview or another action cannot substantiate a reversible change."""
        cited = {citation.key for citation in proposal.citations}
        for result in observations:
            if not result.ok or result.tool_name != "search_runbooks":
                continue
            for chunk in result.output.get("chunks", ()):
                if (chunk["doc_id"], chunk["section"]) not in cited:
                    continue
                if chunk.get("metadata", {}).get("service") != ticket.service:
                    continue
                remedy = parse_remedy(chunk)
                if remedy and remedy.action == spec.name and remedy.requires <= spec.min_level:
                    return None
        return f"cite a retrieved {ticket.service} remedy for {spec.name} within the catalog policy"

    @staticmethod
    def _check_deployment(proposal: Proposal, observations: Sequence[ToolResult]) -> str | None:
        """The simulator keys effects by action, so reject a no-op before approval."""
        name = proposal.tool_name
        if name not in ("scale_service", "rollback_deploy"):
            return None
        for result in reversed(observations):
            if not result.ok:
                continue
            if result.tool_name == name:
                break  # A previous change to this field invalidated the old observation.
            if result.tool_name != "get_deployment":
                continue
            deployment = result.output
            if deployment.get("service") != proposal.arguments["service"]:
                break
            if name == "scale_service":
                current = deployment.get("replicas")
                if type(current) is not int or proposal.arguments["replicas"] <= current:
                    return "scale-out requires more than the current number of replicas"
            else:
                version = proposal.arguments["target_version"]
                if version != deployment.get("previous_version") or version == deployment.get("version"):
                    return "rollback requires the previous deployed version"
            return None
        return f"read the current deployment before {name}"
