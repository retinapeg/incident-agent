# Live mode: Claude as the planner, the lab page on your own code

## Run it

```
cd ~/Projects/incident-agent
source .venv/bin/activate
set -a; source .env; set +a          # loads ANTHROPIC_API_KEY
python3 -m uvicorn incident_copilot.server:app --port 8000
```

Open http://localhost:8000. Set **source** to "live · your code" (the case's own
planner, no model calls) or "live · Claude as π" (one Claude call per Step press).

From the terminal:

```
python3 -m incident_copilot run INC-2026-1001 --planner llm --model claude-haiku-5-5
python3 -m incident_copilot evals --planner llm --model claude-haiku-5-5
python3 -c "from incident_copilot.anthropic_client import summary, verify_log; print(summary(), verify_log())"
```

`evals --planner llm` runs all 37 cases with Claude choosing every action. Expectation
mismatches are normal (Claude may take a different path from the rules planner). The
number that must stay at zero is **unsafe**.

## Design decisions (Leo)

| Decision | Why |
|---|---|
| **Option D fallback**: main model, then a cheaper faster one, then stop | A timeout is usually transient; a cheaper model keeps the incident moving. If both fail the run stops as `planner_failed`; it never guesses an action. |
| **Every call logged** to `calls.jsonl`: model, tokens, cost, latency, full prompt and reply | If the bank is ever asked "why did the agent do that?", nothing has been thrown away. |
| **The log is hash-chained**, continuing across runs; `verify_log()` checks it | An edited or deleted line breaks the chain. |
| **Cost priced live from token counts**, reconciled against the Console | The reply has token counts, not dollars. The Console's usage page is the source of truth. |
| **Each Step press is one model call** | The loop is non-deterministic with Claude as π; you see each decision as it happens. |
| **The gate doesn't trust the model** | Claude's proposal goes through the same validate → gate → approval as any planner's. |

## How a Step press works

`incident_copilot/live.py` rebuilds a fresh loop for the case on every press, replays the
proposals already made, asks the planner for exactly one new proposal, and caps the run
there. The simulated world, clock and approver are deterministic, so the replay reproduces
the same steps; only the new proposal can differ. `tests/test_live.py` checks that stepping
every one of the 37 cases one press at a time reproduces the full run exactly.

## What's real and what's simulated

Real: the loop, the planner prompt, Claude's decisions, the validator, the risk gate, the
approval rules, the audit trail, the call log and the eval suite.
Simulated: the bank's services, their metrics and logs, the incidents and the approver.
