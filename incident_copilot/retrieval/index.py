"""BM25 ranking over chunks, with optional per-service filtering.

The index is built per run from the chunks it is given. It keeps the term
frequencies and length of every chunk and recomputes document frequencies
and the average length whenever chunks are added. Scoring is Okapi BM25
with ``k1`` and ``b`` fixed at construction, so a given corpus and query
always rank the same way.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Mapping

from incident_copilot.retrieval.chunking import Chunk

STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "be",
    "with", "by", "at", "from", "this", "that", "it", "as", "was", "were", "when",
    "if", "then",
})
MIN_TOKEN_LENGTH = 2
DEFAULT_K1 = 1.5
DEFAULT_B = 0.75
DEFAULT_TOP_K = 5
SERVICE_KEY = "service"
ANY_SERVICE = "any"

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Lower-case ``text``, split on non-alphanumerics and drop noise tokens."""
    return [
        token
        for token in _TOKEN_SPLIT.split(text.lower())
        if len(token) >= MIN_TOKEN_LENGTH and token not in STOPWORDS
    ]


@dataclass(frozen=True)
class ScoredChunk:
    """A chunk paired with its BM25 score for one query."""

    chunk: Chunk
    score: float


@dataclass(frozen=True)
class _IndexedChunk:
    """A chunk with the statistics BM25 needs, computed once on insertion."""

    chunk: Chunk
    term_frequencies: Mapping[str, int]
    length: int


class BM25Index:
    """Okapi BM25 index over chunks; built per run, never shared."""

    def __init__(self, k1: float = DEFAULT_K1, b: float = DEFAULT_B) -> None:
        self._k1 = k1
        self._b = b
        self._entries: list[_IndexedChunk] = []
        self._positions: dict[str, int] = {}
        self._document_frequencies: Counter[str] = Counter()
        self._average_length = 0.0

    def __len__(self) -> int:
        return len(self._entries)

    def add(self, chunks: Iterable[Chunk]) -> None:
        """Index ``chunks`` and refresh the corpus-wide statistics.

        Raises ``ValueError`` on a chunk id that is already indexed.
        """
        for chunk in chunks:
            if chunk.chunk_id in self._positions:
                raise ValueError(f"duplicate chunk id: {chunk.chunk_id}")
            frequencies = Counter(tokenize(chunk.text))
            self._positions[chunk.chunk_id] = len(self._entries)
            self._entries.append(_IndexedChunk(chunk, frequencies, sum(frequencies.values())))
        self._recompute_statistics()

    def chunk(self, chunk_id: str) -> Chunk:
        """Return the indexed chunk with ``chunk_id``; ``KeyError`` if absent."""
        return self._entries[self._positions[chunk_id]].chunk

    def idf(self, term: str) -> float:
        """Inverse document frequency of ``term`` over the whole index."""
        total = len(self._entries)
        containing = self._document_frequencies.get(term, 0)
        return math.log((total - containing + 0.5) / (containing + 0.5) + 1.0)

    def search(
        self, query: str, top_k: int = DEFAULT_TOP_K, service: str | None = None
    ) -> list[ScoredChunk]:
        """Rank chunks for ``query``; ``service`` keeps that service's and ``any`` chunks.

        Only chunks sharing at least one term with the query are scored.
        Ties are broken by ``chunk_id`` so results are stable.
        """
        terms = tokenize(query)
        if not terms:
            return []
        results = [
            ScoredChunk(entry.chunk, self._score(terms, position))
            for position, entry in enumerate(self._entries)
            if _serves(entry.chunk, service) and _mentions_any(entry, terms)
        ]
        results.sort(key=lambda scored: (-scored.score, scored.chunk.chunk_id))
        return results[:top_k]

    def _score(self, query_terms: list[str], position: int) -> float:
        entry = self._entries[position]
        average_length = self._average_length or 1.0
        normaliser = self._k1 * (1.0 - self._b + self._b * entry.length / average_length)
        score = 0.0
        for term in query_terms:
            frequency = entry.term_frequencies.get(term, 0)
            if frequency:
                score += self.idf(term) * frequency * (self._k1 + 1.0) / (frequency + normaliser)
        return score

    def _recompute_statistics(self) -> None:
        self._document_frequencies = Counter()
        for entry in self._entries:
            self._document_frequencies.update(entry.term_frequencies.keys())
        lengths = [entry.length for entry in self._entries]
        self._average_length = sum(lengths) / len(lengths) if lengths else 0.0


def _serves(chunk: Chunk, service: str | None) -> bool:
    """True when no service filter is set or the chunk applies to ``service``."""
    return service is None or chunk.metadata.get(SERVICE_KEY) in (service, ANY_SERVICE)


def _mentions_any(entry: _IndexedChunk, terms: list[str]) -> bool:
    """True when the chunk contains at least one of the query terms."""
    return any(term in entry.term_frequencies for term in terms)
