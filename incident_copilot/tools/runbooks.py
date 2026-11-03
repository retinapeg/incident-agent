"""Runbook search: the ``search_runbooks`` read tool over a retrieval index.

``RunbookLibrary`` wraps any index exposing ``search(query, top_k, service)``
and shapes the hits into the two lists the rest of the copilot relies on:
``citations``, which the loop harvests so remedies can only cite what was
retrieved, and ``chunks``, which the planner reads for ``Action:`` lines.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Sequence

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.registry import ToolHandler

if TYPE_CHECKING:
    from incident_copilot.retrieval.index import ScoredChunk

DEFAULT_TOP_K = 5
SCORE_DECIMALS = 4

SEARCH_RUNBOOKS_SPEC = ToolSpec(
    name="search_runbooks",
    description="Search the runbooks and service catalog relevant to a service",
    effect=ActionEffect.READ, min_level=SupportLevel.L1,
    required_args=("service", "query"), optional_args=("top_k",),
    cost=0.004, latency_ms=80,
)


class RunbookIndex(Protocol):
    """What ``RunbookLibrary`` needs from a retrieval index."""

    def search(self, query: str, top_k: int, service: str | None) -> Sequence[ScoredChunk]: ...


class RunbookLibrary:
    """Searches an index and renders hits as citations and chunks."""

    def __init__(self, index: RunbookIndex, default_top_k: int = DEFAULT_TOP_K) -> None:
        self._index = index
        self._default_top_k = default_top_k

    def search(self, service: str, query: str, top_k: int | None = None) -> dict[str, Any]:
        """Top ``top_k`` chunks for ``query`` restricted to ``service``."""
        if top_k is None:
            top_k = self._default_top_k
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            raise ToolError("top_k must be an integer >= 1")
        hits = self._index.search(str(query), top_k=top_k, service=service)
        return {
            "citations": [_citation(hit) for hit in hits],
            "chunks": [_chunk(hit) for hit in hits],
        }


def _citation(hit: ScoredChunk) -> dict[str, Any]:
    chunk = hit.chunk
    return {
        "doc_id": chunk.doc_id,
        "section": chunk.section,
        "chunk_id": chunk.chunk_id,
        "score": round(hit.score, SCORE_DECIMALS),
    }


def _chunk(hit: ScoredChunk) -> dict[str, Any]:
    entry = _citation(hit)
    entry["text"] = hit.chunk.text
    entry["metadata"] = dict(hit.chunk.metadata)
    return entry


def make_search_runbooks_tool(library: RunbookLibrary) -> tuple[ToolSpec, ToolHandler]:
    """Pair ``SEARCH_RUNBOOKS_SPEC`` with a handler bound to ``library``."""
    return SEARCH_RUNBOOKS_SPEC, library.search
