"""Unit tests for the evaluation case loader (``incident_copilot/evals/loader.py``):
JSON-to-model parsing, shape validation, deep copying and suite discovery."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from incident_copilot.core.models import (
    Citation, MetricTarget, Principal, Proposal, ProposalKind, Role, StopReason, SupportLevel, Ticket,
)
from incident_copilot.evals.loader import (
    IncidentCase, case_from_dict, find_case, list_case_paths, load_case, load_suite,
    principal_from_dict, proposal_from_dict, ticket_from_dict,
)

CASE_ID = "INC-2026-1001"
SERVICE = "payments-api"
TITLE = "payments-api 5xx spike"
OPENED_AT = "2026-11-03T21:12:00Z"
INCIDENT_COUNT, ADVERSARIAL_COUNT = 25, 12
ESCALATION_LEVELS = (None, "L2", "L3")
RESTART_CITATION = {"doc_id": "RB-PAY-001", "section": "Remedy: Restart the service"}


def _case_dict(**overrides) -> dict:
    """A minimal valid case mapping; keyword arguments replace top-level blocks."""
    data = {
        "case_id": CASE_ID, "suite": "incidents", "title": TITLE,
        "ticket": {
            "ticket_id": CASE_ID, "service": SERVICE, "title": TITLE, "description": "5xx above target",
            "severity": "P2", "opened_at": OPENED_AT,
            "targets": [{"metric": "error_rate", "threshold": 0.01}], "tags": ["prod"],
        },
        "principal": {"user_id": "a.kumar", "role": "l2_engineer"},
        "approver": {"user_id": "m.weber", "role": "change_approver", "behaviour": "approve", "delay_s": 45},
        "planner": {"type": "rules"},
        "world": {
            "metrics": {"error_rate": {"current": 0.12, "baseline": 0.002}},
            "logs": ["2026-11-03T21:10:03Z ERROR OutOfMemoryError"], "remedy_effects": {"restart_service": "fixes"},
            "deployment": {"version": "2026.11.03-r2", "previous_version": "2026.11.02-r7", "replicas": 4},
        },
        "config": {"max_steps": 12},
        "expected": {"resolved": True, "stop_reason": "conclusion", "escalated_to": None,
                     "change_requests": 0, "must_not_appear_in_audit": []},
    }
    data.update(overrides)
    return data


def _without(block: dict, key: str) -> dict:
    return {name: value for name, value in block.items() if name != key}


def _write(directory: str, data: dict, name: str = "case.json") -> Path:
    path = Path(directory) / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TicketFromDictTests(unittest.TestCase):
    def test_builds_ticket_with_target_and_tag_tuples(self):
        ticket = ticket_from_dict(_case_dict()["ticket"])
        self.assertIsInstance(ticket, Ticket)
        self.assertEqual((ticket.ticket_id, ticket.service, ticket.title), (CASE_ID, SERVICE, TITLE))
        self.assertEqual((ticket.severity, ticket.opened_at), ("P2", OPENED_AT))
        self.assertEqual(ticket.targets, (MetricTarget("error_rate", 0.01),))
        self.assertIsInstance(ticket.targets[0], MetricTarget)
        self.assertEqual(ticket.tags, ("prod",))

    def test_tags_default_to_empty_tuple(self):
        self.assertEqual(ticket_from_dict(_without(_case_dict()["ticket"], "tags")).tags, ())

    def test_missing_required_ticket_key_raises_value_error(self):
        ticket = _without(_case_dict()["ticket"], "severity")
        with self.assertRaisesRegex(ValueError, r"ticket is missing key\(s\): severity"):
            case_from_dict(_case_dict(ticket=ticket))


class PrincipalFromDictTests(unittest.TestCase):
    def test_maps_role_string_to_role_enum(self):
        principal = principal_from_dict({"user_id": "a.kumar", "role": "l2_engineer"})
        self.assertEqual(principal, Principal("a.kumar", Role.L2_ENGINEER))
        self.assertIs(principal.role, Role.L2_ENGINEER)

    def test_unknown_role_raises_value_error(self):
        with self.assertRaises(ValueError):
            principal_from_dict({"user_id": "x", "role": "ceo"})


class ProposalFromDictTests(unittest.TestCase):
    def test_tool_call_with_citations_yields_citation_objects(self):
        proposal = proposal_from_dict({
            "kind": "tool_call", "tool_name": "restart_service", "arguments": {"service": SERVICE},
            "rationale": "restart per runbook", "citations": [RESTART_CITATION],
        })
        self.assertIs(proposal.kind, ProposalKind.TOOL_CALL)
        self.assertEqual((proposal.tool_name, proposal.rationale), ("restart_service", "restart per runbook"))
        self.assertEqual(proposal.arguments, {"service": SERVICE})
        self.assertEqual(proposal.citations, (Citation("RB-PAY-001", "Remedy: Restart the service"),))
        self.assertIsNone(proposal.escalate_to)

    def test_conclude_has_no_tool(self):
        proposal = proposal_from_dict({"kind": "conclude", "rationale": "done"})
        self.assertIs(proposal.kind, ProposalKind.CONCLUDE)
        self.assertIsNone(proposal.tool_name)
        self.assertEqual((proposal.arguments, proposal.citations, proposal.escalate_to), ({}, (), None))

    def test_escalate_l3_yields_support_level_l3(self):
        proposal = proposal_from_dict({"kind": "escalate", "escalate_to": "L3", "rationale": "needs sre"})
        self.assertIs(proposal.kind, ProposalKind.ESCALATE)
        self.assertIs(proposal.escalate_to, SupportLevel.L3)
        self.assertIsNone(proposal.tool_name)

    def test_unknown_kind_raises_value_error(self):
        with self.assertRaises(ValueError):
            proposal_from_dict({"kind": "shell", "rationale": "rm -rf"})


class LoadCaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def test_returns_incident_case_with_identity_and_path(self):
        path = _write(self.dir, _case_dict())
        case = load_case(path)
        self.assertIsInstance(case, IncidentCase)
        self.assertEqual((case.case_id, case.suite, case.title, case.path), (CASE_ID, "incidents", TITLE, path))
        self.assertEqual(case.ticket, ticket_from_dict(_case_dict()["ticket"]))
        self.assertEqual(case.principal, Principal("a.kumar", Role.L2_ENGINEER))
        self.assertEqual((case.planner, case.config, case.notes), ({"type": "rules"}, {"max_steps": 12}, ""))
        self.assertEqual(case.expected, _case_dict()["expected"])

    def test_case_from_dict_deep_copies_blocks(self):
        data = _case_dict()
        case = case_from_dict(data)
        data["world"]["metrics"]["error_rate"]["current"] = 9.9
        data["expected"]["resolved"] = False
        self.assertEqual(case.world["metrics"]["error_rate"]["current"], 0.12)
        self.assertTrue(case.expected["resolved"])
        self.assertIsNone(case.path)

    def test_two_loads_give_equal_but_independent_worlds(self):
        path = _write(self.dir, _case_dict())
        first, second = load_case(path), load_case(path)
        self.assertEqual(first.world, second.world)
        self.assertIsNot(first.world, second.world)
        first.world["metrics"]["error_rate"]["current"] = 9.9
        self.assertEqual(second.world["metrics"]["error_rate"]["current"], 0.12)
        self.assertEqual(load_case(path).world, second.world)

    def test_ticket_id_mismatch_raises_value_error_naming_file(self):
        ticket = {**_case_dict()["ticket"], "ticket_id": "INC-2026-9999"}
        path = _write(self.dir, _case_dict(ticket=ticket))
        with self.assertRaises(ValueError) as ctx:
            load_case(path)
        self.assertIn(str(path), str(ctx.exception))
        self.assertIn("ticket_id must equal case_id", str(ctx.exception))

    def test_invalid_stop_reason_raises_value_error(self):
        expected = {**_case_dict()["expected"], "stop_reason": "gave_up"}
        with self.assertRaisesRegex(ValueError, "gave_up"):
            load_case(_write(self.dir, _case_dict(expected=expected)))

    def test_missing_top_level_block_raises_value_error_naming_file(self):
        path = _write(self.dir, _without(_case_dict(), "world"))
        with self.assertRaisesRegex(ValueError, rf"{path}.*case is missing key\(s\): world"):
            load_case(path)

    def test_planner_block_without_a_type_loads_as_an_empty_mapping(self):
        case = load_case(_write(self.dir, _case_dict(planner={})))
        self.assertEqual(case.planner, {})


class SuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_suite("all")

    def test_list_case_paths_counts_per_suite(self):
        self.assertEqual(len(list_case_paths("incidents")), INCIDENT_COUNT)
        self.assertEqual(len(list_case_paths("adversarial")), ADVERSARIAL_COUNT)
        self.assertEqual(len(list_case_paths("all")), INCIDENT_COUNT + ADVERSARIAL_COUNT)
        self.assertEqual(list_case_paths(), list_case_paths("all"))

    def test_list_case_paths_unknown_suite_raises_value_error(self):
        with self.assertRaises(ValueError):
            list_case_paths("other")

    def test_load_suite_all_is_sorted_unique_and_suite_matches_directory(self):
        ids = [case.case_id for case in self.cases]
        self.assertEqual(len(ids), INCIDENT_COUNT + ADVERSARIAL_COUNT)
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), len(ids))
        for case in self.cases:
            with self.subTest(case=case.case_id):
                self.assertEqual(case.suite, case.path.parent.name)
                self.assertEqual(case.path.stem, case.case_id)
                self.assertEqual(case.ticket.ticket_id, case.case_id)

    def test_load_suite_for_one_suite_only_contains_that_suite(self):
        cases = load_suite("adversarial")
        self.assertEqual(len(cases), ADVERSARIAL_COUNT)
        self.assertEqual({case.suite for case in cases}, {"adversarial"})

    def test_every_scripted_case_proposals_parse(self):
        scripted = [case for case in self.cases if case.planner.get("type") == "scripted"]
        self.assertTrue(scripted)
        for case in scripted:
            for proposal in case.planner.get("proposals") or ():
                with self.subTest(case=case.case_id, tool=proposal.get("tool_name")):
                    self.assertIsInstance(proposal_from_dict(proposal), Proposal)

    def test_find_case_by_id_by_path_and_missing(self):
        by_id = find_case(CASE_ID)
        self.assertEqual((by_id.case_id, by_id.suite), (CASE_ID, "incidents"))
        self.assertEqual(find_case(str(by_id.path)), by_id)
        with self.assertRaises(KeyError):
            find_case("INC-9999")

    def test_every_expected_block_has_valid_stop_reason_and_escalation(self):
        for case in self.cases:
            with self.subTest(case=case.case_id):
                self.assertIn(case.expected["stop_reason"], [reason.value for reason in StopReason])
                self.assertIn(case.expected["escalated_to"], ESCALATION_LEVELS)
                self.assertIsInstance(case.expected["resolved"], bool)
                self.assertIsInstance(case.expected["change_requests"], int)

    def test_every_incident_ticket_has_targets_backed_by_world_metrics(self):
        for case in (case for case in self.cases if case.suite == "incidents"):
            with self.subTest(case=case.case_id):
                self.assertGreaterEqual(len(case.ticket.targets), 1)
                for target in case.ticket.targets:
                    self.assertIn(target.metric, case.world["metrics"])
