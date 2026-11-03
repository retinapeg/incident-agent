"""Proposal validation: the first guardrail in front of the risk gate.

The validator checks the shape of a proposal against the registry, the allowlist,
the ticket and what was actually retrieved. It never looks at who is asking (the
gate's job), never mutates the proposal, and reports every failed check.
"""
from __future__ import annotations

from typing import Protocol, Sequence

from incident_copilot.core.models import Citation, Proposal, ProposalKind, Ticket, ToolSpec, ValidationResult

SERVICE_ARG = "service"


class ToolCatalog(Protocol):
    """The slice of the tool registry the validator relies on."""

    def has(self, name: str) -> bool: ...

    def get(self, name: str) -> ToolSpec: ...


class ProposalValidator:
    """Runs every structural check and collects all the reasons that failed."""

    def __init__(self, registry: ToolCatalog, allowed_tools: frozenset[str]) -> None:
        self._registry = registry
        self._allowed_tools = frozenset(allowed_tools)

    def validate(self, proposal: Proposal, ticket: Ticket, retrieved: Sequence[Citation]) -> ValidationResult:
        """Validate one proposal against the ticket and the retrieved citations."""
        reasons = [self._check_conclusion(proposal), self._check_tool_allowed(proposal)]
        name = proposal.tool_name
        if proposal.kind is ProposalKind.TOOL_CALL and name and self._registry.has(name):
            spec = self._registry.get(name)
            retrieved_keys = frozenset(citation.key for citation in retrieved)
            reasons.append(self._check_arguments(proposal, spec))
            reasons.append(self._check_service(proposal, spec, ticket))
            reasons.append(self._check_remedy_cited(proposal, spec))
            reasons.append(self._check_citations_retrieved(proposal, spec, retrieved_keys))
        failed = tuple(reason for reason in reasons if reason is not None)
        return ValidationResult(ok=not failed, reasons=failed)

    @staticmethod
    def _check_conclusion(proposal: Proposal) -> str | None:
        if proposal.kind is ProposalKind.ESCALATE and proposal.escalate_to is None:
            return "escalate proposals must name the level to escalate to"
        return None

    def _check_tool_allowed(self, proposal: Proposal) -> str | None:
        if proposal.kind is not ProposalKind.TOOL_CALL:
            return None
        name = proposal.tool_name
        if not name:
            return "tool call proposals must name a tool"
        if not self._registry.has(name):
            return f"tool '{name}' is not registered"
        if name not in self._allowed_tools:
            return f"tool '{name}' is not in the allowlist"
        return None

    @staticmethod
    def _check_arguments(proposal: Proposal, spec: ToolSpec) -> str | None:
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
    def _check_citations_retrieved(proposal: Proposal, spec: ToolSpec,
                                   retrieved_keys: frozenset[tuple[str, str]]) -> str | None:
        """Remedy citations must point at retrieved sections; reads may cite freely."""
        if not spec.is_remedy:
            return None
        unknown = [citation for citation in proposal.citations if citation.key not in retrieved_keys]
        if not unknown:
            return None
        listing = ", ".join(f"{citation.doc_id} §{citation.section}" for citation in unknown)
        return f"citation(s) not among retrieved sections: {listing}"
