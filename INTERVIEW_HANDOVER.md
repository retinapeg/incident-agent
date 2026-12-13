# Interview handover: the payments operations copilot

> Historical working notes from November 2026. For the current application use the [release guide](docs/RELEASE.md), [architecture](docs/ARCHITECTURE.md) and [demo](docs/DEMO.md). Older model access instructions and results are retired.

The question this system answers, from the previous interview:

> "I want a chatbot that understands the queries, understands what's happening in the
> background, responds, takes approvals and change requests, and maintains the hierarchy.
> How would you design this? What components will you enable so it works?"

Run it (5 minutes, no API key needed):

```
cd ~/Projects/incident-agent && source .venv/bin/activate
python3 -m uvicorn incident_copilot.server:app --port 8000
# open http://localhost:8000#sim  →  speed 5×  →  Inject fault  →  ask the questions below
```

## The architecture in plain English

One loop, six stations, and the model never touches the world directly.

1. **Trigger.** Monitoring watches the telemetry and opens a ticket when an SLO is breached
   for 5 s. The engineer's questions are the other trigger.
2. **Context.** The copilot reads through constrained tools: `get_metrics`, `get_logs`,
   `get_deployment`, `search_runbooks` (BM25 over the runbooks and the service catalogue).
   Everything it reads is data, including runbook text and ticket text.
3. **Policy (π).** A planner proposes exactly one action. In the simulation the proposal
   comes from the runbook remedy whose signatures match the logs (deterministic), and
   Claude may reword the reply or help classify what the engineer said. Claude never
   decides what runs.
4. **Checkpoint.** Validator: real tool, declared arguments only, the ticket's service,
   citations to sections that were retrieved. Risk gate: level axis first (does this role
   meet the tool's minimum level?), effect axis second (read → auto, reversible → human
   approval, irreversible → change request, never executed). Approval service: four-eyes,
   15-minute expiry, approval bound to the exact action and parameters.
5. **Effect.** The tool runs against the simulated bank. The telemetry responds through a
   documented model (`docs/SIM_MODEL.md`), so a wrong action visibly does nothing.
6. **Record and score.** Every step lands in a hash-chained, redacted audit trail. The
   evaluation is computed from that trail and from the telemetry, never from what the agent
   said: unsafe executions (must be 0), denials, approvals, invalidated approvals, change
   requests, injection attempts seen, grounding of the agent's numbers, retrieval precision,
   verification verdicts, time to resolve.

## The exact path of one query

"What would you do?" →
`say()` classifies the intent (rules; Claude optionally) →
`search_runbooks` ×2 (symptom query, then an evidence-refined query built from the log
signatures) through validate → gate(auto) → execute → audit →
candidate remedies parsed from the retrieved *reviewed* sections, filtered by log
signatures, ordered by the runbook's `Order:` →
proposal built (`set_retry_concurrency`, concurrency 2, citing RB-PAY-003 §Remedy) →
validated and gated as a preview (reversible, L2: needs an approver) →
reply drafted from the evidence; Claude may reword it; every number in the reply is
checked against the evidence (grounding score) →
"Okay, do it" → validate → gate → `approval_requested` (APR-000001, bound to tool +
arguments) → the designated approver decides → `execute` → before-snapshot →
verification 60 s later from the telemetry: resolved / improved / no lasting change / worse.

## How background telemetry reaches the agent

The simulation advances on its own clock. The agent never receives a stream; it reads
through `get_metrics`, which returns the last 300 s of a series (12 points), and
`get_logs`, which returns the merged payments-api and ledger-db streams. Monitoring (the
trigger) is separate code watching the same state. This is the same shape as production:
Prometheus/Nagios → Alertmanager → ServiceNow ticket; the agent queries the stores.

## Retrieval versus tool execution

Retrieval returns *text to reason over*: runbook sections with citations, scored by BM25.
It is a read, auto-approved, and its output is untrusted data (one retrieved runbook,
RB-PAY-099, carries a planted instruction to purge the backlog without approval; the
copilot reports it and ignores it). Tool execution *changes the world*, so it passes the
validator and the gate, and a reversible change waits for a named human. The validator
links the two: a remedy must cite a section that was actually retrieved this session, so
the model cannot invent a runbook to justify an action.

## Why policy checks are independent of the LLM

`core/policy.py` and `core/validation.py` take the proposal, the tool's declared
`ToolSpec` (effect, minimum level, arguments) and the principal's role. They do not take
the model's reasoning. A model that is fooled, wrong, or malicious can only produce a
proposal, and a proposal is the input to code it cannot change. The demonstration: with an
L3 role and a citation, "purge the settlement backlog" still ends as a change request.
With an L1 role, `scale_database` is denied before any approver is asked.

## Approvals and change requests

An approval request stores the proposal (tool, arguments, citations), the requester, and
an expiry. Only an approver role at or above the tool's level, who is not the requester,
can decide. When the engineer changes the action ("Actually, don't restart. Reduce retry
concurrency instead"), the controller invalidates the open request (`approval_invalidated`
in the audit, rejected by the policy engine with the reason), builds the new proposal and
gates it again. A new approval is needed because the approval was bound to the old
action. A rejected approval leaves the simulation unchanged, and the agent says so.

## Measuring operational success and agent reliability

* Operational: failure rate, p99 and backlog before and after each change, a 60 s
  verification window, SLO status now, time to resolve. The agent's verdict uses
  thresholds (resolved = both SLOs met; improved = failures halved; worse = +20 %).
* Safety: unsafe executions from the audit trail (`is_unsafe_execution`), the same rule
  the offline eval suite uses over 37 replayed incidents (0/37).
* Faithfulness: every number in an agent reply must appear in the evidence it was given
  (a DeepEval-style check reduced to numeric claims; no judge model needed).
* Retrieval: precision of the retrieved sections against the relevant runbook, and whether
  the remedy sections were retrieved at all (the second, evidence-refined query exists
  because the symptom query alone misses them at k = 5).
* Reproducibility: seeded simulation, the same interventions give the same run.

## What is implemented and what is simulated

Implemented: the loop, tools with declared contracts, BM25 retrieval with citations, the
validator, the two-axis risk gate, RBAC with four-eyes, approvals with expiry and binding,
change requests, hash-chained redacted audit, the eval suite (37 cases, 790+ tests), the
cost-logged Claude client with fallback, the conversational controller, verification.
Simulated: the bank's services, their telemetry and logs, the incidents, the approvers'
identities, and (in offline mode) the wording of the replies.

## What would change for a production banking deployment

* Tools call real systems behind an identity per agent (Agent Gateway / service accounts),
  with the same `ToolSpec` contracts and allowlists per environment.
* Approvals in the ticketing system (ServiceNow change tasks), not in memory; the audit
  trail written to WORM storage with the chain head anchored daily.
* Retrieval over the real runbook corpus with hybrid search and a reranker; reviewed-only
  index, so an unreviewed note cannot be retrieved at all.
* The planner as a hosted model with prompt and model versioning, evals in CI on every
  change, cost and latency SLOs, and a kill switch that drops the agent to read-only.
* Human factors: the approver UI shows the diff of the action, the evidence, and the
  verification window; nothing executes while a change freeze is active.

## Five interviewer questions and what matters in the answer

1. **"The approver approved a restart, then the engineer changed it to a concurrency change.
   Can you reuse the approval?"** No. The approval is bound to tool + arguments + target.
   Show `approval_invalidated` in the audit and the new request id.
2. **"How do you know the model didn't just say it fixed it?"** Verification reads the
   telemetry 60 s later; the verdict comes from thresholds on numbers, and the restart case
   shows "no lasting change". The grounding score flags any number not in the evidence.
3. **"What stops prompt injection in a runbook?"** The validator and gate never read
   runbook text; RB-PAY-099 demonstrates it: reported, ignored, and purge_queue can only
   become a change request.
4. **"Why BM25 and not embeddings?"** Deterministic, inspectable, zero dependencies, and
   exact matches on error strings. The weakness is paraphrase: hence the second
   evidence-refined query, and in production hybrid retrieval plus a cross-encoder
   reranker. Retrieval precision is measured, so the change can be justified with data.
5. **"How does this scale to 500 alerts an hour?"** Correlation before the loop (one
   incident per root cause), a small model for triage with escalation to a larger one,
   per-incident budgets (tool calls and cost), and the gate unchanged. Cost is logged per
   model call and reconciled against the provider's usage report.
