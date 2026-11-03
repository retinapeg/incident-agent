"""Unit tests for ``incident_copilot.retrieval.chunking``.

Covers front-matter parsing, section slugs, markdown and CSV chunking, the
suffix dispatch in ``load_text`` and ``load_directory`` over the real corpus.
"""
from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path

from incident_copilot.ops.config import DEFAULT_RUNBOOK_DIR
from incident_copilot.retrieval.chunking import (
    Chunk,
    chunk_csv,
    chunk_markdown,
    load_directory,
    load_text,
    parse_front_matter,
    slug,
)

_FRONT_MATTER = {"runbook": "RB-TEST-001", "service": "test-api", "owner": "test-sre"}
_BODY = """\
# Test API: elevated errors

## Overview
Prose about the service.

## Remedy: Restart the service
Action: restart_service
Requires: L2
Restart one pod at a time.
"""
_MARKDOWN = "---\nrunbook: RB-TEST-001\nservice: test-api\nowner: test-sre\n---\n" + _BODY
_PREAMBLE_MARKDOWN = "# Title\nIntro prose before any section.\n\n## Overview\nBody.\n"
_CSV = """\
service,tier,owner
payments-api,1,payments-sre
auth-service,1,identity-platform
fx-gateway,2,treasury-tech
"""


def _chunk(chunk_id: str, text: str, service: str | None = None) -> Chunk:
    doc_id, _, section = chunk_id.partition("#")
    metadata = {"service": service} if service is not None else {}
    return Chunk(chunk_id, doc_id, section, text, "markdown", metadata)


class FrontMatterTests(unittest.TestCase):
    def test_returns_fields_and_body_without_the_block(self) -> None:
        fields, body = parse_front_matter(_MARKDOWN)
        self.assertEqual(fields, _FRONT_MATTER)
        # The body is rebuilt from splitlines(), so only the trailing newline may differ.
        self.assertEqual(body.splitlines(), _BODY.splitlines())
        self.assertNotIn("---", body)

    def test_text_without_front_matter_returns_empty_dict_and_text(self) -> None:
        self.assertEqual(parse_front_matter(_BODY), ({}, _BODY))


class SlugTests(unittest.TestCase):
    def test_remedy_header_becomes_hyphenated_lowercase(self) -> None:
        self.assertEqual(slug("Remedy: Restart the service"), "remedy-restart-the-service")

    def test_collapses_repeated_separators_and_trims_ends(self) -> None:
        self.assertEqual(slug("  --Hello!!  World-- "), "hello-world")


class ChunkMarkdownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunks = chunk_markdown("RB-TEST-001", _MARKDOWN)

    def test_one_chunk_per_section_with_header_text_and_stripped_text(self) -> None:
        self.assertEqual([c.section for c in self.chunks], ["Overview", "Remedy: Restart the service"])
        self.assertEqual(self.chunks[0].text, "Prose about the service.")
        self.assertEqual(
            self.chunks[1].text, "Action: restart_service\nRequires: L2\nRestart one pod at a time."
        )

    def test_chunk_id_is_doc_id_and_section_slug(self) -> None:
        self.assertEqual(
            [c.chunk_id for c in self.chunks],
            ["RB-TEST-001#overview", "RB-TEST-001#remedy-restart-the-service"],
        )
        self.assertEqual({c.doc_id for c in self.chunks}, {"RB-TEST-001"})
        self.assertEqual({c.source_format for c in self.chunks}, {"markdown"})

    def test_metadata_has_front_matter_title_and_source(self) -> None:
        expected = {**_FRONT_MATTER, "title": "Test API: elevated errors", "source": "markdown"}
        for chunk in self.chunks:
            self.assertEqual(dict(chunk.metadata), expected)

    def test_non_empty_preamble_becomes_preamble_chunk(self) -> None:
        chunks = chunk_markdown("DOC", _PREAMBLE_MARKDOWN)
        self.assertEqual([c.section for c in chunks], ["Preamble", "Overview"])
        self.assertEqual(chunks[0].chunk_id, "DOC#preamble")
        self.assertEqual(chunks[0].text, "Intro prose before any section.")
        self.assertEqual(chunks[0].metadata["title"], "Title")

    def test_empty_preamble_is_not_emitted(self) -> None:
        self.assertNotIn("Preamble", [c.section for c in self.chunks])
        self.assertEqual(len(self.chunks), 2)

    def test_sections_appear_in_document_order(self) -> None:
        text = "# T\n\n## Zulu\nz\n\n## Alpha\na\n\n## Mike\nm\n"
        self.assertEqual([c.section for c in chunk_markdown("D", text)], ["Zulu", "Alpha", "Mike"])


class ChunkCsvTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunks = chunk_csv("service_catalog", _CSV)

    def test_one_chunk_per_row_with_first_column_as_section(self) -> None:
        self.assertEqual([c.section for c in self.chunks], ["payments-api", "auth-service", "fx-gateway"])
        self.assertEqual(self.chunks[0].chunk_id, "service_catalog#payments-api")
        self.assertEqual(self.chunks[0].doc_id, "service_catalog")
        self.assertEqual(self.chunks[0].source_format, "csv")

    def test_text_lists_columns_in_header_order(self) -> None:
        self.assertEqual(self.chunks[0].text, "service: payments-api; tier: 1; owner: payments-sre")
        self.assertEqual(self.chunks[2].text, "service: fx-gateway; tier: 2; owner: treasury-tech")

    def test_metadata_has_every_column_plus_source_and_service(self) -> None:
        self.assertEqual(
            dict(self.chunks[1].metadata),
            {"service": "auth-service", "tier": "1", "owner": "identity-platform", "source": "csv"},
        )

    def test_metadata_has_no_service_when_column_is_absent(self) -> None:
        chunks = chunk_csv("hosts", "host,zone\nweb-1,eu\n")
        self.assertEqual(dict(chunks[0].metadata), {"host": "web-1", "zone": "eu", "source": "csv"})
        self.assertNotIn("service", chunks[0].metadata)


class LoadTests(unittest.TestCase):
    def test_load_text_markdown_takes_doc_id_from_runbook_key(self) -> None:
        chunks = load_text("anything.md", _MARKDOWN)
        self.assertEqual(chunks[0].doc_id, "RB-TEST-001")
        self.assertEqual(chunks[0].chunk_id, "RB-TEST-001#overview")

    def test_load_text_markdown_falls_back_to_file_stem(self) -> None:
        chunks = load_text("RB-STEM-009.md", _BODY)
        self.assertEqual(chunks[0].doc_id, "RB-STEM-009")

    def test_load_text_csv_uses_file_stem(self) -> None:
        chunks = load_text("service_catalog.csv", _CSV)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0].chunk_id, "service_catalog#payments-api")

    def test_load_text_rejects_other_suffix(self) -> None:
        with self.assertRaises(ValueError):
            load_text("notes.txt", "hello")

    def test_load_directory_real_corpus_has_expected_shape(self) -> None:
        chunks = load_directory(DEFAULT_RUNBOOK_DIR)
        self.assertGreaterEqual(len({c.doc_id for c in chunks}), 12)
        self.assertGreater(len(chunks), 60)
        ids = [c.chunk_id for c in chunks]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("service_catalog#payments-api", ids)
        self.assertIn("RB-PAY-001#remedy-restart-the-service", ids)

    def test_load_directory_empty_directory_raises(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(ValueError):
                load_directory(Path(empty))

    def test_chunk_is_frozen(self) -> None:
        chunk = _chunk("D#s", "text", service="payments-api")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            chunk.text = "changed"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
