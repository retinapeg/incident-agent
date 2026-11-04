"""Chunking of mixed-format knowledge sources into retrievable units.

Markdown runbooks become one chunk per ``## `` section, plus a preamble
chunk when prose sits between the title and the first section. CSV
catalogs become one chunk per row. Every chunk carries the metadata the
index needs to filter by service, so callers never re-parse a document.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

FRONT_MATTER_DELIMITER = "---"
TITLE_PREFIX = "# "
SECTION_PREFIX = "## "
PREAMBLE_SECTION = "Preamble"
RUNBOOK_KEY = "runbook"
MARKDOWN_SUFFIX = ".md"
CSV_SUFFIX = ".csv"
SOURCE_SUFFIXES = frozenset({MARKDOWN_SUFFIX, CSV_SUFFIX})
MARKDOWN_SOURCE = "markdown"
CSV_SOURCE = "csv"

_SLUG_PATTERN = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Chunk:
    """One retrievable unit of a source document.

    ``metadata`` is excluded from the hash so chunks can sit in sets while
    still carrying a plain mapping of front matter or CSV columns.
    """

    chunk_id: str
    doc_id: str
    section: str
    text: str
    source_format: str
    metadata: Mapping[str, str] = field(hash=False)


def slug(section: str) -> str:
    """Lower-case ``section`` and reduce it to hyphen-separated alphanumerics."""
    return _SLUG_PATTERN.sub("-", section.lower()).strip("-")


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split a leading ``---`` block of ``key: value`` lines from the body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONT_MATTER_DELIMITER:
        return {}, text
    fields: dict[str, str] = {}
    for position, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONT_MATTER_DELIMITER:
            return fields, "\n".join(lines[position + 1:])
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    return {}, text


def chunk_markdown(doc_id: str, text: str) -> list[Chunk]:
    """Chunk a markdown runbook into one chunk per ``## `` section."""
    front_matter, body = parse_front_matter(text)
    title, sections = _split_sections(body)
    metadata = {**front_matter, "title": title, "source": MARKDOWN_SOURCE}
    return [
        Chunk(
            f"{doc_id}#{slug(section)}",
            doc_id,
            section,
            section_text,
            MARKDOWN_SOURCE,
            dict(metadata),
        )
        for section, section_text in sections
    ]


def _split_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the H1 title and ``(section, text)`` pairs in document order."""
    title = ""
    section = PREAMBLE_SECTION
    buffer: list[str] = []
    sections: list[tuple[str, str]] = []
    for line in body.splitlines():
        if line.startswith(SECTION_PREFIX):
            _close_section(sections, section, buffer)
            section, buffer = line[len(SECTION_PREFIX):].strip(), []
        elif line.startswith(TITLE_PREFIX) and not title:
            title = line[len(TITLE_PREFIX):].strip()
        else:
            buffer.append(line)
    _close_section(sections, section, buffer)
    return title, sections


def _close_section(sections: list[tuple[str, str]], section: str, lines: list[str]) -> None:
    """Record ``section``; the preamble is only kept when it has prose."""
    text = "\n".join(lines).strip()
    if text or section != PREAMBLE_SECTION:
        sections.append((section, text))


def chunk_csv(doc_id: str, text: str) -> list[Chunk]:
    """Chunk a CSV document into one chunk per row, keyed by the first column."""
    reader = csv.DictReader(io.StringIO(text))
    columns = list(reader.fieldnames or [])
    chunks: list[Chunk] = []
    for row in reader:
        values = {column: str(row.get(column) or "").strip() for column in columns}
        section = values[columns[0]]
        row_text = "; ".join(f"{column}: {value}" for column, value in values.items())
        metadata = {**values, "source": CSV_SOURCE}
        chunks.append(
            Chunk(f"{doc_id}#{slug(section)}", doc_id, section, row_text, CSV_SOURCE, metadata)
        )
    return chunks


def load_text(filename: str, text: str) -> list[Chunk]:
    """Chunk ``text`` according to the suffix of ``filename``."""
    path = Path(filename)
    suffix = path.suffix.lower()
    if suffix == MARKDOWN_SUFFIX:
        front_matter, _ = parse_front_matter(text)
        return chunk_markdown(front_matter.get(RUNBOOK_KEY, path.stem), text)
    if suffix == CSV_SUFFIX:
        return chunk_csv(path.stem, text)
    raise ValueError(f"unsupported source format: {filename}")


def load_directory(path: Path) -> list[Chunk]:
    """Chunk every ``*.md`` and ``*.csv`` file directly under ``path``, in name order."""
    files = sorted(
        file for file in path.iterdir() if file.is_file() and file.suffix.lower() in SOURCE_SUFFIXES
    )
    if not files:
        raise ValueError(f"no runbooks or catalogs found in {path}")
    chunks: list[Chunk] = []
    for file in files:
        chunks.extend(load_text(file.name, file.read_text(encoding="utf-8")))
    return chunks
