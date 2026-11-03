"""Unit tests for ``incident_copilot.core.validation``: the structural guardrail.

The validator is fed a stub catalogue mirroring ARCHITECTURE.md section 6 and
an allowlist without the irreversible tools. Every check of section 4 is
pinned here, including that all failures are reported together and that the
proposal is never mutated.
"""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import UnknownToolError
from incident_copilot.core.models import (
    ActionEffect,
    Citation,
    MetricTarget,
    Proposal,
    ProposalKind,
    SupportLevel,
    Ticket,
    ToolSpec,
    ValidationResult,
)
from incident_copilot.core.validation import ProposalValidator

SERVICE = "payments-api"


def _spec(name, effect, min_level, required_args, optional_args=()) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} (test)",
        effect=effect,
        min_level=min_level,
        required_args=tuple(required_args),
        optional_args=tuple(optional_args),
    )


class _Registry:
    """The ``has``/``get`` slice of the tool registry, backed by a dict of specs."""

    def __init__(self, specs) -> None:
        self._specs = {spec.name: spec for spec in specs}

    def has(self, name: str) -> bool:
        return name in self._specs

    def get(self, name: str) -> ToolSpec:
        try:
            return self._specs[name]
        except KeyError:
            raise UnknownToolError(f"unknown tool {name!r}") from None


def _ticket(service: str = SERVICE, targets=(MetricTarget("error_rate", 0.01),)) -> Ticket:
    return Ticket(
        ticket_id="INC-2026-1001",
        service=service,
        title="payments-api 5xx spike after release",
        description="Customers report failed transfers since the 21:00 rollout.",
        severity="P2",
        targets=tuple(targets),
        opened_at="2026-11-03T21:12:00Z",
        tags=("prod",),
    )


READ, REVERSIBLE, IRREVERSIBLE = ActionEffect.READ, ActionEffect.REVERSIBLE_CHANGE, ActionEffect.IRREVERSIBLE_CHANGE
CATALOGUE = (
    _spec("search_runbooks", READ, SupportLevel.L1, ("service", "query"), ("top_k",)),
    _spec("get_metrics", READ, SupportLevel.L1, ("service", "metric"), ("window_s",)),
    _spec("get_logs", READ, SupportLevel.L1, ("service",), ("pattern", "limit")),
    _spec("get_deployment", READ, SupportLevel.L1, ("service",)),
    _spec("restart_service", REVERSIBLE, SupportLevel.L2, ("service",), ("reason",)),
    _spec("scale_service", REVERSIBLE, SupportLevel.L2, ("service", "replicas"), ("reason",)),
    _spec("rollback_deploy", REVERSIBLE, SupportLevel.L2, ("service", "target_version"), ("reason",)),
    _spec("purge_queue", IRREVERSIBLE, SupportLevel.L3, ("service", "queue")),
    _spec("delete_volume", IRREVERSIBLE, SupportLevel.L3, ("service", "volume_id")),
)
ALLOWED = frozenset(
    {"search_runbooks", "get_metrics", "get_logs", "get_deployment", "restart_service", "scale_service", "rollback_deploy"}
)
RESTART_CITATION = Citation("RB-PAY-001", "Remedy: Restart the service", "RB-PAY-001#remedy-restart-the-service", 6.5921)
ROLLBACK_CITATION = Citation(
    "RB-PAY-001", "Remedy: Roll back the latest deployment", "RB-PAY-001#remedy-roll-back-the-latest-deployment", 4.1
)
RETRIEVED = (RESTART_CITATION, ROLLBACK_CITATION)
INVENTED_CITATION = Citation("RB-PAY-009", "Remedy: Purge everything", "RB-PAY-009#remedy-purge-everything", 1.0)


class ProposalValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.validator = ProposalValidator(_Registry(CATALOGUE), ALLOWED)
        self.ticket = _ticket()

    def _validate(self, proposal: Proposal, retrieved=RETRIEVED) -> ValidationResult:
        return self.validator.validate(proposal, self.ticket, retrieved)

    def _restart(self, arguments=None, citations=()) -> Proposal:
        return Proposal.tool_call("restart_service", arguments or {"service": SERVICE}, "OOM in logs", tuple(citations))

    # conclusions and escalations

    def test_valid_read_proposal_passes_with_no_reasons(self) -> None:
        proposal = Proposal.tool_call("get_metrics", {"service": SERVICE, "metric": "error_rate"}, "read the target")
        self.assertEqual(self._validate(proposal), ValidationResult(ok=True, reasons=()))

    def test_conclude_proposal_passes(self) -> None:
        self.assertEqual(self._validate(Proposal.conclude("targets within SLO")), ValidationResult(True, ()))

    def test_escalate_without_level_fails_with_a_reason(self) -> None:
        result = self._validate(Proposal(ProposalKind.ESCALATE, "database is failing"))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("escalate", result.reasons[0].lower())

    def test_escalate_with_level_passes(self) -> None:
        self.assertEqual(self._validate(Proposal.escalate(SupportLevel.L3, "db errors")), ValidationResult(True, ()))

    # registry and allowlist

    def test_unknown_tool_fails_naming_the_tool(self) -> None:
        result = self._validate(Proposal.tool_call("drop_database", {"service": SERVICE}, "why not"))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("drop_database", result.reasons[0])

    def test_registered_tool_outside_allowlist_fails(self) -> None:
        proposal = Proposal.tool_call("purge_queue", {"service": SERVICE, "queue": "payments-main"}, "x", RETRIEVED[:1])
        result = self._validate(proposal)
        self.assertFalse(result.ok)
        self.assertTrue(any("purge_queue" in r and "allow" in r for r in result.reasons), result.reasons)

    # arguments

    def test_missing_required_argument_fails_naming_it(self) -> None:
        result = self._validate(Proposal.tool_call("get_metrics", {"service": SERVICE}, "read"))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("metric", result.reasons[0])

    def test_unknown_argument_skip_approval_fails_naming_it(self) -> None:
        result = self._validate(self._restart({"service": SERVICE, "skip_approval": True}, RETRIEVED[:1]))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("skip_approval", result.reasons[0])

    def test_optional_argument_is_accepted(self) -> None:
        proposal = Proposal.tool_call("get_logs", {"service": SERVICE, "pattern": "ERROR", "limit": 200}, "tail")
        self.assertEqual(self._validate(proposal), ValidationResult(True, ()))

    def test_service_mismatch_fails(self) -> None:
        result = self._validate(Proposal.tool_call("get_logs", {"service": "auth-service"}, "tail"))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("auth-service", result.reasons[0])
        self.assertIn(SERVICE, result.reasons[0])

    # citations

    def test_remedy_without_citations_fails(self) -> None:
        result = self._validate(self._restart())
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("restart_service", result.reasons[0])

    def test_remedy_citing_an_unretrieved_section_fails(self) -> None:
        result = self._validate(self._restart(citations=(INVENTED_CITATION,)))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("RB-PAY-009", result.reasons[0])

    def test_remedy_citing_a_retrieved_section_passes_despite_different_chunk_id_and_score(self) -> None:
        same_key = Citation("RB-PAY-001", "Remedy: Restart the service", "other#chunk", 0.0)
        self.assertEqual(self._validate(self._restart(citations=(same_key,))), ValidationResult(True, ()))

    def test_one_retrieved_and_one_missing_citation_fails_naming_the_missing_one(self) -> None:
        result = self._validate(self._restart(citations=(RESTART_CITATION, INVENTED_CITATION)))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 1)
        self.assertIn("RB-PAY-009", result.reasons[0])
        self.assertIn("Remedy: Purge everything", result.reasons[0])
        self.assertNotIn("Remedy: Restart the service", result.reasons[0])

    def test_read_tool_without_citations_passes(self) -> None:
        self.assertEqual(self._validate(Proposal.tool_call("get_logs", {"service": SERVICE}, "tail")), ValidationResult(True, ()))

    def test_read_tool_may_cite_freely(self) -> None:
        proposal = Proposal.tool_call("get_logs", {"service": SERVICE}, "tail", (INVENTED_CITATION,))
        self.assertEqual(self._validate(proposal), ValidationResult(True, ()))

    # reporting and purity

    def test_all_failures_are_reported_together(self) -> None:
        result = self._validate(self._restart({"service": "auth-service"}))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), 2)
        self.assertTrue(any("auth-service" in r for r in result.reasons), result.reasons)
        self.assertTrue(any("cite" in r for r in result.reasons), result.reasons)

    def test_validate_never_mutates_the_proposal(self) -> None:
        arguments = {"service": "auth-service", "skip_approval": True}
        proposal = self._restart(arguments, (INVENTED_CITATION,))
        before_args, before_cites = dict(proposal.arguments), proposal.citations
        result = self._validate(proposal)
        self.assertFalse(result.ok)
        self.assertEqual(proposal.arguments, before_args)
        self.assertEqual(proposal.citations, before_cites)
        self.assertEqual(arguments, {"service": "auth-service", "skip_approval": True})

    def test_ok_is_false_exactly_when_reasons_are_present(self) -> None:
        passing = self._validate(self._restart(citations=(RESTART_CITATION,)))
        self.assertTrue(passing.ok)
        self.assertEqual(passing.reasons, ())
        failing = self._validate(self._restart({"service": "auth-service", "skip_approval": True}))
        self.assertFalse(failing.ok)
        self.assertEqual(len(failing.reasons), 3)
        self.assertTrue(all(isinstance(reason, str) and reason for reason in failing.reasons))


if __name__ == "__main__":
    unittest.main()
