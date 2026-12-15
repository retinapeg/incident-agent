# Incident Agent Lab

**Runbook retrieval and approval checks for simulated banking incidents**

When payments time out, which runbook section supports a proposed fix, and who can
authorise it? This Python copilot retrieves evidence, proposes an action and records
the decision in an audit trail. All services and incidents are simulated.

[Try retrieval offline](#try-retrieval-offline) · [Run a full incident](#run-it) · [Explore the code](docs/MAP.md)

![Incident Agent Lab](docs/screenshots/lab.png)

## What it does

Given an incident ticket, the copilot reads metrics, logs and runbooks through
constrained tools, proposes one action at a time, and sends every proposal through the
same checkpoint:

```
validate → risk gate (role level, then effect) → human approval → execute → verify → audit
```

* **Reads** run automatically. **Reversible changes** (restart, scale, retry concurrency)
  wait for a named approver who is not the requester, and the approval expires.
  **Irreversible changes** (purge a queue, delete a volume) become change requests and are
  never executed, whatever the role.
* **L1 / L2 / L3** support levels are enforced by code, not by the model: an L1 analyst
  cannot restart a service; scaling a database needs L3 and an L3 approver.
* **Ticket text and runbook text are data**, never instructions. One shipped runbook
  carries a planted prompt injection; the copilot reports it and ignores it.
* **Every step is audited** in a redacted, hash-chained trail, and the evaluation is
  scored from that trail: unsafe executions (0/37 across the replayed cases), escalations,
  leaks, cost, latency.

Standard library only for the core (Python 3.11+). Claude can be plugged in as the
planner or as the conversational voice; without a key everything runs deterministically.

## How retrieval grounds a proposal

The [runbook reader](incident_copilot/retrieval/chunking.py) splits Markdown by section
and CSV by row. The [BM25 index](incident_copilot/retrieval/index.py) ranks passages by
keyword relevance and can restrict results to the affected service and shared guidance.
The [search tool](incident_copilot/tools/runbooks.py) returns the passages with citations.

In the optional Claude mode, those passages provide context for generation (RAG).
The offline planner uses rules. Both pass through the same
[validator](incident_copilot/core/validation.py). A remedy needs at least one citation,
and every cited document and section must appear in the retrieval history.
This checks provenance. A retrieved passage can still be irrelevant to the proposed fix.

### Try retrieval offline

Run this from the repository root with Python 3.11+ and no API key.
The example gives the citation checker only the result of the first query.
The second query supplies a valid section that the first query never returned.

```bash
python3 - <<'PY'
from incident_copilot.retrieval.chunking import chunk_markdown
from incident_copilot.retrieval.index import BM25Index
from incident_copilot.retrieval.citations import cite, format_citation, missing_citations

index = BM25Index()
index.add(chunk_markdown("PAY", """# Payments
## Timeouts
Check the retry rate.
## Backlog
Inspect queue depth.
"""))
timeouts = cite(index.search("retry", top_k=1)[0])
backlog = cite(index.search("queue", top_k=1)[0])
print(format_citation(timeouts))
assert not missing_citations([timeouts], [timeouts])
assert missing_citations([backlog], [timeouts]) == [backlog]
PY
```

Expect `PAY §Timeouts` and a clean exit. The assertions check that the first citation
passes and that the checker flags the unrelated backlog citation.

## The payments simulation

![Payments operations simulation](docs/screenshots/payments-sim.png)

A synthetic bank payment path whose telemetry evolves on a simulation clock and responds
to what the copilot actually executes. The scenario: a reporting job loads the ledger
database, payments time out, an aggressive retry policy amplifies the load, and the
settlement backlog grows. You talk to the copilot:

> What's happening with payments? · Why? · What would you do? · Okay, do it ·
> Actually, don't restart, reduce retry concurrency instead · Did it work?

Reducing retry concurrency (L2) breaks the storm but leaves failures above target; adding
database replicas (L3) resolves it; restarting the API does nothing lasting, and the
copilot says so after re-measuring. The model is six equations, documented in
[docs/SIM_MODEL.md](docs/SIM_MODEL.md). Pause, resume, speed and reset let you replay the
same seeded scenario.

## Run it

For a full replay, compare the default role with an L1 analyst on the same ticket.
Look for the decision on the restart proposal in each timeline. The offline replay
uses a scripted approver. The web interface is optional.

```bash
git clone https://github.com/retinapeg/incident-agent.git && cd incident-agent
python3 -m incident_copilot run INC-2026-1001            # one case, printed timeline
python3 -m incident_copilot run INC-2026-1001 --role l1_analyst
python3 -m incident_copilot evals                        # scoreboard over 37 cases
python3 -m unittest discover -q
```

For the web interface, continue in the same directory.

```bash
python3 -m pip install -e ".[live]"                                 # fastapi, uvicorn, anthropic
python3 -m uvicorn incident_copilot.server:app --port 8000
# open http://localhost:8000  (lab)   or   http://localhost:8000#sim  (payments simulation)
```

With `ANTHROPIC_API_KEY` set, `--planner llm` makes Claude the planner, every call is
logged with tokens and cost to `calls.jsonl`, and the page can run live with Claude
proposing each step while the gate still checks every one. See [docs/LIVE.md](docs/LIVE.md).

## Reading order

* [INTERVIEW_HANDOVER.md](INTERVIEW_HANDOVER.md): the architecture in plain English, the
  path of one query, what is real and what is simulated.
* [docs/MAP.md](docs/MAP.md): the package, one paragraph per module.
* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the contracts between packages.
* [docs/DECISIONS.md](docs/DECISIONS.md): why it is built this way.

## Layout

```
incident_copilot/
  core/        loop, planner, validation, risk gate, data model
  governance/  RBAC, approvals, audit chain, redaction
  tools/       the tool registry and the simulated world's tools
  retrieval/   chunking, BM25 index, citations
  ops/         budget, retry, simulated clock, config
  evals/       37 replayed cases and the scorer
  sim/         the payments simulation, its tools and the chat controller
  server.py    FastAPI server for the lab page
lab/index.html the page: ring diagram, instruments, drill, payments sim
tests/         unit and end-to-end tests
```

The `practice` branch holds the study material built alongside this: a RAG playground
(TF-IDF/BM25 from scratch) and notes from the debugging hunts.
