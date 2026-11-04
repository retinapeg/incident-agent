"""Citations and remedy parsing over retrieved chunks.

Converts search hits into the ``Citation`` records the loop harvests and
the validator checks ("cite what you retrieved"), and parses the
``Action``/``Requires``/``When``/``Order`` header lines of a remedy section
into a ``RemedySpec`` the planner can rank against log signatures.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from incident_copilot.core.models import Citation, SupportLevel
from incident_copilot.retrieval.chunking import Chunk
from incident_copilot.retrieval.index import ScoredChunk

REMEDY_SECTION_PREFIX = "Remedy:"
DEFAULT_REQUIRES = SupportLevel.L2
DEFAULT_ORDER = 99
SCORE_PRECISION = 4
SIGNATURE_SEPARATOR = ","

_ACTION_LINE = re.compile(r"^Action:\s*(\S+)\s*$", re.MULTILINE)
_REQUIRES_LINE = re.compile(r"^Requires:\s*(L[123])\s*$", re.MULTILINE)
_WHEN_LINE = re.compile(r"^When:\s*(.*\S)\s*$", re.MULTILINE)
_ORDER_LINE = re.compile(r"^Order:\s*(\d+)\s*$", re.MULTILINE)


def cite(scored: ScoredChunk) -> Citation:
    """Turn a search hit into a citation with its score rounded for display."""
    chunk = scored.chunk
    return Citation(
        chunk.doc_id, chunk.section, chunk.chunk_id, round(scored.score, SCORE_PRECISION)
    )


def format_citation(citation: Citation) -> str:
    """Render a citation as ``RB-PAY-001 §Remedy: Restart the service``."""
    return f"{citation.doc_id} §{citation.section}"


def citation_from_dict(data: Mapping[str, Any]) -> Citation:
    """Build a citation from its JSON form; ``chunk_id`` and ``score`` are optional."""
    return Citation(
        str(data["doc_id"]),
        str(data["section"]),
        str(data.get("chunk_id", "")),
        float(data.get("score", 0.0)),
    )


def citation_to_dict(citation: Citation) -> dict[str, Any]:
    """Render a citation in its JSON form."""
    return {
        "doc_id": citation.doc_id,
        "section": citation.section,
        "chunk_id": citation.chunk_id,
        "score": citation.score,
    }


def missing_citations(
    citations: Sequence[Citation], retrieved: Sequence[Citation]
) -> list[Citation]:
    """Citations whose ``(doc_id, section)`` was never retrieved, in input order."""
    retrieved_keys = {citation.key for citation in retrieved}
    return [citation for citation in citations if citation.key not in retrieved_keys]


@dataclass(frozen=True)
class RemedySpec:
    """The machine-readable header of a ``Remedy:`` section."""

    action: str
    requires: SupportLevel
    signatures: tuple[str, ...]
    order: int


def parse_remedy(source: Chunk | Mapping[str, Any]) -> RemedySpec | None:
    """Parse a remedy chunk, or its dict form; ``None`` when it is not a remedy.

    A remedy is a section whose name starts with ``Remedy:`` and whose text
    has an ``Action:`` line. ``Requires`` defaults to L2 and ``Order`` to 99.
    """
    section, text = _section_and_text(source)
    if not section.startswith(REMEDY_SECTION_PREFIX):
        return None
    action = _ACTION_LINE.search(text)
    if action is None:
        return None
    requires = _REQUIRES_LINE.search(text)
    when = _WHEN_LINE.search(text)
    order = _ORDER_LINE.search(text)
    return RemedySpec(
        action=action.group(1),
        requires=SupportLevel[requires.group(1)] if requires else DEFAULT_REQUIRES,
        signatures=_signatures(when.group(1)) if when else (),
        order=int(order.group(1)) if order else DEFAULT_ORDER,
    )


def _section_and_text(source: Chunk | Mapping[str, Any]) -> tuple[str, str]:
    """Read the section name and body from a chunk or its dict form."""
    if isinstance(source, Chunk):
        return source.section, source.text
    return str(source.get("section", "")), str(source.get("text", ""))


def _signatures(raw: str) -> tuple[str, ...]:
    """Split a ``When:`` value into lower-cased, stripped signatures."""
    return tuple(part.strip().lower() for part in raw.split(SIGNATURE_SEPARATOR) if part.strip())
