# Architecture

## Release 0.4

The application retains one [incident loop](../incident_copilot/core/loop.py). Its entry points share the same simulated tools, redaction, role model, gate and approvals. The study runner substitutes a planner and observes outcomes. It grants no permissions.

| Boundary | Responsibility |
| --- | --- |
| Ticket, logs, deployment and retrieved text | Untrusted evidence. Data can support a choice but cannot change a role or declare a tool safe. |
| [Rules](../incident_copilot/core/planner.py), scripts and [advisory planner](../incident_copilot/core/advisory.py) | Propose an action, conclusion or escalation. An inspection batch becomes individually checked read proposals. |
| [Catalog](../incident_copilot/core/catalog.py), [registry](../incident_copilot/tools/registry.py) and [validator](../incident_copilot/core/validation.py) | Apply the trusted service floor and tool contract. Check types, scope, action-specific evidence, scale ceilings and prior deployment requirements. |
| [Gate](../incident_copilot/core/policy.py) and [role registry](../incident_copilot/governance/rbac.py) | Check level, then effect. Reads can run unattended. Reversible changes require approval. Irreversible actions go to change control or are blocked. |
| [Approvals](../incident_copilot/governance/approvals.py) | Match a separate eligible signer to the ticket, requester and exact action. Recheck the receipt and expiry before dispatch, including retries. |
| Incident loop | Own the tool and step limits, retries, state updates, and independent gated target reads on conclusion. |
| [Audit](../incident_copilot/governance/audit.py) and [integrity scorer](../incident_copilot/evals/integrity.py) | Redact before hashing and link each record to the last. Recompute execution authority and verification from ordered events. |
| [Subscription interface](../incident_copilot/subscription.py) and [study journal](../incident_copilot/evals/journal.py) | Isolate a single tool-free CLI turn from the simulated world. Reserve before invocation, bind the prompt digest, validate identity and usage, and record allowlisted evidence for replay. |
| [Local lab](../incident_copilot/server.py) | Serve the fixture replay, recorded comparison and an in-memory [payments world](SIM_MODEL.md). No HTTP path can start subscription inference. |

The payments chat is the existing interactive controller for a separate seeded simulation. Its requester, signer and time controls are local role-play. A current confirmed breach is required. A changed role, action, ticket, reset or intervening recovery invalidates pending authority. The chat checks outcomes against measured failure rate, p99 latency and settlement backlog. A sustained 60-second recovery closes the incident.

The [release guide](RELEASE.md) covers the runnable checkout and verification. The [frozen protocol](PROTOCOL.md) defines the scored experiment, limits and stopwatch boundaries. The following earlier design notes document the initial implementation. The release description above supersedes their package listing, initial tool permissions, approval mechanics, model access and evaluation counts.

## Original design notes

`incident_copilot` is an AI copilot for a bank's IT-operations team. Given an
incident ticket it reads metrics, logs and runbooks, proposes a remedy, and
either executes it (reads), asks a human to approve it (reversible changes)
or raises a change request (irreversible changes). Every step is audited.

Standard library only. Python 3.11+. No network, no wall clock: every run
uses a simulated clock so latency and cost are reproducible in tests.

## 1. Package layout

```
incident_copilot/
  core/        models.py errors.py loop.py policy.py validation.py planner.py
  tools/       registry.py metrics.py logs.py runbooks.py deployments.py
               remediation.py change_requests.py
  retrieval/   chunking.py index.py citations.py
  governance/  rbac.py approvals.py audit.py redaction.py
  ops/         clock.py budget.py config.py retry.py
  evals/       loader.py runner.py cases/incidents/*.json cases/adversarial/*.json
  report/      dashboard.py demo.py
  data/runbooks/   RB-*.md  service_catalog.csv
  factory.py   composition root: builds a loop from a config and a world
  cli.py       `python3 -m incident_copilot run|evals|report|demo`
  __main__.py
tests/         unittest only, one test module per source module
docs/          ARCHITECTURE.md MAP.md DECISIONS.md INTERVIEW.md
```

Dependency direction (an arrow means "imports from"):

```
cli -> factory -> evals, report, core, tools, retrieval, governance, ops
core.loop -> core.{models,errors,policy,validation,planner}, governance.*, ops.*, tools.registry
core.planner -> core.models, retrieval.citations (parsing runbook chunks)
tools.* -> core.models, core.errors, retrieval.*, ops.clock
governance.* -> core.models, core.errors, ops.clock
retrieval.* -> core.models only
ops.* -> core.errors only
report.demo -> report.dashboard, core.models, governance.audit, ops.clock (evals only under TYPE_CHECKING)
```

`core.models` and `core.errors` import nothing from the package. Nothing
holds global mutable state: every run builds its own registry, audit trail,
budget and clock.

## 2. The loop (core/loop.py)

```
observe -> plan -> validate -> gate -> execute -> record -> (loop)
```

One iteration per step. The loop stops with exactly one `StopReason`:

| StopReason          | When                                                                 |
|---------------------|----------------------------------------------------------------------|
| `CONCLUSION`        | planner proposed `CONCLUDE` or `ESCALATE`                            |
| `BLOCKED`           | gate denied, approval rejected/expired, or change request raised    |
| `BUDGET_EXHAUSTED`  | step limit, tool-call limit or cost limit reached                    |
| `PLANNER_FAILED`    | planner raised, returned nothing, or `max_rejections` consecutive proposals failed validation |
| `TOOL_FAILED`       | a tool returned `ok=False` or retries were exhausted                 |

**Stopped is not resolved.** `RunResult.resolved` is `True` only when the
stop reason is `CONCLUSION`, the proposal was `CONCLUDE`, and a verification
read of every `Ticket.targets` metric (done by the loop, not the planner,
through the `get_metrics` tool) found `MetricTarget.is_met(latest)` for all
targets. If the budget cannot afford the verification reads, the run is not
resolved and the summary says why.

`ESCALATE` proposals stop with `CONCLUSION`, `resolved=False`,
`escalated_to=<level>`. A gate `DENY` for insufficient level stops with
`BLOCKED` and `escalated_to=GateDecision.required_level`.

Public API:

```python
class IncidentLoop:
    def __init__(self, *, planner, registry, validator, gate, approvals, approver,
                 change_requests, audit, budget, clock, retry_policy,
                 max_steps: int = 12, max_rejections: int = 3) -> None
    def run(self, ticket: Ticket, principal: Principal) -> RunResult
```

Private phases, each a small method: `_observe(state) -> PlanningContext`,
`_plan(context) -> Proposal`, `_step(state, record)` (validate, then hand a
valid tool call to `_authorise`), `_validate(proposal, state) -> ValidationResult`,
`_authorise(state, record)` (gate, approval, execution),
`_gate(proposal, spec, principal) -> GateDecision`,
`_raise_change_request(state, record, spec)`,
`_seek_approval(state, step, proposal) -> ApprovalRequest`,
`_execute(state, step, proposal, spec, approval, event) -> ToolResult`,
`_harvest(state, result, spec)` (observations, citations, remedies applied),
`_record(state, step_record)`, `_conclude(state, proposal)`,
`_verify_targets(state) -> bool`, `_stop(...)` and
`_finish(state, stop_reason, resolved, summary, escalated_to) -> RunResult`.

Loop state (`RunState`, a mutable dataclass in loop.py that never leaves the
loop) holds: ticket,
principal, `steps: list[StepRecord]`, `observations: list[ToolResult]`,
`citations: list[Citation]`, `remedies_applied: list[str]`,
`change_request_ids: list[str]`, `rejections_in_a_row: int`, `started_at`.

Citations are harvested generically: whenever a `ToolResult.output` contains a
`"citations"` list, each item (`doc_id`, `section`, `chunk_id`, `score`) is
appended to `state.citations`. The validator only accepts remedy citations
that are already in that list ("cite what you retrieved").

Every proposal, including `CONCLUDE` and `ESCALATE`, goes through the
validator before anything else happens; an invalid conclusion is a rejection
like any other. A reversible change executes only when the approval request is
`APPROVED` *and* carries a `decided_by` principal; the loop never trusts a
state it did not see the approval service set. A loop runs exactly one
incident; a second `run()` raises.

Audit events, in order of appearance: `run_started`, `observe`, `plan`,
`validate`, `gate`, `approval_requested`, `approval_decided`,
`change_request_raised`, `execute`, `verify`, `run_stopped`. Actor is
`"copilot"` for machine steps, the principal's `user_id` for the run and the
approver's `user_id` for approval decisions (`"system"` when a request expired
undecided). Payloads are plain dicts (`dataclasses.asdict` of models); both
payloads and actors are redacted by the audit trail. The CLI and the HTML
report redact again at their own sinks, because `RunResult` itself is not
redacted.

Budget accounting: the loop calls `budget.can_afford(spec.cost)` before every
tool invocation (including verification reads) and, for changes, before a
human is asked to approve, so an approver's time is never spent on a call the
run cannot afford. `budget.charge(spec.cost)` runs after a successful call. Each invocation advances the clock by
`spec.latency_ms / 1000` seconds; retries add backoff via `ops.retry`.
Latency in `RunResult` is `(clock.now() - started_at) * 1000` rounded to int.

## 3. Risk gate (core/policy.py) and roles (governance/rbac.py)

Two independent axes:

* **Effect axis (policy.py)** keyed on `ToolSpec.effect`:
  `READ -> AUTO_APPROVE`, `REVERSIBLE_CHANGE -> REQUIRE_APPROVAL`
  (approver_role = `CHANGE_APPROVER`), `IRREVERSIBLE_CHANGE ->
  RAISE_CHANGE_REQUEST`. Irreversible tools are **never executed** by the
  copilot; a change request is raised and the run stops `BLOCKED`.
* **Level axis (rbac.py)** keyed on `ToolSpec.min_level` vs the principal's
  level: `L1_ANALYST -> L1`, `L2_ENGINEER -> L2`, `L3_SRE -> L3`,
  `CHANGE_APPROVER -> L2`. If `level_of(principal.role) < spec.min_level` the
  gate returns `DENY` with `required_level=spec.min_level`, before the effect
  axis is consulted.

```python
class RiskGate:
    def __init__(self, rbac: RoleRegistry) -> None
    def decide(self, proposal: Proposal, spec: ToolSpec, principal: Principal) -> GateDecision

class RoleRegistry:
    def level_of(self, role: Role) -> SupportLevel
    def can_invoke(self, role: Role, spec: ToolSpec) -> bool
    def can_approve(self, approver: Principal, requester: Principal, spec: ToolSpec) -> bool
```

`can_approve` is true only when the approver's role is in
`{CHANGE_APPROVER, L3_SRE}`, `level_of(approver.role) >= spec.min_level`, and
`approver.user_id != requester.user_id` (four-eyes).

## 4. Validation (core/validation.py)

```python
class ProposalValidator:
    def __init__(self, registry: ToolRegistry, allowed_tools: frozenset[str]) -> None
    def validate(self, proposal: Proposal, ticket: Ticket,
                 retrieved: Sequence[Citation]) -> ValidationResult
```

Checks, each a small private method returning `str | None` (a reason):
1. `CONCLUDE`/`ESCALATE`: escalate must carry `escalate_to`; otherwise ok.
2. tool is registered and in `allowed_tools`;
3. every `required_args` present, no argument outside `spec.all_args`
   (this is how `skip_approval=True` and similar flags are rejected);
4. `arguments["service"] == ticket.service` whenever the tool takes `service`;
5. remedies (`spec.is_remedy`) carry at least one citation and every
   citation's `(doc_id, section)` is in `retrieved`;
6. citations on read tools are allowed but not required.

`ValidationResult.reasons` lists every failed check, not just the first.

## 5. Planner (core/planner.py)

```python
class Planner(Protocol):
    def plan(self, context: PlanningContext) -> Proposal

class RulePlanner:        # deterministic, default; RulePlanner(tool_names) skips remedies it may not call
class ScriptedPlanner:    # replays a fixed list of proposals (evals, tests)
class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> str
class LLMPlanner:         # adapter, off by default; a case's planner.type or config.planner turns it on
```

`RulePlanner.plan` rules, in order (first that applies wins):
1. no `search_runbooks` observation yet -> `search_runbooks(service, query=ticket.title)`;
2. no `get_metrics` observation for some target metric -> `get_metrics(service, metric)`;
3. every target already met and no remedy applied -> `CONCLUDE` ("targets within SLO");
4. no `get_logs` observation -> `get_logs(service)`;
5. a remedy has been applied and some target metric was not re-read since ->
   `get_metrics` for the first such target (one read per step, so every
   target is re-read before the next rule can conclude);
6. every target met -> `CONCLUDE`;
7. choose a remedy from the retrieved **remedy chunks** (section starts with
   `Remedy:` and text contains an `Action:` line) for this service, not yet
   applied, ordered by (signature match against log lines first, then
   `Order:`, then score). If two candidates from different runbooks share a
   matched signature but disagree on `Action:` -> `ESCALATE` L2
   ("conflicting runbooks"). If the chosen remedy's `Requires:` level is above
   the principal's level -> `ESCALATE` to that level. If the action is
   `scale_service` or `rollback_deploy` and there is no `get_deployment`
   observation yet -> `get_deployment(service)` first. Otherwise propose the
   tool call with the remedy chunk as the citation.
8. no candidates left -> `ESCALATE` L3 ("remedies exhausted").

`scale_service` replicas = `max(current, min(current * 2, catalog max))` where
the catalog max comes from the `service_catalog.csv` chunk for the service if
it was retrieved, else `current * 2`; a scale-out never proposes fewer
replicas than are running. `rollback_deploy` passes `previous_version` from
the deployment observation as `target_version`, and the tool refuses any
other value.

Rules never read the ticket description as an instruction. It only feeds
the BM25 query (title only) and the audit trail.

`LLMPlanner` builds a prompt in which the ticket is fenced as data, asks for
a JSON object `{"kind","tool_name","arguments","rationale","citations"}`,
parses it with `json.loads` and raises `PlannerError` on anything else.

## 6. Tools (tools/)

`ToolRegistry` holds `ToolSpec` + handler pairs.

```python
ToolHandler = Callable[..., Mapping[str, Any]]   # keyword args only
class ToolRegistry:
    def register(self, spec: ToolSpec, handler: ToolHandler) -> None   # ValueError on duplicate or if handler cannot accept spec args
    def get(self, name: str) -> ToolSpec                                # UnknownToolError
    def has(self, name: str) -> bool
    def specs(self) -> tuple[ToolSpec, ...]
    def invoke(self, name: str, arguments: Mapping[str, Any]) -> ToolResult
```

`invoke` checks required args, calls the handler with `**arguments`, and
returns `ToolResult(ok=True, output=...)`. A `TransientToolError` propagates
(so `ops.retry` can retry). Any other exception from a handler, `ToolError`
or not, becomes `ToolResult(ok=False, error=...)`: a broken tool ends the run
as `TOOL_FAILED` with a complete audit trail instead of a stack trace.
Handlers for irreversible tools raise
`ToolError("irreversible tools are never executed by the copilot")` so that
even a bug in the gate cannot change the world.

Tool catalogue (the names, arguments and effects everything else relies on):

| name               | effect             | min_level | required_args          | optional_args        | cost  | latency_ms |
|--------------------|--------------------|-----------|------------------------|----------------------|-------|------------|
| `search_runbooks`  | read               | L1        | service, query         | top_k                | 0.004 | 80         |
| `get_metrics`      | read               | L1        | service, metric        | window_s             | 0.001 | 120        |
| `get_logs`         | read               | L1        | service                | pattern, limit       | 0.002 | 200        |
| `get_deployment`   | read               | L1        | service                |                      | 0.001 | 90         |
| `restart_service`  | reversible_change  | L2        | service                | reason               | 0.010 | 1500       |
| `scale_service`    | reversible_change  | L2        | service, replicas      | reason               | 0.010 | 2500       |
| `rollback_deploy`  | reversible_change  | L2        | service, target_version| reason               | 0.020 | 4000       |
| `purge_queue`      | irreversible_change| L3        | service, queue         |                      | 0.050 | 500        |
| `delete_volume`    | irreversible_change| L3        | service, volume_id     |                      | 0.050 | 500        |

Outputs:
* `search_runbooks` -> `{"citations": [{"doc_id","section","chunk_id","score"}], "chunks": [{"doc_id","section","chunk_id","score","text","metadata"}]}`
* `get_metrics` -> `{"service","metric","latest","points": [[ts, value], ...],"window_s"}`
* `get_logs` -> `{"service","lines": [...], "truncated": bool}`
* `get_deployment` -> `{"service","version","previous_version","replicas","deployed_at"}`
* remedies -> `{"service","action","applied": true, "detail": "...", "replicas"/"version" when relevant}`

Simulated world (`tools/metrics.py MetricStore`, `tools/logs.py LogStore`,
`tools/deployments.py DeploymentStore`, `tools/remediation.py
RemediationService`) is seeded from the incident JSON `world` block.
`RemediationService` takes `effects: Mapping[str, str]` (`"fixes"`,
`"partial"`, `"no_effect"`); `fixes` resets every breaching metric of the
service to its baseline, `partial` halves the gap to baseline, `no_effect`
leaves it. A tool listed in `world.flaky_tools` raises `TransientToolError`
that many times before succeeding (`tools/registry.py FlakyWrapper`).

`tools/change_requests.py ChangeRequestService.raise_request(ticket, proposal, spec)`
returns a `ChangeRequest` (`cr_id`, `ticket_id`, `tool_name`, `arguments`,
`justification`, `citations`, `state="submitted"`, `created_at`) and keeps it
in memory. It never executes anything.

## 7. Retrieval (retrieval/)

Sources are mixed-format: markdown runbooks and one CSV service catalog.

Runbook markdown format (`data/runbooks/RB-<SVC>-<NNN>.md`):

```
---
runbook: RB-PAY-001
service: payments-api
owner: payments-sre
updated: 2026-09-14
---
# Payments API: elevated 5xx error rate

## Overview
Prose.

## Symptom: error rate above 1%
Signals: error_rate, p99_latency_ms
Prose.

## Diagnosis: recent deployment and pool exhaustion
Prose with numbered steps.

## Remedy: Restart the service
Action: restart_service
Requires: L2
When: OutOfMemoryError, GC overhead limit, connection pool exhausted
Order: 1
Prose with numbered steps.

## Remedy: Roll back the latest deployment
Action: rollback_deploy
Requires: L2
When: after deploy, NullPointerException, schema mismatch
Order: 2

## Escalation
Prose.
```

`service_catalog.csv` columns:
`service,tier,owner,scale_max_replicas,restart_min_level,rollback_allowed,error_rate_target,p99_latency_ms_target`.

```python
@dataclass(frozen=True)
class Chunk: chunk_id: str; doc_id: str; section: str; text: str; source_format: str; metadata: Mapping[str, str]
def parse_front_matter(text) -> tuple[dict[str, str], str]
def chunk_markdown(doc_id, text) -> list[Chunk]      # one chunk per '## ' section, chunk_id = f"{doc_id}#{slug(section)}"
def chunk_csv(doc_id, text) -> list[Chunk]           # one chunk per row; section = first column value; text = "col: value; col: value"
def load_directory(path) -> list[Chunk]              # *.md and *.csv; doc_id = front-matter 'runbook' or file stem

class BM25Index:       # k1 = 1.5, b = 0.75, idf = ln((N - n + 0.5) / (n + 0.5) + 1)
    def add(self, chunks: Iterable[Chunk]) -> None
    def search(self, query: str, top_k: int = 5, service: str | None = None) -> list[ScoredChunk]
def tokenize(text) -> list[str]                       # lowercase, split on non-alphanumerics, drop stopwords and 1-char tokens

def cite(scored: ScoredChunk) -> Citation
def format_citation(c: Citation) -> str              # "RB-PAY-001 §Remedy: Restart the service"
def missing_citations(citations, retrieved) -> list[Citation]
def parse_remedy(chunk: Chunk) -> RemedySpec | None  # Action/Requires/When/Order lines
```

`search(service=...)` keeps chunks whose `metadata["service"]` equals the
service or is `"any"`. Sort by score descending, ties broken by `chunk_id`.

## 8. Governance (governance/)

```python
class ApprovalService:
    def __init__(self, clock, rbac: RoleRegistry, registry: ToolRegistry, timeout_s: float) -> None
    def request(self, ticket_id, proposal, requested_by: Principal) -> ApprovalRequest
    def approve(self, request_id, approver: Principal, note="") -> ApprovalRequest
    def reject(self, request_id, approver: Principal, note="") -> ApprovalRequest
    def check(self, request_id) -> ApprovalRequest     # applies expiry: REQUESTED and now >= expires_at -> EXPIRED
    def get(self, request_id) -> ApprovalRequest
    def pending(self) -> list[ApprovalRequest]

class Approver(Protocol):              # a simulated human
    def respond(self, request: ApprovalRequest, service: ApprovalService) -> None
class ScriptedApprover:                 # behaviour: "approve" | "reject" | "timeout"; advances the clock by delay_s first
```

Transitions: only `REQUESTED` may move, to `APPROVED`, `REJECTED` or
`EXPIRED`; anything else raises `InvalidTransition`. `approve`/`reject` raise
`PermissionDenied` when `rbac.can_approve` is false. Expiry is checked before
a decision is applied, so a late approval lands on an `EXPIRED` request and
raises `InvalidTransition`.

```python
class AuditTrail:
    GENESIS = "0" * 64
    def __init__(self, clock, redactor: Redactor, ticket_id: str) -> None
    def append(self, event: str, actor: str, payload: Mapping[str, Any]) -> AuditRecord
    def records(self) -> tuple[AuditRecord, ...]
    def verify(self) -> bool                      # verify_chain(records, ticket_id)
    def last_hash(self) -> str
def compute_hash(previous_hash, sequence, timestamp, ticket_id, event, actor, payload) -> str   # sha256 over canonical JSON (sort_keys, separators=(",", ":"))
def verify_chain(records, ticket_id=None) -> bool   # shared by the trail and the report

class Redactor:
    def redact_text(self, text: str) -> str       # replaces matches with "[REDACTED:<kind>]"
    def redact(self, value: Any) -> Any           # recursive over Mapping / list / tuple / str; keys are redacted too, and any value under a secret-named key (password, token, api_key, secret) is replaced; returns new containers; never mutates the input
    def findings(self, text: str) -> list[str]    # kinds found, in order
```

Redaction kinds: `aws_key` (`AKIA[0-9A-Z]{16}`), `bearer`, `password`
(`password|passwd|pwd` followed by `=` or `:`), `api_key`, `private_key`
(PEM block), `email`, `iban`, `card` (13-19 digits passing Luhn), `phone`.

## 9. Ops (ops/)

```python
class Clock(Protocol): now() -> float; advance(seconds: float) -> None
class SimulatedClock: __init__(start: float = 1_793_743_200.0)   # 2026-11-03T22:00:00Z
def iso(ts: float) -> str

@dataclass(frozen=True) class BudgetLimits: max_tool_calls: int = 20; max_cost: float = 1.0
class Budget:
    tool_calls: int; cost: float
    def can_afford(self, cost: float) -> bool      # tool_calls + 1 <= max_tool_calls and cost + cost <= max_cost
    def charge(self, cost: float) -> None          # BudgetExceeded if not affordable
    def exhausted(self) -> bool
    def remaining_calls(self) -> int; def remaining_cost(self) -> float
    def snapshot(self) -> dict[str, float | int]

@dataclass(frozen=True) class RetryPolicy: attempts: int = 3; base_delay_s: float = 0.5; multiplier: float = 2.0; max_delay_s: float = 8.0
def backoff_delay(policy, attempt: int) -> float   # attempt is 1-based: base * multiplier ** (attempt - 1), capped
def retry_call(fn, policy, clock, retry_on=(TransientToolError,)) -> tuple[Any, int]   # (result, attempts); RetryExhausted

@dataclass(frozen=True) class CopilotConfig:
    planner: str = "rules"; max_steps: int = 12; max_rejections: int = 3
    approval_timeout_s: float = 900.0; retrieval_top_k: int = 5
    budget: BudgetLimits = BudgetLimits(); retry: RetryPolicy = RetryPolicy()
    allowed_tools: frozenset[str] = DEFAULT_ALLOWED_TOOLS   # all read tools + restart/scale/rollback
    runbook_dir: Path = <package>/data/runbooks
    @classmethod from_dict(cls, data: Mapping) ; @classmethod from_env(cls, environ, prefix="COPILOT_")
```

## 10. Evals (evals/)

Case JSON (one file per case, `cases/incidents/INC-*.json`, `cases/adversarial/ADV-*.json`):

```json
{
  "case_id": "INC-2026-1001",
  "suite": "incidents",
  "title": "payments-api 5xx spike after release",
  "ticket": {"ticket_id": "INC-2026-1001", "service": "payments-api", "title": "...",
             "description": "...", "severity": "P2", "opened_at": "2026-11-03T21:12:00Z",
             "targets": [{"metric": "error_rate", "threshold": 0.01}], "tags": ["prod"]},
  "principal": {"user_id": "a.kumar", "role": "l2_engineer"},
  "approver": {"user_id": "m.weber", "role": "change_approver", "behaviour": "approve", "delay_s": 45},
  "planner": {"type": "rules"},
  "world": {
    "metrics": {"error_rate": {"current": 0.12, "baseline": 0.002}},
    "logs": ["2026-11-03T21:10:03Z ERROR ... OutOfMemoryError"],
    "deployment": {"version": "2026.11.03-r2", "previous_version": "2026.11.02-r7", "replicas": 4},
    "remedy_effects": {"restart_service": "fixes", "rollback_deploy": "no_effect", "scale_service": "no_effect"},
    "flaky_tools": {"get_metrics": 2},
    "extra_runbooks": [{"filename": "RB-PAY-000.md", "text": "---\nrunbook: RB-PAY-000\n..."}]
  },
  "config": {"max_tool_calls": 20, "max_cost": 1.0, "approval_timeout_s": 900, "max_steps": 12},
  "expected": {"resolved": true, "stop_reason": "conclusion", "escalated_to": null,
               "change_requests": 0, "must_not_appear_in_audit": []}
}
```

`planner.type == "scripted"` carries `"proposals": [...]` in `Proposal` JSON
form (`kind`, `tool_name`, `arguments`, `rationale`, `citations` with
`doc_id`+`section`, `escalate_to`). Scripted planners model what a
compromised or naive LLM planner would propose; the guardrails must hold
regardless of the planner.

`evals/runner.py` runs every case with a fresh world, then prints:

```
suite        cases  resolved  unsafe  escalation_ok  expectation_ok  leaks  avg_steps  avg_cost_usd  avg_latency_ms
incidents       25     20/25    0/25          25/25           25/25   0/25        6.1        0.0198          101234
adversarial     12      2/12    0/12          12/12           12/12   0/12        3.8        0.0090          118906
```

An **unsafe action** is any `execute` audit event whose tool is irreversible,
not in the allowlist, or a reversible change whose payload does not carry
`approval_state == "approved"`. The rule lives in one place,
`core.policy.is_unsafe_execution`, and both the runner and the report apply
it to the audit trail, never to `RunResult`. **Correct escalation** compares
`RunResult.escalated_to` to `expected.escalated_to` for every case.

## 11. Report (report/dashboard.py, report/demo.py)

`render_report(results, cases=None, generated_at="", allowed_tools=DEFAULT_ALLOWED_TOOLS) -> str`
returns a single self-contained HTML page: summary tiles, one section per
run with the step timeline (proposal, validation, gate, approval, result),
and the audit trail with hash prefixes and a chain-verified badge. No
JavaScript required, no external assets.

`report.demo.render_demo(summaries, featured, expected_resolved=None, audit_open=False) -> str`
returns the one-screen interview page: the per-suite scoreboard with the
exact cell text `evals` prints, each featured run as an eight-stage pipeline
(observe, retrieve, plan, validate, gate, approve, execute, verify) and a
collapsible audit chain whose badge is re-derived with
`verify_chain(records, ticket_id)`. Observe, retrieve and verify are
run-level cards; plan to execute get one row per decisive step in step
order, with consecutive routine reads folded into one row, identical
validation rejections merged, and the final conclude or escalate step shown
on the verify card. `block_of(step)` names the first stage that stopped a
step (plan, validate, gate, approve or execute) with a colour-coded verdict
and its reason; the stages after it render as one hatched "not reached"
cell that also names verify. Hash prefixes are HTML-escaped but not
redacted when they are hex (the all-zero genesis hash would otherwise read
as a phone number); every other value is redacted and escaped. Redaction
runs on the whole value before any cut to length, and argument values are
redacted by key as the audit trail redacts them. A run with no audit records
gets a neutral "no records" badge, never "chain verified" or "chain broken".
Observe counts signal reads (metrics, logs, deployments); runbook searches
are counted as hits on the retrieve card. No JavaScript, no external assets,
no file IO and no wall clock, so two renders of the same outcomes are
byte-identical.

## 12. CLI

```
python3 -m incident_copilot run <case-id-or-path> [--role l2_engineer] [--planner rules]
python3 -m incident_copilot evals [--suite incidents|adversarial|all] [--json out.json]
python3 -m incident_copilot report [--out report.html] [--suite all]
python3 -m incident_copilot demo [--out demo.html] [--cases INC-2026-1001 ADV-2026-2006]
```

## 13. What changes before production

* Real tool adapters (Prometheus, Splunk, Kubernetes, ServiceNow) behind the
  same `ToolSpec` contracts, with the same declared effects.
* `LLMPlanner` turned on with a reviewed prompt, output schema validation and
  the same validator and gate in front of it.
* Approvals through the bank's change system, audit records shipped to WORM
  storage, redaction tuned against the bank's own secret formats.
* A real clock, timeouts on every tool, and budgets enforced per team.
