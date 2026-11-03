"""Retrieval: chunking of runbooks and catalogs, a BM25 index and citations.

``chunking`` turns markdown runbooks and CSV catalogs into ``Chunk`` records,
``index`` ranks them with BM25 (optionally filtered by service) and
``citations`` converts hits into ``Citation`` records and parses remedy
sections into ``RemedySpec`` headers. The package depends on ``core.models``
only and holds no state outside the index a run builds for itself.
"""
