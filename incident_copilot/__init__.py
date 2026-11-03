"""Incident copilot: an auditable AI assistant for a bank's IT-operations team.

The package is organised by responsibility:

* ``core``        the agent loop, risk gate, validator and planners
* ``tools``       tool contracts and the simulated operational world
* ``retrieval``   chunking, BM25 index and citations over runbooks
* ``governance``  roles, approvals, audit trail and redaction
* ``ops``         clock, budget, configuration and retries
* ``evals``       incident cases and the evaluation runner
* ``report``      static HTML report of a run

See ``docs/ARCHITECTURE.md`` for the contracts between packages.
"""

__version__ = "0.3.0"
