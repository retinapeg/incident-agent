# Incident Agent Lab

**A Python copilot for simulated banking incidents, with runbook retrieval, approval checks and an audit trail.**

When a payments API starts failing, which runbook supports a restart? Who can
authorise it? The lab lets you replay the same incident under different support roles
and see which decision changes.

[Run a case](#run-a-case) · [How RAG works](#how-rag-works) · [Code map](docs/MAP.md) · [Architecture](docs/ARCHITECTURE.md)

![Incident Agent Lab showing the decision loop and its audit trail](docs/screenshots/lab.png)

## Follow one incident

In `INC-2026-1001`, the agent retrieves a runbook, checks metrics and logs, then
proposes a restart. An L2 engineer can request the change, but a second person
must approve it. The replay uses a scripted approver. After the simulated restart,
the agent checks the error rate again before marking the incident resolved.
With an L1 role, the same case escalates.

The Python code enforces permissions and checks approvals. The bank, tickets,
telemetry and service changes are simulated. Every decision goes into a redacted,
hash-chained audit trail.

## Run a case

Use Python 3.11 or later. The default rules planner uses only the standard library.
No API key is required.

```bash
git clone https://github.com/retinapeg/incident-agent.git
cd incident-agent
python3 -m incident_copilot run INC-2026-1001
python3 -m incident_copilot run INC-2026-1001 --role l1_analyst
```

Compare the restart decision in the two timelines. To run the evaluation suite
and unit tests, use the following commands from the repository root.

```bash
python3 -m incident_copilot evals
python3 -m unittest discover -q
```

## How RAG works

The [reader](incident_copilot/retrieval/chunking.py) splits Markdown runbooks by
section and CSV files by row. The [BM25 index](incident_copilot/retrieval/index.py)
ranks passages by keyword relevance. The [search tool](incident_copilot/tools/runbooks.py)
returns passages and citations for the affected service and shared guidance.

With the optional Claude planner, the passages supply context for
retrieval-augmented generation (RAG). The rules planner uses the same retrieval
tools. The [validator](incident_copilot/core/validation.py) requires every remedy
to cite at least one section and rejects references outside the retrieval history.
This checks where a citation came from. It cannot establish that the passage
justifies the proposed action.

<details>
<summary><strong>Try the citation check offline</strong></summary>

From the repository root, run this example with two sections from a synthetic
runbook. Only the first search result is in the history passed to the checker.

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

Expect `PAY §Timeouts` and a clean exit. The checker accepts the retrieved section
and flags the backlog citation even though that section exists.

</details>

## Explore the payments simulation

A reporting job slows the ledger database. Retries add load and the settlement
backlog grows. Try a different intervention, then compare the resulting telemetry
with the baseline. The [simulation model](docs/SIM_MODEL.md) describes the assumptions.

<details>
<summary><strong>Start the web interface locally</strong></summary>

In a Python virtual environment, run these commands from the repository root.

```bash
python3 -m pip install -e ".[live]"
python3 -m uvicorn incident_copilot.server:app --port 8000
```

Open [the lab](http://localhost:8000/#run) or [the payments simulation](http://localhost:8000/#sim).
See [planner setup](docs/LIVE.md) for optional model integration.
Use the rules planner for a public demo to avoid exposing a paid service.

![Payments simulation with service telemetry](docs/screenshots/payments-sim.png)

</details>

[Design decisions](docs/DECISIONS.md) · [Module guide](docs/MAP.md)
