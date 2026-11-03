"""Unit tests for ``incident_copilot.tools.runbooks``: RunbookLibrary over the real corpus."""
from __future__ import annotations

import unittest
from pathlib import Path

import incident_copilot
from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel
from incident_copilot.retrieval.chunking import load_directory
from incident_copilot.retrieval.index import BM25Index
from incident_copilot.tools.registry import ToolRegistry
from incident_copilot.tools.runbooks import SEARCH_RUNBOOKS_SPEC, RunbookLibrary, make_search_runbooks_tool

RUNBOOK_DIR = Path(incident_copilot.__file__).parent / "data" / "runbooks"
SERVICE = "payments-api"
QUERY = "OutOfMemoryError restart"
CITATION_KEYS = {"doc_id", "section", "chunk_id", "score"}
CHUNK_KEYS = CITATION_KEYS | {"text", "metadata"}


def _index():
    index = BM25Index()
    index.add(load_directory(RUNBOOK_DIR))
    return index


def _library():
    return RunbookLibrary(_index())


class RunbookLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = _library()

    def test_search_returns_citations_and_chunks_of_equal_length_at_most_top_k(self):
        out = self.library.search(SERVICE, QUERY, top_k=3)
        self.assertEqual(set(out), {"citations", "chunks"})
        self.assertIsInstance(out["citations"], list)
        self.assertIsInstance(out["chunks"], list)
        self.assertEqual(len(out["citations"]), len(out["chunks"]))
        self.assertLessEqual(len(out["citations"]), 3)
        self.assertGreater(len(out["citations"]), 0)

    def test_each_citation_has_the_four_fields(self):
        for citation in self.library.search(SERVICE, QUERY, top_k=3)["citations"]:
            self.assertEqual(set(citation), CITATION_KEYS)
            self.assertIsInstance(citation["doc_id"], str)
            self.assertIsInstance(citation["section"], str)
            self.assertIsInstance(citation["chunk_id"], str)
            self.assertIsInstance(citation["score"], float)

    def test_each_chunk_adds_text_and_metadata(self):
        out = self.library.search(SERVICE, QUERY, top_k=3)
        for citation, chunk in zip(out["citations"], out["chunks"]):
            self.assertEqual(set(chunk), CHUNK_KEYS)
            self.assertIsInstance(chunk["text"], str)
            self.assertIsInstance(chunk["metadata"], dict)
            self.assertEqual({key: chunk[key] for key in CITATION_KEYS}, citation)

    def test_first_citation_is_the_payments_restart_remedy(self):
        out = self.library.search(SERVICE, QUERY, top_k=3)
        first = out["citations"][0]
        self.assertEqual(first["doc_id"], "RB-PAY-001")
        self.assertEqual(first["section"], "Remedy: Restart the service")
        self.assertEqual(first["chunk_id"], "RB-PAY-001#remedy-restart-the-service")
        self.assertGreater(first["score"], out["citations"][1]["score"])
        chunk = out["chunks"][0]
        self.assertIn("Action: restart_service", chunk["text"])
        self.assertEqual(chunk["metadata"]["service"], SERVICE)
        self.assertEqual(chunk["metadata"]["runbook"], "RB-PAY-001")

    def test_scores_are_descending_and_rounded(self):
        scores = [c["score"] for c in self.library.search(SERVICE, QUERY, top_k=5)["citations"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        for score in scores:
            self.assertEqual(score, round(score, 4))

    def test_service_filter_keeps_only_that_service_or_any(self):
        out = self.library.search(SERVICE, QUERY, top_k=50)
        services = {chunk["metadata"].get("service") for chunk in out["chunks"]}
        self.assertEqual(services, {SERVICE, "any"})
        self.assertNotIn("RB-AUTH-001", {c["doc_id"] for c in out["citations"]})

    def test_service_filter_changes_the_top_hit(self):
        out = self.library.search("auth-service", QUERY, top_k=5)
        self.assertEqual(out["citations"][0]["doc_id"], "RB-AUTH-001")
        services = {chunk["metadata"].get("service") for chunk in out["chunks"]}
        self.assertEqual(services, {"auth-service", "any"})

    def test_query_without_matches_returns_empty_lists(self):
        self.assertEqual(self.library.search(SERVICE, "zzzz qqqq", top_k=3), {"citations": [], "chunks": []})
        self.assertEqual(self.library.search(SERVICE, "", top_k=3), {"citations": [], "chunks": []})

    def test_default_top_k_is_five(self):
        self.assertEqual(len(self.library.search(SERVICE, "error rate restart rollback")["citations"]), 5)

    def test_invalid_top_k_raises_tool_error(self):
        for top_k in (0, -1, 2.0, "3", True):
            with self.assertRaises(ToolError):
                self.library.search(SERVICE, QUERY, top_k=top_k)

    def test_omitted_top_k_uses_the_configured_default(self):
        library = RunbookLibrary(_index(), default_top_k=2)
        self.assertEqual(len(library.search(SERVICE, QUERY)["citations"]), 2)
        self.assertEqual(len(library.search(SERVICE, QUERY, top_k=None)["citations"]), 2)

    def test_metadata_is_a_copy(self):
        first = self.library.search(SERVICE, QUERY, top_k=1)["chunks"][0]
        first["metadata"]["service"] = "tampered"
        second = self.library.search(SERVICE, QUERY, top_k=1)["chunks"][0]
        self.assertEqual(second["metadata"]["service"], SERVICE)

    def test_spec_matches_the_catalogue(self):
        spec = SEARCH_RUNBOOKS_SPEC
        self.assertEqual(spec.name, "search_runbooks")
        self.assertIs(spec.effect, ActionEffect.READ)
        self.assertIs(spec.min_level, SupportLevel.L1)
        self.assertEqual(spec.required_args, ("service", "query"))
        self.assertEqual(spec.optional_args, ("top_k",))
        self.assertEqual(spec.cost, 0.004)
        self.assertEqual(spec.latency_ms, 80)
        self.assertFalse(spec.is_remedy)

    def test_handler_registers_and_invokes_through_registry(self):
        spec, handler = make_search_runbooks_tool(self.library)
        self.assertIs(spec, SEARCH_RUNBOOKS_SPEC)
        registry = ToolRegistry()
        registry.register(spec, handler)
        result = registry.invoke("search_runbooks", {"service": SERVICE, "query": QUERY, "top_k": 3})
        self.assertTrue(result.ok)
        self.assertEqual(result.output, self.library.search(SERVICE, QUERY, top_k=3))
        self.assertEqual(set(result.output), {"citations", "chunks"})
        self.assertEqual(result.output["citations"][0]["doc_id"], "RB-PAY-001")
        self.assertEqual((result.cost, result.latency_ms), (0.004, 80))
        failed = registry.invoke("search_runbooks", {"service": SERVICE, "query": QUERY, "top_k": 0})
        self.assertFalse(failed.ok)
        self.assertEqual(failed.error, "top_k must be an integer >= 1")


if __name__ == "__main__":
    unittest.main()
