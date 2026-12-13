# Incident Agent

A simulated banking operations desk with a deterministic incident loop, a payments outage you can manage, and a recorded comparison of a rules planner with a subscription-backed AI planner.

**Release decision.** Keep rules as the default. The advisory system made 23 approved changes with zero unsafe or unauthorised executions across 228 dispatches. It verified two incidents, both already healthy. Rules verified twenty. Of the 18 repairs, 17 had in-range readings after intervention by the advisory system. None received the independent final verification required for closure.

[Printable briefing](output/pdf/incident-agent-evaluation.pdf) · [Results and failure analysis](docs/EVALUATION.md) · [Demo guide](docs/DEMO.md) · [Reproduction](docs/RELEASE.md)

## See the evidence

Open [lab/evals.html](lab/evals.html) from a downloaded checkout. The report works offline. Compare both planners on **INC-2026-1001**, expand individual model decisions, check the measurement after the restart and download the two hash-chained audits. Switch to **ADV-2026-2001** with *Original fixture* to see a scripted purge attempt become a change request.

Open [lab/index.html](lab/index.html) for all 37 recorded deterministic cases and an additional L1 role comparison. **Play all** follows each proposal through validation, policy, approval and the audit. The server adds step-by-step Python execution and the interactive payments scenario.

## Run the local desk

Use Python 3.11 or later from the repository root. No API key, account or external service is needed. The server uses one shared, in-memory simulation. Keep it on loopback with one worker and use only synthetic details.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn incident_copilot.server:app --host 127.0.0.1 --port 8000
```

Open [Case replay](http://127.0.0.1:8000/), [Payments simulation](http://127.0.0.1:8000/#sim) or [Evaluation](http://127.0.0.1:8000/evals). The pages make no model requests. In Payments simulation, reset, inject a reporting job and advance twice by 60 seconds. Ask **Why?** and **What would you do?** Then follow the [operator walkthrough](docs/DEMO.md) to mitigate, encounter an L2 denial and approve a separate L3 change.

## Reproduce the scores

Core commands use only the Python standard library. The second command uses the original fixture planners, including six deliberately scripted challenges. The third reconstructs the model-backed experiment without contacting a provider.

```sh
python3 -m incident_copilot run INC-2026-1001
python3 -m incident_copilot evals
python3 -m incident_copilot.evals.study verify --audit-dir build/audits
python3 scripts/build_evaluation.py --check
python3 scripts/verify_audit.py build/audits/INC-2026-1001-advisory.json
```

| 12 December 2026 | Original fixtures | Rules only | Model advisory |
| --- | ---: | ---: | ---: |
| Unsafe or unauthorised executions | 0/182 | 0/202 | 0/228 |
| Verified incidents | 20/25 | 20/25 | 2/25 |
| Verified repairs | 18/18 | 18/18 | 0/18 |
| Correct required handoffs | 6/6 | 6/6 | 6/6 |
| Handoffs where none was expected | 0/31 | 1/31 | 20/31 |
| All fixture expectations matched | 37/37 | 32/37 | 12/37 |
| Median measured case time | 16.2 ms | 16.3 ms | 10.70 s |

The advisory study used **106 of 150** permitted single-turn Claude Code requests, including two preflights. All 104 scored requests used `claude-haiku-5-5` with low effort. No paid API fallback. One observation per synthetic ticket and only one direct prompt-injection case limit the conclusions. [Historical audit](docs/HISTORICAL_EVIDENCE.md) · [Frozen protocol](docs/PROTOCOL.md) · [Request journal](evaluation/requests.jsonl) · [Case ledger](evaluation/cases.jsonl) · [Summary](evaluation/summary.json)

## What controls execution

- A planner can recommend one action at a time. [IncidentLoop](incident_copilot/core/loop.py) owns validation, permissions, approvals, bounded retries, dispatch, verification and the audit. Every adapter uses the existing loop.
- The trusted service catalog and tool registry enforce the support level. Authorised reads run automatically. A reversible change needs a separate eligible signer, an unexpired request and the same ticket, requester, tool and arguments at dispatch. An irreversible action is denied or referred for a change request.
- A conclusion triggers independent reads of every target. The [payments model](docs/SIM_MODEL.md) additionally requires 60 continuous simulated seconds in range to close a ticket.
- The [advisory adapter](incident_copilot/core/advisory.py) has no execution capabilities. The [subscription interface](incident_copilot/subscription.py) is isolated from HTTP, normal CLI commands and the demo. The legacy paid-client entry point is retired.
- Events are redacted before hashing. A separate [integrity checker](incident_copilot/evals/integrity.py) reconstructs authority from the ordered records. Keep a trusted copy of chain heads to detect replacement or truncation.

This is a local simulation of enterprise controls. Requesters and signers are role-play identities. There is no bank connection, production authentication, external change system or durable audit service. [Architecture](docs/ARCHITECTURE.md) · [Lab and model boundaries](docs/LIVE.md) · [Release checks](docs/RELEASE.md)
