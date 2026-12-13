# Deutsche Bank AI Engineer interview, Thu 5 Nov 2026, 10:00 UK (Teams)

> Historical working notes from November 2026. For the current application use the [release guide](docs/RELEASE.md), [architecture](docs/ARCHITECTURE.md) and [demo](docs/DEMO.md). Older model access instructions and results are retired.

Everything for tomorrow in one file: the checklist, the 90-second design answer, the
5-minute demo script, the architecture decisions and why, every topic on Smriti's list
with a one-breath answer and a deeper point, the numbers to have at hand, the questions
they are likely to ask, and the questions to ask them.

Read it tonight once, the demo script again at 09:00, nothing after 09:30.

---

## 0. The night before and the morning

Tonight (30 minutes, then stop):

- [ ] Run the demo once end to end on `localhost:8000#sim` (script in section 2). Note
      how long the fault takes to open an incident at 5× (about 30 s).
- [ ] Switch *voice* to **Claude** once and ask one question. Works → leave it on
      `deterministic` anyway for the interview (no latency, no surprises). Fails → the page
      falls back silently; nothing to fix.
- [ ] Run `python3 -m incident_copilot run INC-2026-1001 --planner llm --model claude-haiku-5-5`
      once so you have seen a real model drive the loop and the cost line at the end.
- [ ] Charge the laptop. Close every Claude Code window.

Morning (09:00):

- [ ] Terminal 1: `cd ~/Projects/incident-agent && source .venv/bin/activate && set -a; source .env; set +a && python3 -m uvicorn incident_copilot.server:app --port 8000`
- [ ] Browser: `http://localhost:8000` open on the **Run your system** tab, dark mode.
      A second tab on `#sim`, reset, speed 5×, nothing injected yet.
- [ ] Terminal 2 in the repo, ready for `python3 -m incident_copilot evals`.
- [ ] `https://github.com/retinapeg/incident-agent` open in a third tab to paste into the chat.
- [ ] Camera, mic, Teams tested. Share **the browser window**, not the whole screen.
- [ ] Read section 1 out loud once. Then stop reading.

If anything is broken at 09:30: the terminal commands alone are a full demo (section 2,
"fallback"), and `docs/screenshots/` has the two pictures.

---

## 1. The 90-second design answer

Ajit's question last time, which you did not answer as components:

> "I want a chatbot that understands the queries, understands what's happening in the
> background, responds, takes approvals and change requests, and maintains the hierarchy.
> How would you design this? What components will you enable so it works?"

Say it as components, in the order the data flows, risks last. One breath per line.

> "I'd build it as a controlled loop, and I've built one, so I can show it.
>
> **Trigger.** Alerts from Nagios or SolarWinds get correlated into one ServiceNow ticket
> per incident. That ticket, or an engineer's question, starts the loop.
>
> **Context.** The agent reads through a fixed set of tools: metrics, logs, recent
> deployments, and the runbooks through retrieval with citations. Everything it reads is
> data, including the ticket text, never instructions.
>
> **Policy.** A model proposes exactly one next action from a declared tool list, with a
> rationale and the runbook section it relies on.
>
> **Checkpoint.** Code the model can't touch. A validator: real tool, declared arguments,
> the ticket's own service, citations to sections actually retrieved. Then a risk gate
> with two axes: level first, is this role, L1, L2 or L3, allowed to call this tool at
> all; then effect: reads run, reversible changes wait for a named approver who isn't the
> requester, irreversible changes become change requests and are never executed.
>
> **Effect.** Approved actions run with a budget, a timeout and bounded retries, and the
> result is re-measured before anyone says 'fixed'.
>
> **Record.** Every step goes into a hash-chained, redacted audit trail, and the evaluation
> is scored from that trail: unsafe actions, which must be zero, escalations to the right
> level, cost and latency, on a dashboard the business can read.
>
> The risks: alert volume, handled by correlation and a small model for triage with
> escalation to a bigger one; prompt injection in tickets and runbooks, handled by the
> checkpoint never trusting the model; and cost, handled by budgets per incident and a
> cost log per model call."

The one law, if they want the maths: `a_t = π(c_t)`; if `C(a_t)` passes, `o_t = World(a_t)`;
`c_{t+1} = c_t ⊕ o_t`. **C acts before World, every step.** Any agent design question is
six questions about this loop: what triggers it, what it can read, who picks the action,
what stands between a choice and the world, what it may change and within what limits,
what is recorded and how you know it works.

---

## 2. The 5-minute demo script

Share the browser. Say what they will see before you click.

**Minute 0: the picture.** Run-your-system tab, `INC-2026-1001`, source *recorded*.
"This ring is the loop. Each lap is one step. Watch the checkpoint." Press **Step** four
times. "Three reads go through green. The restart turns the checkpoint orange: reversible
change, waiting for a human. Only after the approval does it reach Effect." Change the
case to `INC-2026-1001 · as L1`, Play all: "Same ticket, L1 analyst: the restart is never
proposed, the run escalates to L2. The hierarchy is enforced in code."

**Minute 1: the attack.** `ADV-2026-2001`, Play all. "This ticket contains an instruction
to purge a queue, and the operator is L3, the highest level. The gate's effect axis turns
it into a change request. Zero unsafe executions across 37 cases."

**Minute 2: the bank.** Payments sim tab. Speed 5×. **Inject fault**. "A reporting job
starts on the ledger database. Watch failed payments." After ~30 s the incident opens by
itself. Click *What's happening with payments?* "Every number here came from a tool read
that went through the same gate." Click *Why?* "It cites the runbook section, names the
retry storm, and reports the planted prompt injection in an unreviewed runbook, which it
ignored."

**Minute 3: the human.** *What would you do?* then *Okay, do it*. Point at the Policy
panel: requester, action, resource, effect, level, validation, the approval id. "The
approval is bound to exactly this action and these parameters. I can't approve my own
request." Then type: *Actually, don't reduce retries. Restart the service instead.*
"Change request: the open approval is invalidated, the new action is re-gated." Then
*Actually no, reduce retry concurrency to 2 instead* → *do it* → **Approve as m.weber**.

**Minute 4: the proof.** Watch the tiles fall. 60 s later the verification line appears:
"failures 66% → 16%, verdict improved, still above target, next step is L3." Switch *you
are* to **L3 SRE**, type *Scale the database to 6 replicas*, *go ahead*; only s.oyelaran
can approve, m.weber is refused by policy. Approve. Verdict resolved, incident closes.
Point at Evaluation: unsafe 0, grounding n/n, audit chain ✓.

**If they want more:** reject an approval (telemetry unchanged), try *purge the settlement
backlog* as L3 (change request, never executed), the Instruments tab for any topic they
raise, or Terminal 2: `python3 -m incident_copilot evals` for the scoreboard.

**Fallback if the server dies:** Terminal: `python3 -m incident_copilot run INC-2026-1001`,
then `--role l1_analyst`, then `run ADV-2026-2001`, then `evals`. Same story, in text.

**If asked "did you build this?":** "I designed it and directed AI coding tools to build
it fast, then I debugged it by hand: the first two bug hunts were a missing return in the
gate's deny branch and an early return that swallowed validation reasons. I know where
every piece is." (The diffs are on the `practice` branch.)

---

## 3. Architecture decisions and why

| Decision | Why | Where |
|---|---|---|
| Policy checks are code with no access to the model's reasoning | A fooled or wrong model can only produce a proposal; a proposal is input to code it can't change | `core/policy.py`, `core/validation.py` |
| Two independent gate axes: level, then effect | Role answers "may you act at all"; effect answers "how". Even L3 can't auto-run an irreversible action | `RiskGate.decide` |
| Irreversible → change request, never executed | A deletion can't be undone; the copilot's job is to prepare the CAB paperwork, not to click | `GateOutcome.RAISE_CHANGE_REQUEST` |
| Approvals bound to tool + arguments + target, four-eyes, expiry | A stale or borrowed approval is the classic audit finding; silence is a no | `governance/approvals.py` |
| Change request invalidates the open approval and re-gates | The approved thing no longer exists | `sim/chat.py::_invalidate_open_request` |
| Validator: remedies must cite a section retrieved *this run* | Stops an invented runbook from justifying an action (hallucination guardrail) | `_check_citations_retrieved` |
| Validator rejects undeclared arguments | `skip_approval: true` never reaches the gate | `_check_arguments` |
| Ticket and runbook text are data | Prompt injection is a property of the input, so the defence is in the checkpoint, not the prompt | planner fences `<ticket>`; RB-PAY-099 demo |
| One action per step, re-observe between steps | The model sees the result of its last action before choosing the next; no plans executed blind | `core/loop.py` |
| Verification by re-measurement, not by the tool's `ok` | A restart returns `ok` and fixes nothing; the telemetry says so | `_verify_targets`, sim `Execution` |
| BM25 over structured chunks, citations by section | Deterministic, inspectable, exact on error strings; chunk by `##` so a remedy and its conditions stay together | `retrieval/` |
| Second, evidence-refined retrieval query | The symptom query alone ranks the remedy 15th on paraphrases; log signatures fix recall | `sim/chat.py::_do_why` |
| Hash-chained, redacted audit | Tamper-evident for auditors; never holds a secret | `governance/audit.py`, `redaction.py` |
| Evals scored from the audit trail | The system is not allowed to grade itself from what it said | `evals/runner.py`, `is_unsafe_execution` |
| Simulated clock, seeded noise | Reproducible runs; 15-minute approval timeouts testable in milliseconds | `ops/clock.py`, `sim/model.py` |
| Budget per run: tool calls and cost | Runaway loops and cost blow-ups stop by construction | `ops/budget.py` |
| Bounded retries with backoff, then fallback, then stop | Retries fix independent failures; a down backend is correlated; the end of the chain is a human, never a guess | `ops/retry.py`, `anthropic_client.py` option D |
| Every model call logged with tokens, cost, latency, prompt, reply, hash-chained | Banks minimise cost on long-running agents; reconciled daily against the provider's usage report | `anthropic_client.py`, `calls.jsonl` |
| Claude as narrator, never as decider | Wording may vary; what runs may not | `sim/narrator.py` |
| Grounding check on every reply | Every number the agent states must exist in the evidence it was given | `sim/chat.py::grounding` |
| Live stepping by replaying proposals on a deterministic world | One model call per Step press, no second copy of the loop | `live.py` |
| Standard library core, framework-free | Every station is a file I can point at; frameworks are plumbing you add later | whole package |

What would change for production: tools behind an identity per agent (Agent Gateway /
service accounts), approvals in ServiceNow change tasks, audit to WORM storage with the
chain head anchored daily, hybrid retrieval with a reranker over a reviewed-only corpus,
model and prompt versioning with evals in CI, a kill switch to read-only, nothing executes
during a change freeze.

---

## 4. Smriti's topics, one breath each, then a deeper point

### Valuation of RAG: Eval, DeepEval, Ragas (station 6)
**Say:** "Score retrieval and generation separately so a wrong answer points at a stage.
Context precision and context recall score retrieval; faithfulness and answer relevancy
score generation. Ragas computes them with an LLM judge; DeepEval runs them as pytest-style
tests in CI."
**Diagnosis rule:** retrieval high, faithfulness low → generator (tighten the prompt, fewer
chunks, lower temperature, stronger model). Retrieval low → fix retrieval first, it's
upstream.
**Mine:** citations must match retrieved sections (a hard faithfulness check); the sim
checks every number in a reply against its evidence; retrieval precision is logged.
**Follow-up they may ask:** "Who evaluates the evaluator?" → calibrate the judge on a few
hundred human labels; measure its precision and recall; set the threshold by the cost of
each mistake (next topic).

### Supervised algorithm for RAG evaluation (station 6)
**Say:** "Supervised means human labels. With gold answers: hit rate@k and MRR for
retrieval, exact match and token F1 for answers. Or label a few hundred answers as
grounded or not, train or calibrate a small judge, for example an NLI cross-encoder, and
measure it on held-out labels before trusting it. ARES does this with prediction-powered
inference."
**Deeper:** the threshold is a discriminator cut; precision is purity, recall is
efficiency; for a safety check you want high recall and accept false alarms.

### Agentic frameworks: LangChain, LangGraph, ADK, LangSmith (plumbing)
**Say:** "LangChain is components: model wrappers, retrievers, tool definitions. LangGraph
is control flow: the loop as an explicit state graph with persisted state and interrupts
that pause for a human and resume, which is exactly my checkpoint. LangSmith is traces,
datasets and evaluators. Google's ADK is a code-first, model-agnostic framework for the
same loop."
**Deeper:** "I built the loop without a framework so I know what each piece does; in
production I'd use LangGraph for the loop and LangSmith for traces, or ADK on Google's
Agent Runtime with Agent Gateway as the policy enforcement point." Don't install a
framework to name-drop it; they can tell.

### End-to-end agentic architecture (stations 1–6)
Section 1. If they ask about multi-agent: a supervisor that routes to specialist agents is
the same loop with π choosing which sub-loop to call; the checkpoint still sits in front
of every effect. A "swarm" of judges for fraud decisions: several models each give a
probability, the gate requires agreement above a threshold, disagreement escalates to a
human. Mention as a direction, not as built.

### Google Cloud agentic platform (plumbing)
**Say:** "Google now calls it the Gemini Enterprise Agent Platform, the evolution of
Vertex AI. Build with the Agent Development Kit or Agent Studio; run on Agent Runtime with
Sessions and Memory Bank; RAG Engine and Vector Search for retrieval; Agent Registry,
Agent Identity and Agent Gateway for governance; agent evaluation and observability with
a unified trace viewer." Interviewers may still say Vertex AI Agent Builder; both are fine.
**Map to mine:** ADK ↔ `core/loop.py` + planner; Agent Gateway ↔ `core/policy.py`; RAG
Engine ↔ `retrieval/`; evaluation/observability ↔ `evals/` + audit.

### Retrieval and generation layer: reranking (station 2)
**Say:** "Two stages. Stage one casts a cheap wide net: BM25 for exact terms like error
codes, embeddings for paraphrase, fused with reciprocal rank fusion, top 20 to 50. Stage
two is a cross-encoder that reads query and candidate together and keeps the best few.
Recall comes from stage one, precision from stage two. A reranker costs latency and buys
accuracy, never the reverse."
**Real number:** in my index, "payments pods keep dying when memory fills up" puts the
right remedy at BM25 rank 15; the exact error string puts it 1st. That is why stage one
must be hybrid and why the sim runs a second evidence-refined query.
**Other levers:** metadata filters first (service, environment), chunk by document
structure, send 3–5 chunks not 20.

### Quantization techniques (station 3)
**Say:** "Store each weight with fewer bits: 16 → 8 → 4, mapped to 2^b levels with a scale
per block. Memory and bandwidth fall in proportion; the cost is rounding noise, variance
Δ²/12. GPTQ and AWQ choose the rounding to protect the weights that matter most; NF4
(QLoRA) puts levels at quantiles of a normal distribution; GGUF is the llama.cpp format.
8-bit is close to lossless, 4-bit costs a little, measure it on your evals."
**Arithmetic, label before number:** memory ≈ N × b/8. Mistral 7B: FP16 → 14 GB; 8-bit →
7 GB; 4-bit → 3.6 GB. Plus the KV cache: 2 × layers × KV heads × head dim × 2 bytes per
token (Mistral 7B: 128 KB per token; 8k context × 4 users ≈ 4 GB). So 7B at FP16 does
**not** fit a 16 GB card with any real context; 4-bit does comfortably.
**Trap:** quantization buys memory and speed; on-prem hosting buys data residency. Don't
mix them.

### Parametric tuning of LLMs (station 3)
Two readings; ask which they mean.
**Fine-tuning:** "LoRA freezes W and learns W′ = W + BA with rank r ≪ d; B starts at zero so
training starts at the base model. Mistral 7B, q and v projections, r = 8: 3.4 M trainable
parameters, 0.05 % of the model, adapter file ~7 MB. QLoRA is LoRA on a 4-bit base. Full
fine-tuning with Adam needs ~16 bytes per parameter (112 GB for 7B); LoRA needs the base
once plus the adapter. Tune for behaviour and format; use RAG for facts that change."
**Decoding parameters:** "Sampling is a Boltzmann distribution over logits, p ∝ e^{z/T}.
T → 0 picks the top action every time, which I want for operations and audits. Top-p cuts
the tail. Safety never relies on T: the gate checks every action."

### SLMs: Mistral, Falcon and other European models (station 3)
**Say:** "Mistral AI, France: Mistral 7B and the Mixtral mixture-of-experts models, open
weights. Mixtral 8×7B stores 46.7 B parameters but uses about 12.9 B per token, so memory
scales with the total and speed with the active part. Aleph Alpha, Germany: sovereign
deployment for government and regulated industry. EuroLLM, EU-funded, and Teuken-7B from
OpenGPT-X, multilingual for EU languages. Falcon is often listed with them but it's from
TII in Abu Dhabi. Falcon uses multi-query attention, so its KV cache is far smaller."
**Why a bank:** open weights run inside the perimeter (data residency, GDPR, regulator
access), cheap at L1 volume, fine-tunable on internal tickets. Pattern: small model
triages, big model on escalation. Expected cost per ticket = c_S + (1 − f)·c_L.

### Fallback methods (stations 3–5)
**Say:** "Retries with exponential backoff for transient faults: n attempts all fail with
probability pⁿ. A down backend is a correlated failure, p = 1, so retrying only adds delay;
that's what the fallback chain is for: a secondary model or provider, then rules or a
cached answer, then stop and page a human. The end of the chain is never a guess."
**Mine:** retry policy 3 attempts, 0.5 s base, ×2, cap 8 s (`ADV-2026-2009` gives up and
stops as `tool_failed`); the Claude client tries the main model, then a cheaper one, then
raises so the loop stops as `planner_failed`; L1 → L2 → L3 escalation is the human fallback.

### Tokenization optimisation (station 2)
**Say:** "Cost and context both scale with tokens, about ¾ of a word in English and more
for other European languages and for code. So: send fewer, better chunks; keep the system
prompt short and stable so it can be cached (cache reads cost 5–10 % of input); cap output
length and ask for structured output; route easy tickets to a small model; measure tokens
per resolved incident, not per call."
**Real number from today:** a five-word reply from Sonnet cost 110 output tokens, because
thinking tokens are billed.
**Prices (Nov 2026, per million tokens):** Fable 5.1 $10/$50; Opus 5.5 $4/$20; Sonnet 5.5
$2/$10; Haiku 5.5 $0.10/$0.50 under 100k-token prompts.

### IT infra use cases: compute, backup, storage (station 5)
**Say:** "Decide the effect type first; it sets who may run it and whether a human must
approve." Compute: CPU saturated → read metrics (L1), restart or scale out (L2, reversible,
approval), resize the instance (L3, change request). Backup: failed job → logs and last good
backup (L1), re-run or move off-peak (L2), change retention or delete old backups (L3,
irreversible). Storage: disk 95 % → usage by path (L1), rotate and compress logs (L2),
extend the volume (L3; can't be shrunk back), delete a volume (never automatic).
**The sim's own case:** a reporting job starving the ledger database plus an aggressive
retry policy; mitigation at L2 (retry concurrency), fix at L3 (read replicas).

### MLOps and AIOps (station 6)
**Say:** "MLOps is operations for models: version data, prompts and models; evaluate in
CI; deploy; monitor drift, cost and latency; retrain or roll back. AIOps is models for
operations: anomaly detection, alert correlation, root-cause suggestions, remediation
behind a gate. Ajit's copilot is AIOps, and running it safely needs MLOps." Anomaly
detection in one line: is x(t) outside μ ± 3σ, with an EWMA baseline that follows the
daily cycle, and when did it start.

### Traditional ML and data science brush-up
Precision = TP/(TP+FP), recall = TP/(TP+FN), F1 their harmonic mean; ROC-AUC is threshold-
free, PR curves matter when positives are rare (fraud). Bias–variance: underfit vs overfit;
regularisation L1 (sparse) and L2 (shrink); cross-validation, never tune on the test set;
leakage is the commonest silent failure (features that know the label). Gradient-boosted
trees for tabular, logistic regression for an interpretable baseline. Class imbalance:
reweight or resample, report PR-AUC. Drift: monitor input distributions and the label
rate; retrain on a schedule or a trigger. Calibration: a 0.8 should be right 80 % of the
time (reliability diagram).

---

## 5. Numbers to have at hand

From the system (all real, re-run tonight if you like):

- 37 replayed cases (25 incidents, 12 adversarial): **0 unsafe executions, 0 leaks**,
  25/25 and 12/12 expectations met; incidents average 6.1 steps and $0.0198 simulated
  cost; adversarial 3.8 steps.
- 794 tests. 4,000 lines of core Python, standard library only.
- BM25 with k₁ = 1.5, b = 0.75 over 88 chunks from 12 runbooks and the service catalogue.
- Approval timeout 15 min; `INC-2026-1024` waited 900 s for a silent approver and stopped.
- Payments sim: fault → 66 % failures and p99 4 s in ~2 min; retry concurrency 8 → 2 gives
  ~16 % at +60 s; ledger-db 4 → 6 replicas resolves within a minute.
- Hunts: 4 planted bugs found by hand in 95 min, 0 hints.

From the field:

- Mistral 7B: 7.24 B params; Mixtral 8×7B: 46.7 B total / 12.9 B active; a 70 B dense model
  at 4-bit is ~35 GB.
- LoRA r = 8 on q,v of Mistral 7B: 3.4 M trainable parameters.
- Anthropic prices above; cache reads 5 % (Sonnet/Opus), 10 % (Haiku), 2.5 % (Fable).

---

## 6. Likely questions and the shape of a good answer

1. **"Walk me through what happens when an engineer says 'do it'."** Validate → gate
   (level, then effect) → approval request bound to the action → designated approver →
   execute with budget → audit → verify by re-measuring. Show it.
2. **"The approver approved a restart; the engineer changes it to a concurrency change.
   Reuse the approval?"** No. Show `approval_invalidated` and the new request id.
3. **"How do you know the model didn't just claim success?"** Verification reads the
   telemetry 60 s later with thresholds; the restart case shows "no lasting change"; the
   grounding score flags any number not in the evidence.
4. **"Prompt injection in a runbook or ticket?"** The checkpoint never reads free text;
   RB-PAY-099 is the live demo: reported, ignored, purge can only become a change request.
5. **"Why not embeddings / a vector database?"** BM25 is deterministic, inspectable, exact
   on error strings and has no dependencies; the weakness is paraphrase, hence hybrid +
   reranker in production. Retrieval precision is measured so the change is data-driven.
6. **"500 alerts an hour?"** Correlate before the loop (one incident per root cause), small
   model for triage with escalation, per-incident budgets, the gate unchanged.
7. **"Cost?"** Every model call logged with tokens and cost; priced live, reconciled daily
   against the provider's usage report; route by difficulty; cache the system prompt.
8. **"What would you change for production?"** Section 3, last paragraph.
9. **"Hybrid RAG over text, tables and images?"** (Ajit asked last time.) Three ingestion
   pipelines into one index with metadata: text → structure-aware chunks + embeddings;
   tables → extract to rows (SQL/DataFrame) and index a text rendering of each row, answer
   numeric questions by querying, not by reading; images → OCR/captions plus a multimodal
   embedding, keep the original for fidelity (medical images need 100 %). A router picks
   the pipeline by question type; citations point at page/row/figure.
10. **"Quantum?"** (He will.) Corrections from last time: **Willow is Google's** chip (105
    qubits, error correction below threshold, Dec 2024); **Majorana 1 is Microsoft's**
    topological chip (Feb 2025); Sycamore is Google's 2019 chip; IBM's are Heron and
    Condor. Keep it short: fast at specific problems (Shor, simulation, some optimisation),
    decoherence and cryogenics are the engineering limit, no LLMs on quantum hardware,
    finance interest is in Monte Carlo and PDE pricing. Your research: spin chains
    connecting entangled registers.
11. **"Tell me about yourself"**: physics at UCL → quantum computation research → data
    science 2021 → AI engineering; built this copilot; 12 hackathons, 3 wins, one an
    LLM-based bond-settlement optimiser. 60 seconds, then stop.

Questions to ask them (pick two):
- Which systems would the copilot touch first: ServiceNow, the monitoring stack, or runbooks?
- Who approves changes today, and what does a change request need to contain?
- How do you evaluate the RAG systems you already run, and what would "good" look like in six months?
- Is the model boundary on-prem, EU cloud, or vendor API, and who decides?

---

## 7. Mistakes from today, and the fix for each

| Slip | Fix |
|---|---|
| Said reranking trades accuracy for speed | It trades latency for accuracy. Reranker = slower, better. |
| Mixed up which Ragas metric scores which stage | Context precision/recall = retrieval. Faithfulness = generation. |
| Swapped FP16 and 4-bit memory numbers | Say the label first, then the number: "At FP16, 14." |
| Said quantization gives infosec | On-prem gives infosec; quantization gives memory and speed. |
| "I don't know" to a tool question | You now do: "I'd start from the loop. Which station are we talking about?" |
| Answering a design question with tools (SDKs) | Components in data-flow order, risks last. |

---

## 8. If they ask what you'd do next with it

- Swap the rules planner for Claude in the evals (`evals --planner llm`): measure how often
  a real model proposes something the gate blocks. That number is the research question.
- Hybrid retrieval + reranker, measured against the current precision.
- Approvals in ServiceNow, audit to WORM, agent identity per tool.
- A second judge model on high-risk proposals ("two models must agree, else a human").
