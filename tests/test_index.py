"""Unit tests for ``incident_copilot.retrieval.index``.

Covers the tokenizer, BM25 statistics and ranking invariants on tiny
in-memory chunks, and the service filter on the real runbook corpus.
"""
from __future__ import annotations

import math
import unittest

from incident_copilot.ops.config import DEFAULT_RUNBOOK_DIR
from incident_copilot.retrieval.chunking import Chunk, load_directory
from incident_copilot.retrieval.index import BM25Index, ScoredChunk, tokenize


def _chunk(chunk_id: str, text: str, service: str | None = None) -> Chunk:
    doc_id, _, section = chunk_id.partition("#")
    metadata = {"service": service} if service is not None else {}
    return Chunk(chunk_id, doc_id, section, text, "markdown", metadata)


def _index(*chunks: Chunk) -> BM25Index:
    index = BM25Index()
    index.add(chunks)
    return index


def _ids(results: list[ScoredChunk]) -> list[str]:
    return [scored.chunk.chunk_id for scored in results]


class TokenizeTests(unittest.TestCase):
    def test_lowercases_splits_on_punctuation_and_drops_noise(self) -> None:
        self.assertEqual(tokenize("Restart the API-gateway, now!"), ["restart", "api", "gateway", "now"])

    def test_single_character_and_stopword_tokens_are_dropped(self) -> None:
        self.assertEqual(tokenize("a b c the and of"), [])
        self.assertEqual(tokenize(""), [])


class BM25IndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.index = _index(
            _chunk("A#restart", "restart pods now", service="payments-api"),
            _chunk("B#scale", "scale replicas up", service="fx-gateway"),
            _chunk("C#policy", "approval policy for every service", service="any"),
        )

    def test_idf_matches_formula_for_term_in_one_of_three_docs(self) -> None:
        self.assertAlmostEqual(self.index.idf("restart"), math.log((3 - 1 + 0.5) / (1 + 0.5) + 1), places=9)

    def test_idf_for_unseen_term_matches_formula(self) -> None:
        self.assertAlmostEqual(self.index.idf("zebra"), math.log((3 - 0 + 0.5) / (0 + 0.5) + 1), places=9)

    def test_term_mentioned_twice_outranks_single_mention_at_same_length(self) -> None:
        index = _index(_chunk("D#once", "restart pods now"), _chunk("D#twice", "restart restart pods"))
        results = index.search("restart")
        self.assertEqual(_ids(results), ["D#twice", "D#once"])
        self.assertGreater(results[0].score, results[1].score)

    def test_shorter_chunk_with_same_term_frequency_outranks_longer(self) -> None:
        index = _index(
            _chunk("D#long", "restart pods carefully during business hours only"),
            _chunk("D#short", "restart pods"),
        )
        results = index.search("restart")
        self.assertEqual(_ids(results), ["D#short", "D#long"])
        self.assertGreater(results[0].score, results[1].score)

    def test_search_returns_at_most_top_k(self) -> None:
        self.assertEqual(len(self.index.search("restart scale approval", top_k=2)), 2)
        self.assertEqual(len(self.index.search("restart scale approval", top_k=10)), 3)

    def test_empty_query_returns_nothing(self) -> None:
        self.assertEqual(self.index.search(""), [])

    def test_stopword_only_query_returns_nothing(self) -> None:
        self.assertEqual(self.index.search("the and of a"), [])

    def test_chunks_without_any_query_term_are_excluded(self) -> None:
        self.assertEqual(_ids(self.index.search("restart")), ["A#restart"])
        self.assertEqual(self.index.search("zebra"), [])

    def test_ties_are_ordered_by_chunk_id(self) -> None:
        index = _index(_chunk("Z#x", "restart pods"), _chunk("A#x", "restart pods"), _chunk("M#x", "restart pods"))
        results = index.search("restart")
        self.assertEqual(_ids(results), ["A#x", "M#x", "Z#x"])
        self.assertEqual(len({scored.score for scored in results}), 1)

    def test_service_filter_keeps_service_and_any_chunks_only(self) -> None:
        results = self.index.search("restart scale approval", service="payments-api")
        self.assertEqual(sorted(_ids(results)), ["A#restart", "C#policy"])

    def test_service_none_keeps_everything(self) -> None:
        results = self.index.search("restart scale approval", service=None)
        self.assertEqual(sorted(_ids(results)), ["A#restart", "B#scale", "C#policy"])

    def test_duplicate_chunk_id_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.index.add([_chunk("A#restart", "another text")])

    def test_len_counts_chunks(self) -> None:
        self.assertEqual(len(self.index), 3)
        self.assertEqual(len(BM25Index()), 0)

    def test_chunk_returns_indexed_chunk_and_key_error_for_unknown(self) -> None:
        self.assertEqual(self.index.chunk("B#scale").text, "scale replicas up")
        with self.assertRaises(KeyError):
            self.index.chunk("nope#missing")

    def test_add_twice_refreshes_statistics(self) -> None:
        index = _index(_chunk("D#one", "restart pods"))
        before = index.idf("restart")
        self.assertAlmostEqual(before, math.log((1 - 1 + 0.5) / (1 + 0.5) + 1), places=9)
        index.add([_chunk("D#two", "scale replicas"), _chunk("D#three", "roll back release")])
        self.assertEqual(len(index), 3)
        self.assertAlmostEqual(index.idf("restart"), math.log((3 - 1 + 0.5) / (1 + 0.5) + 1), places=9)
        self.assertNotAlmostEqual(before, index.idf("restart"), places=9)


class CorpusSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.index = BM25Index()
        cls.index.add(load_directory(DEFAULT_RUNBOOK_DIR))

    def test_oom_restart_query_puts_payments_restart_remedy_first(self) -> None:
        results = self.index.search("OutOfMemoryError restart", service="payments-api")
        self.assertEqual(results[0].chunk.chunk_id, "RB-PAY-001#remedy-restart-the-service")

    def test_ledger_db_query_includes_catalog_row(self) -> None:
        results = self.index.search("ledger-db", service="ledger-db")
        self.assertIn("service_catalog#ledger-db", _ids(results))

    def test_fx_gateway_filter_never_returns_payments_api_chunks(self) -> None:
        for query in ("restart escalate approval", "error rate latency OutOfMemoryError", "payments-api"):
            results = self.index.search(query, top_k=100, service="fx-gateway")
            services = {scored.chunk.metadata.get("service") for scored in results}
            self.assertNotIn("payments-api", services, query)
            self.assertTrue(services <= {"fx-gateway", "any"}, services)

    def test_general_runbook_chunks_appear_under_service_filter(self) -> None:
        results = self.index.search("restart escalate approval", top_k=10, service="fx-gateway")
        general = [scored for scored in results if scored.chunk.doc_id == "RB-GEN-001"]
        self.assertTrue(general)
        self.assertEqual(general[0].chunk.metadata["service"], "any")


if __name__ == "__main__":
    unittest.main()
