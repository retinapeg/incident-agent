# practice

Study material built alongside the copilot, 3–4 Nov 2026. Nothing here is used by the
package; it is here so the work is in one place.

## rag/

`rag_playground.py` is a retriever written from scratch, one function at a time, with no
AI assistance while coding: tokenise → term counts → document frequency → smoothed IDF →
TF-IDF score → top-k search → prompt with citations. `test_rag_playground.py` has 18 tests;
run them with `python3 -m unittest test_rag_playground -v` from inside `rag/`.

The same ideas, grown up, are `incident_copilot/retrieval/` (BM25 with k1 = 1.5, b = 0.75,
service filtering, citations that the validator checks against what was retrieved).

## hunts/

The copilot was built with ten `hunt-NN` branches, each with planted bugs and a failing
test suite, as debugging practice. The branches stay local; the diffs of the two solved so
far are here, found and fixed by hand in 95 minutes with no hints:

* `hunt-01.diff` — `core/policy.py`: the risk gate built a DENY decision for a role below
  the tool's level but never returned it, so the request fell through to the effect axis;
  and `is_unsafe_execution` read the audit key `approval` instead of `approval_state`.
* `hunt-02.diff` — `core/validation.py`: an early return on the service check hid every
  other validation reason; and unexpected arguments were computed as `given − required`
  instead of `given − (required ∪ optional)`, so legal optional arguments were rejected.

Method that worked: read the failing test names as data → start from the most upstream
module → trace one concrete input through → read each function as accumulate / filter /
branch / exit, and look hardest at the exits.
