# incident-agent

An AI copilot for a bank's IT-operations team, built as a simulation you can run on a
laptop: an agent loop with a real risk gate, human approvals, change requests, a
hash-chained audit trail and an evaluation suite, plus a live page that shows every step
going round the loop.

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

```
git clone https://github.com/retinapeg/incident-agent.git && cd incident-agent
python3 -m incident_copilot run INC-2026-1001            # one case, printed timeline
python3 -m incident_copilot run INC-2026-1001 --role l1_analyst
python3 -m incident_copilot evals                        # scoreboard over 37 cases
python3 -m unittest discover -q                          # ~800 tests

pip install -e ".[live]"                                 # fastapi, uvicorn, anthropic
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
