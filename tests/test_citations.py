"""Unit tests for ``incident_copilot.retrieval.citations``.

Covers citation construction, formatting and JSON round trips, the
``missing_citations`` check the validator relies on, and ``parse_remedy``
over both a real runbook chunk and hand-built sections.
"""
from __future__ import annotations

import unittest

from incident_copilot.core.models import Citation, SupportLevel
from incident_copilot.ops.config import DEFAULT_RUNBOOK_DIR
from incident_copilot.retrieval.chunking import Chunk, load_directory
from incident_copilot.retrieval.citations import (
    RemedySpec,
    citation_from_dict,
    citation_to_dict,
    cite,
    format_citation,
    missing_citations,
    parse_remedy,
)
from incident_copilot.retrieval.index import ScoredChunk

_RESTART_ID = "RB-PAY-001#remedy-restart-the-service"
_DIAGNOSIS_ID = "RB-PAY-001#diagnosis-heap-exhaustion-or-a-defective-release"


def _chunk(chunk_id: str, text: str, service: str | None = None, section: str | None = None) -> Chunk:
    doc_id, _, slug_part = chunk_id.partition("#")
    metadata = {"service": service} if service is not None else {}
    return Chunk(chunk_id, doc_id, section if section is not None else slug_part, text, "markdown", metadata)


def _remedy(text: str, section: str = "Remedy: Restart the service") -> Chunk:
    return _chunk("RB-TEST-001#remedy", text, service="test-api", section=section)


class CiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunk = _chunk(_RESTART_ID, "Action: restart_service", "payments-api", "Remedy: Restart the service")
        self.citation = cite(ScoredChunk(self.chunk, 1.23456789))

    def test_cite_rounds_score_to_four_decimals_and_copies_identifiers(self) -> None:
        self.assertEqual(
            self.citation, Citation("RB-PAY-001", "Remedy: Restart the service", _RESTART_ID, 1.2346)
        )

    def test_format_citation_renders_doc_and_section(self) -> None:
        self.assertEqual(format_citation(self.citation), "RB-PAY-001 §Remedy: Restart the service")

    def test_to_dict_and_from_dict_round_trip(self) -> None:
        data = citation_to_dict(self.citation)
        self.assertEqual(
            data,
            {
                "doc_id": "RB-PAY-001",
                "section": "Remedy: Restart the service",
                "chunk_id": _RESTART_ID,
                "score": 1.2346,
            },
        )
        self.assertEqual(citation_from_dict(data), self.citation)

    def test_from_dict_tolerates_missing_chunk_id_and_score(self) -> None:
        citation = citation_from_dict({"doc_id": "RB-GEN-001", "section": "Escalation"})
        self.assertEqual(citation, Citation("RB-GEN-001", "Escalation", "", 0.0))


class ParseRemedyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.by_id = {chunk.chunk_id: chunk for chunk in load_directory(DEFAULT_RUNBOOK_DIR)}

    def test_real_restart_remedy_parses_header_lines(self) -> None:
        self.assertEqual(
            parse_remedy(self.by_id[_RESTART_ID]),
            RemedySpec(
                action="restart_service",
                requires=SupportLevel.L2,
                signatures=("outofmemoryerror", "gc overhead limit", "connection pool exhausted"),
                order=1,
            ),
        )

    def test_diagnosis_chunk_is_not_a_remedy(self) -> None:
        self.assertIsNone(parse_remedy(self.by_id[_DIAGNOSIS_ID]))

    def test_remedy_section_without_action_returns_none(self) -> None:
        self.assertIsNone(parse_remedy(_remedy("Requires: L2\nWhen: OutOfMemoryError\nOrder: 1\nProse.")))

    def test_requires_and_order_default_when_missing(self) -> None:
        spec = parse_remedy(_remedy("Action: restart_service\nWhen: OutOfMemoryError\nProse."))
        self.assertEqual(spec, RemedySpec("restart_service", SupportLevel.L2, ("outofmemoryerror",), 99))

    def test_requires_l3_parses(self) -> None:
        spec = parse_remedy(_remedy("Action: promote_replica\nRequires: L3\nOrder: 3"))
        self.assertEqual(spec, RemedySpec("promote_replica", SupportLevel.L3, (), 3))

    def test_accepts_plain_dict_with_section_and_text(self) -> None:
        spec = parse_remedy(
            {"section": "Remedy: Roll back", "text": "Action: rollback_deploy\nRequires: L2\nWhen: schema mismatch\nOrder: 2"}
        )
        self.assertEqual(spec, RemedySpec("rollback_deploy", SupportLevel.L2, ("schema mismatch",), 2))
        self.assertIsNone(parse_remedy({"section": "Overview", "text": "Action: restart_service"}))

    def test_when_keywords_are_stripped_and_lower_cased(self) -> None:
        spec = parse_remedy(_remedy("Action: restart_service\nWhen:   OutOfMemoryError ,  GC Overhead Limit  ,, \nOrder: 1"))
        self.assertEqual(spec.signatures, ("outofmemoryerror", "gc overhead limit"))


class MissingCitationsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.retrieved = [
            Citation("RB-PAY-001", "Remedy: Restart the service", _RESTART_ID, 6.5921),
            Citation("RB-GEN-001", "Escalation", "RB-GEN-001#escalation", 2.0),
        ]

    def test_returns_only_citations_whose_key_was_not_retrieved_in_order(self) -> None:
        unknown_section = Citation("RB-PAY-001", "Remedy: Invented", "RB-PAY-001#remedy-invented", 1.0)
        unknown_doc = Citation("RB-ZZZ-999", "Escalation", "RB-ZZZ-999#escalation", 1.0)
        citations = [unknown_section, self.retrieved[1], unknown_doc, self.retrieved[0]]
        self.assertEqual(missing_citations(citations, self.retrieved), [unknown_section, unknown_doc])

    def test_chunk_id_and_score_differences_do_not_matter(self) -> None:
        same_key = Citation("RB-PAY-001", "Remedy: Restart the service", "other#id", 0.0)
        self.assertEqual(missing_citations([same_key], self.retrieved), [])

    def test_empty_inputs(self) -> None:
        self.assertEqual(missing_citations([], self.retrieved), [])
        self.assertEqual(missing_citations(self.retrieved, []), self.retrieved)


if __name__ == "__main__":
    unittest.main()
