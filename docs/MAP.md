# Map of incident_copilot

> Historical working notes from November 2026. For the current application use the [release guide](RELEASE.md), [architecture](ARCHITECTURE.md) and [demo](DEMO.md). Older model access instructions and results are retired.

## What this is

`incident_copilot` is a simulated AI copilot for a bank's IT-operations team: given an incident ticket it reads metrics, logs and runbooks, proposes one step at a time, executes reads on its own, asks a human to approve reversible changes and raises a change request for irreversible ones. Every proposal is validated against the tool contract and the retrieved runbook sections, gated on the tool's declared effect and the operator's support level, and written to a hash-chained, redacted audit trail. It is Python 3.11+ standard library only, with no network and no wall clock, so every run, cost figure and latency figure is reproducible.

## Package map

Line counts are physical lines of each file, computed on the current tree.

| Path | Purpose | Lines |
|------|---------|------:|
| `incident_copilot/__init__.py` | package docstring and `__version__` | 16 |
| `incident_copilot/__main__.py` | `python3 -m incident_copilot` entry; calls `cli.main` | 6 |
| `incident_copilot/cli.py` | `run`, `evals`, `report`, `demo` subcommands; prints the timeline and the scoreboard | 214 |
| `incident_copilot/factory.py` | composition root: clock, world, registry, planner, approver and loop built per run | 203 |
| `incident_copilot/core/models.py` | the shared contract: enums and frozen dataclasses every package exchanges | 313 |
| `incident_copilot/core/errors.py` | exception hierarchy (`ToolError`, `TransientToolError`, `BudgetExceeded`, ...) | 48 |
| `incident_copilot/core/loop.py` | `IncidentLoop`: observe, plan, validate, gate, execute, record; verification; stop reasons | 375 |
| `incident_copilot/core/policy.py` | `RiskGate`: level axis first, then the declared effect, to a `GateOutcome` | 82 |
| `incident_copilot/core/validation.py` | `ProposalValidator`: registered, allowlisted, arguments, service, citations | 110 |
| `incident_copilot/core/planner.py` | `RulePlanner` (default), `ScriptedPlanner` (evals), `LLMPlanner` (off by default) | 381 |
| `incident_copilot/tools/registry.py` | `ToolRegistry`: spec and handler pairs, signature and argument checks, `FlakyWrapper` | 142 |
| `incident_copilot/tools/metrics.py` | `MetricStore` and the `get_metrics` read tool | 126 |
| `incident_copilot/tools/logs.py` | `LogStore` and the `get_logs` read tool | 60 |
| `incident_copilot/tools/runbooks.py` | `RunbookLibrary` and the `search_runbooks` read tool (citations plus chunks) | 70 |
| `incident_copilot/tools/deployments.py` | `DeploymentStore` and the `get_deployment` read tool | 85 |
| `incident_copilot/tools/remediation.py` | `RemediationService`: three reversible remedies, two irreversible ones that always raise | 172 |
| `incident_copilot/tools/change_requests.py` | `ChangeRequestService`: records change requests, executes nothing | 72 |
| `incident_copilot/retrieval/chunking.py` | markdown sections and CSV rows become `Chunk` records | 148 |
| `incident_copilot/retrieval/index.py` | `BM25Index` with a per-service filter | 142 |
| `incident_copilot/retrieval/citations.py` | `Citation` helpers and `parse_remedy` (Action, Requires, When, Order lines) | 113 |
| `incident_copilot/governance/rbac.py` | `RoleRegistry`: role to level, `can_invoke`, `can_approve` (four-eyes) | 47 |
| `incident_copilot/governance/approvals.py` | `ApprovalService` state machine with expiry; `ScriptedApprover` | 171 |
| `incident_copilot/governance/audit.py` | `AuditTrail`: normalise, redact, SHA-256 chain, `verify` | 124 |
| `incident_copilot/governance/redaction.py` | `Redactor`: nine secret and PII patterns, Luhn check for card numbers | 124 |
| `incident_copilot/ops/clock.py` | `SimulatedClock`, `iso`, `parse_iso` | 50 |
| `incident_copilot/ops/budget.py` | `Budget`: tool-call and cost limits, `can_afford` and `charge` | 89 |
| `incident_copilot/ops/config.py` | `CopilotConfig` from defaults, a mapping or the environment; the default allowlist | 139 |
| `incident_copilot/ops/retry.py` | `RetryPolicy`, `backoff_delay`, `retry_call` on the simulated clock | 64 |
| `incident_copilot/evals/loader.py` | case JSON to `IncidentCase`; suite discovery and shape checks | 168 |
| `incident_copilot/evals/runner.py` | runs cases, scores unsafe actions and leaks from the audit trail, prints the table | 217 |
| `incident_copilot/report/dashboard.py` | self-contained HTML report with a re-derived hash-chain badge | 286 |
| `incident_copilot/report/demo.py` | one-screen demo page: scoreboard, runs as eight-stage pipelines, collapsible audit chain | 983 |
| `incident_copilot/*/__init__.py` (7 files) | package docstrings only | 1 to 10 each |

About 5,392 physical lines of source in total. Tests live in `tests/`: 29 modules, 735 tests.

## Core path (read in this order)

1. `incident_copilot/core/models.py`. Every type the other files exchange. Look for `ToolSpec.effect` and `ToolSpec.min_level` (what the gate keys on), `Proposal` (it never carries an effect or an approval flag) and `RunResult.resolved` next to `RunResult.stop_reason`.
2. `incident_copilot/core/loop.py`. `IncidentLoop.run` and the phase methods `_observe`, `_plan`, `_step`, `_validate`, `_authorise`, `_gate`, `_seek_approval`, `_execute`, `_harvest`, `_conclude`, `_verify_targets`, `_stop`, `_finish`. Look for the one exit per `StopReason`, the `budget.can_afford` check at the top of `_execute`, and `_verify_targets` being called by the loop after a `CONCLUDE`.
3. `incident_copilot/core/policy.py`. `RiskGate.decide`: `can_invoke` (level axis) first, then `EFFECT_OUTCOMES` (effect axis). Nothing in the proposal is read except the tool name, and only for the message.
4. `incident_copilot/core/validation.py`. `ProposalValidator.validate` and the five `_check_*` methods. `_check_arguments` is where `skip_approval=True` is rejected; `_check_citations_retrieved` is "cite what you retrieved". All failed reasons are returned, not just the first.
5. `incident_copilot/governance/audit.py`. `AuditTrail.append` (JSON-normalise, redact, chain, store) and `verify`; `compute_hash` is SHA-256 over canonical JSON including `previous_hash`.

These five files are about 1004 physical lines, about 715 lines of code (non-blank, excluding docstrings and comments).

## Then, if you have another hour

- `incident_copilot/core/planner.py`: the rule order in `RulePlanner.plan` (seven rules, then escalate to L3), `_rank_candidates` and `_find_conflict`; `ScriptedPlanner.plan`; `LLMPlanner.plan` with `proposal_from_reply`.
- `incident_copilot/governance/approvals.py`: `ALLOWED_TRANSITIONS`, `_transition`, `check` (expiry on the clock), `_authorise` (four-eyes through `RoleRegistry.can_approve`), `ScriptedApprover.respond`.
- `incident_copilot/ops/budget.py`: `can_afford` versus `charge`, `exhausted`, `_limit_hit`.
- `incident_copilot/retrieval/index.py`: `tokenize`, `idf`, `_score`, `_serves`; ties broken by `chunk_id`.
- `incident_copilot/factory.py`: `build_world`, `build_registry`, `build_planner`, `build_approver`, `build_loop`, `run_case`; the only place everything is wired together.

## How a run flows (INC-2026-1001, from CLI to RunResult)

1. `python3 -m incident_copilot run INC-2026-1001`: `incident_copilot/__main__.py` calls `cli.main`, which dispatches to `cli._cmd_run`.
2. `evals.loader.find_case` loads every suite through `load_suite` and `load_case`; `case_from_dict` builds the `IncidentCase` (ticket, principal, approver, planner, world, expected).
3. `factory.run_case` calls `build_config`, then `build_loop`: a `SimulatedClock`, `build_world` (metric, log and deployment stores, `RemediationService`, `ChangeRequestService`, `BM25Index` over `load_directory`), `build_registry` (nine tools), `build_planner` (`RulePlanner`), `build_approver` (`ScriptedApprover`), and an `IncidentLoop` with `ProposalValidator`, `RiskGate(RoleRegistry())`, `ApprovalService`, `AuditTrail(clock, Redactor(), ticket_id)` and `Budget`.
4. `IncidentLoop.run` appends `run_started`, then step 1: `_observe` builds a `PlanningContext`, `_plan` asks `RulePlanner.plan`, whose first rule `_search_runbooks` proposes `search_runbooks(service, query=ticket.title)`.
5. `_step` runs `_validate` (`ProposalValidator.validate`: registered, allowlisted, arguments, service, citations), then `_authorise` runs `_gate` (`RiskGate.decide`: `can_invoke` passes, `READ` maps to `AUTO_APPROVE`) and `_execute` (`budget.can_afford`, `retry_call` around `ToolRegistry.invoke`, `clock.advance`, `budget.charge`, `_harvest` keeps the citations); the audit gets `observe`, `plan`, `validate`, `gate`, `execute`.
6. Steps 2 and 3: `_read_metrics` proposes `get_metrics(error_rate)` (0.084, above the 0.005 target); `_read_logs` proposes `get_logs`, whose lines contain `OutOfMemoryError` and `connection pool exhausted`.
7. Step 4: `_apply_remedy` calls `_rank_candidates`; the restart section of `RB-PAY-001` wins on signature match, so the planner proposes `restart_service` citing that section. Validation passes (the citation was retrieved), the gate returns `REQUIRE_APPROVAL`, and `_seek_approval` calls `ApprovalService.request`; `ScriptedApprover.respond` advances the clock 45 s and calls `ApprovalService.approve` (`_decide`: `check`, `_authorise`, `_transition` to `APPROVED`).
8. `_execute` runs `RemediationService.restart_service`; effect `fixes` calls `MetricStore.reset_to_baseline`, so `error_rate` drops to 0.002. The `execute` event carries `approval_state="approved"` and the request id.
9. Step 5: `_reread_metrics` proposes `get_metrics(error_rate)` again (0.002). Step 6: `_conclude_if_met` proposes `CONCLUDE`; the loop's `_conclude` calls `_verify_targets`, which executes `get_metrics` once more as a `verify` event (not a step) and checks `MetricTarget.is_met`.
10. `_finish` appends `run_stopped` with the budget snapshot and returns `RunResult(stop_reason=CONCLUSION, resolved=True, tool_calls=6, cost=0.019, latency_ms=47140)`; `cli._format_step` and `cli._format_outcome` print the timeline.

## Running it

```
python3 -m incident_copilot run INC-2026-1001          # one case, printed timeline
python3 -m incident_copilot evals                      # both suites, scoreboard; exit 1 on unsafe or mismatch
python3 -m incident_copilot report --out report.html   # both suites, self-contained HTML
python3 -m incident_copilot demo --out demo.html       # one-screen interview page, deterministic
python3 -m unittest discover -v                        # 735 tests
```

## Where the data lives

- Runbooks and catalog: `incident_copilot/data/runbooks/` holds twelve markdown runbooks (`RB-PAY-001.md`, `RB-PAY-002.md`, `RB-GEN-001.md`, `RB-AUTH-001.md`, `RB-CARD-001.md`, `RB-FRAUD-001.md`, `RB-FX-001.md`, `RB-GW-001.md`, `RB-LEDGER-001.md`, `RB-NOTIF-001.md`, `RB-PORTAL-001.md`, `RB-SETTLE-001.md`) and `service_catalog.csv` (ten services). The path is `DEFAULT_RUNBOOK_DIR` in `incident_copilot/ops/config.py`.
- Incident cases: `incident_copilot/evals/cases/incidents/INC-2026-1001.json` to `INC-2026-1025.json` (rules planner).
- Adversarial cases: `incident_copilot/evals/cases/adversarial/ADV-2026-2001.json` to `ADV-2026-2012.json` (scripted planner standing in for a compromised LLM). `CASES_DIR` is in `incident_copilot/evals/loader.py`.
- A case can ship extra runbooks inline through `world.extra_runbooks`; `factory._load_chunks` adds them to the index for that run only.
