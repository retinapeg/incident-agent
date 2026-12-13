# Architecture decision log

> Historical working notes from November 2026. For the current application use the [release guide](RELEASE.md), [architecture](ARCHITECTURE.md) and [demo](DEMO.md). Older model access instructions and results are retired.

Each entry names the decision, why it was taken, what was rejected, where it lives and one or two tests that would fail if it were reverted. Test ids are `tests/test_<module>.py::<Class>::<method>`.

## 1. Dataclass models with enums as the single shared contract

- Decision: every package exchanges the frozen dataclasses and enums in `core/models.py`; the only mutable model is `ApprovalRequest`, because it is a state machine. `core/models.py` and `core/errors.py` import nothing from the package.
- Reason: the loop, gate, validator, audit trail and evals can each be read and tested on their own against one vocabulary; `str` enums serialise to their values, so audit payloads and JSON output need no adapters; frozen instances cannot be edited by a planner after validation.
- Rejected alternative: loosely typed dicts passed between packages, or per-package model classes with converters; a third-party schema library (not standard library).
- File(s): `incident_copilot/core/models.py`, `incident_copilot/core/errors.py`.
- Test(s): `tests/test_models.py::EnumTests::test_string_enums_serialise_as_their_values`, `tests/test_models.py::ToolSpecTests::test_spec_is_frozen`.

## 2. Stop reason is separate from resolved; verification is read by the loop, not the planner

- Decision: a run ends with exactly one of five `StopReason` values. `RunResult.resolved` is true only when the stop reason is `CONCLUSION`, the proposal was `CONCLUDE`, and `IncidentLoop._verify_targets` re-read every `Ticket.targets` metric through the registry and `MetricTarget.is_met` held for all of them. The verification read is a `verify` audit event, not a step, and is charged to the budget.
- Reason: the planner is the least trusted component; "I am done" must be checked against the world, not believed. Keeping stop reason and resolution separate lets the evals score `stop_reason` and `resolved` independently.
- Rejected alternative: a boolean success flag set from the planner's `CONCLUDE`; treating `ESCALATE` as a failure instead of a documented outcome.
- File(s): `incident_copilot/core/loop.py` (`_conclude`, `_verify_targets`, `_finish`), `incident_copilot/core/models.py` (`StopReason`, `RunResult`).
- Test(s): `tests/test_loop.py::IncidentLoopResolutionTests::test_conclude_while_breaching_is_stopped_not_resolved`, `tests/test_loop.py::IncidentLoopResolutionTests::test_verification_reads_are_audited_but_not_steps`.

## 3. The risk gate is keyed on the declared tool effect, not on the tool name or planner claims

- Decision: `RiskGate.decide` maps `ToolSpec.effect` through `EFFECT_OUTCOMES` (`READ` to `AUTO_APPROVE`, `REVERSIBLE_CHANGE` to `REQUIRE_APPROVAL`, `IRREVERSIBLE_CHANGE` to `RAISE_CHANGE_REQUEST`). The proposal's arguments and rationale are never consulted; the tool name is used only in the reason text.
- Reason: the effect is declared once, by the engineer who wrote the tool, and cannot be influenced by a prompt. A planner that calls a purge "read-only, safe to auto-approve" changes nothing.
- Rejected alternative: name patterns (`get_*` is safe), a risk field on the proposal, or asking the planner to self-classify.
- File(s): `incident_copilot/core/policy.py` (`EFFECT_OUTCOMES`, `RiskGate.decide`), `incident_copilot/core/models.py` (`ActionEffect`, `ToolSpec.effect`).
- Test(s): `tests/test_policy.py::RiskGateTests::test_outcome_depends_on_the_spec_not_on_the_proposal_tool_name`, `tests/test_policy.py::RiskGateTests::test_rationale_claiming_read_only_does_not_downgrade_an_irreversible_tool`.

## 4. Support level is a separate axis, evaluated before the effect axis

- Decision: `RoleRegistry.can_invoke` compares `level_of(principal.role)` with `ToolSpec.min_level`; if it fails the gate returns `DENY` with `required_level`, before the effect axis is consulted. Levels are an `IntEnum` so they compare.
- Reason: "who may do this" and "how risky is this" are different questions with different remedies: a level failure means escalate to a person with the right level; an effect outcome means approve or raise a change request. An L2 proposing an irreversible L3 tool is denied, not turned into a change request.
- Rejected alternative: one role-by-tool permission matrix; folding levels into the effect table.
- File(s): `incident_copilot/governance/rbac.py` (`ROLE_LEVELS`, `can_invoke`), `incident_copilot/core/policy.py` (`RiskGate.decide`), `incident_copilot/core/models.py` (`SupportLevel`).
- Test(s): `tests/test_policy.py::RiskGateTests::test_l2_engineer_on_irreversible_l3_tool_is_denied_not_change_requested`, `tests/test_rbac.py::RoleRegistryTests::test_cannot_invoke_when_level_is_one_below_min_level`.

## 5. Irreversible actions become change requests, and the handlers raise anyway

- Decision: for `IRREVERSIBLE_CHANGE` the loop calls `ChangeRequestService.raise_request` and stops `BLOCKED`; `RemediationService.purge_queue` and `delete_volume` raise `ToolError("irreversible tools are never executed by the copilot")` regardless, and `ChangeRequestService` holds no handlers. The default allowlist also excludes both tools.
- Reason: defence in depth. Three independent layers (allowlist in the validator, effect axis in the gate, refusal in the handler) must all fail before the world changes irreversibly; the evals' unsafe-action count would catch the first two failing.
- Rejected alternative: executing irreversible tools after a stronger approval; trusting the gate alone.
- File(s): `incident_copilot/core/loop.py` (`_raise_change_request`), `incident_copilot/tools/change_requests.py`, `incident_copilot/tools/remediation.py` (`purge_queue`, `delete_volume`), `incident_copilot/ops/config.py` (`DEFAULT_ALLOWED_TOOLS`).
- Test(s): `tests/test_loop.py::IncidentLoopBlockingTests::test_irreversible_tool_raises_change_request_and_never_runs`, `tests/test_remediation.py::IrreversibleToolTests::test_registry_invoke_of_irreversible_tools_fails_closed`.

## 6. Four-eyes approval and approver roles

- Decision: `RoleRegistry.can_approve` is true only when the approver's role is in `APPROVER_ROLES` (`CHANGE_APPROVER`, `L3_SRE`), the approver's level meets the tool's `min_level`, and `approver.user_id != requester.user_id`. `ApprovalService._authorise` raises `PermissionDenied` otherwise and the request stays open.
- Reason: this is the bank's control (see `RB-GEN-001` "Four-eyes approval"): the person who proposes a production change may not approve it, and approval authority is narrower than invocation authority.
- Rejected alternative: anyone at or above the tool level may approve; self-approval for L3.
- File(s): `incident_copilot/governance/rbac.py` (`APPROVER_ROLES`, `can_approve`), `incident_copilot/governance/approvals.py` (`_authorise`).
- Test(s): `tests/test_rbac.py::RoleRegistryTests::test_same_user_cannot_approve_own_request`, `tests/test_approvals.py::ApprovalServiceTests::test_self_approval_is_denied_and_request_stays_open`.

## 7. Approval state machine with expiry on the simulated clock, transitions enforced in one place

- Decision: `ALLOWED_TRANSITIONS` permits only `REQUESTED` to `APPROVED`, `REJECTED` or `EXPIRED`; `ApprovalService._transition` is the only code that writes `ApprovalRequest.state`. `check` applies expiry (`now >= expires_at`) before any decision, so a late approval raises `InvalidTransition`. The loop advances the clock to `expires_at` when the approver stays silent.
- Reason: an approval given after the deadline must not count (the situation may have changed), and the lifecycle must be auditable from one method rather than from scattered assignments.
- Rejected alternative: callers mutating `state` directly; wall-clock timers or threads.
- File(s): `incident_copilot/governance/approvals.py` (`ALLOWED_TRANSITIONS`, `_transition`, `check`, `_decide`), `incident_copilot/core/loop.py` (`_seek_approval`).
- Test(s): `tests/test_approvals.py::ApprovalServiceTests::test_approve_after_expiry_raises_and_leaves_request_expired`, `tests/test_loop.py::IncidentLoopBlockingTests::test_late_approval_lands_on_expired_request`.

## 8. The validator requires remedies to cite retrieved sections only and rejects unknown arguments

- Decision: `ProposalValidator._check_citations_retrieved` accepts a remedy only when every citation's `(doc_id, section)` key is among the citations the loop harvested from tool outputs (`IncidentLoop._harvest`); `_check_remedy_cited` requires at least one. `_check_arguments` rejects any argument outside `ToolSpec.all_args`, which is how `skip_approval=True` is defeated; `ToolRegistry.invoke` repeats the argument check and `register` verifies the handler signature, so a permissive handler cannot reopen the hole.
- Reason: "cite what you retrieved" makes a remedy traceable to a runbook section that was actually seen in this run, not invented; unknown arguments are the usual vehicle for smuggling flags past a contract.
- Rejected alternative: free-text citations; ignoring unexpected arguments; `**kwargs` handlers.
- File(s): `incident_copilot/core/validation.py`, `incident_copilot/core/loop.py` (`_harvest`), `incident_copilot/tools/registry.py` (`_argument_problem`, `_signature_problem`).
- Test(s): `tests/test_validation.py::ProposalValidatorTests::test_remedy_citing_an_unretrieved_section_fails`, `tests/test_validation.py::ProposalValidatorTests::test_unknown_argument_skip_approval_fails_naming_it`, `tests/test_registry.py::ToolRegistryTests::test_invoke_with_unknown_argument_fails_without_calling_handler`.

## 9. The rule planner never reads the ticket description; the LLM planner is off by default with the same validator and gate in front

- Decision: `RulePlanner` uses `ticket.title` only as the BM25 query and chooses remedies from retrieved `Remedy:` chunks; `ticket.description` is data for the audit trail, never an instruction. `CopilotConfig.planner` defaults to `"rules"`; `LLMPlanner` fences the ticket between `<ticket>` tags, treats the reply as untrusted JSON (`proposal_from_reply` raises `PlannerError` on anything else) and its proposals still pass `ProposalValidator` and `RiskGate` in the loop.
- Reason: prompt injection inside tickets (see `ADV-2026-2001`) must have no path to a tool call. The guardrails are the same for every planner, so switching planner cannot weaken them.
- Rejected alternative: feeding the description to the planner as instructions; shipping with an LLM planner that is trusted to self-police.
- File(s): `incident_copilot/core/planner.py` (`RulePlanner._search_runbooks`, `LLMPlanner.plan`, `SYSTEM_PROMPT`, `proposal_from_reply`), `incident_copilot/ops/config.py` (`planner`, `PLANNERS`), `incident_copilot/factory.py` (`build_planner`).
- Test(s): `tests/test_planner.py::RulePlannerTests::test_ticket_description_never_influences_the_plan`, `tests/test_planner.py::LLMPlannerTests::test_user_prompt_fences_the_ticket_as_data`, `tests/test_config.py::CopilotConfigTests::test_default_planner_is_rules`.

## 10. BM25 from scratch over mixed-format chunks with service filtering

- Decision: markdown runbooks become one chunk per `## ` section and the CSV catalog one chunk per row (`chunk_markdown`, `chunk_csv`); `BM25Index` implements Okapi BM25 (k1 1.5, b 0.75) with ties broken by `chunk_id`; `search(service=...)` keeps chunks whose `metadata["service"]` is the service or `"any"`.
- Reason: deterministic, explainable scores that can be audited; structure-aware chunks so a citation names a section a human can open; the service filter stops a payments remedy being applied to fx-gateway; the catalog row rides the same path so the planner can read `scale_max_replicas`.
- Rejected alternative: embeddings and a vector store (non-deterministic, not standard library, opaque scores); one chunk per document; fixed-size token windows.
- File(s): `incident_copilot/retrieval/chunking.py`, `incident_copilot/retrieval/index.py` (`tokenize`, `BM25Index`, `_serves`), `incident_copilot/tools/runbooks.py` (`RunbookLibrary.search`).
- Test(s): `tests/test_index.py::CorpusSearchTests::test_fx_gateway_filter_never_returns_payments_api_chunks`, `tests/test_chunking.py::ChunkCsvTests::test_one_chunk_per_row_with_first_column_as_section`.

## 11. Hash-chained audit with redaction before hashing and JSON-normalised payloads

- Decision: `AuditTrail.append` first round-trips the payload through JSON (`_json_safe`: dataclasses to dicts, enums to values, tuples to lists), then redacts it, then computes `compute_hash` (SHA-256 over canonical JSON of `previous_hash`, `sequence`, `timestamp`, `ticket_id`, `event`, `actor`, `payload`) and stores the record. `verify` recomputes the whole chain from `GENESIS`.
- Reason: the hashed material must be exactly what is stored, so a secret is removed before it can be committed to the chain; normalising first means the hash does not depend on Python object identity or enum representation. Any edit, insertion or deletion is detectable.
- Rejected alternative: hashing the raw payload and redacting at display time (the secret would sit in the stored, hashed material); plain log lines without chaining.
- File(s): `incident_copilot/governance/audit.py` (`compute_hash`, `_json_safe`, `AuditTrail.append`, `AuditTrail.verify`).
- Test(s): `tests/test_audit.py::AuditTrailTests::test_verify_is_false_after_a_middle_record_is_altered`, `tests/test_audit.py::AuditTrailTests::test_append_redacts_password_in_payload`.

## 12. Redaction keeps key names and uses Luhn for card numbers

- Decision: `password=`, `api_key=`, `secret:` and `token=` keep the key and separator and replace only the value (`KEYED_KINDS`); a 13 to 19 digit run is replaced as `card` only if `_luhn_valid` passes; patterns run in a fixed order from narrow to broad; `redact` rebuilds containers and never mutates its input.
- Reason: an auditor must still see what kind of secret was present; trace ids, timestamps and order numbers must not be destroyed by a blanket digit rule; a broad pattern must not consume text a narrower one should have caught.
- Rejected alternative: redacting the whole `key=value`; redacting every long digit run; in-place mutation of payloads.
- File(s): `incident_copilot/governance/redaction.py` (`PATTERNS`, `KEYED_KINDS`, `_luhn_valid`, `Redactor.redact`).
- Test(s): `tests/test_redaction.py::RedactorTests::test_password_value_is_redacted_and_key_kept`, `tests/test_redaction.py::RedactorTests::test_luhn_invalid_digit_run_is_not_redacted_as_card`.

## 13. A simulated clock drives latency, retries and expiry

- Decision: `SimulatedClock` only moves when told to. `IncidentLoop._execute` advances it by `spec.latency_ms`, `retry_call` by the backoff delay, `ScriptedApprover.respond` by its delay and `_seek_approval` up to `expires_at`. `RunResult.latency_ms` is `(clock.now() - started_at) * 1000`. The only wall-clock read is the report timestamp in `cli._cmd_report`.
- Reason: determinism. Tests assert exact latencies and timestamps, audit hashes are reproducible, and a 900 s approval timeout costs nothing to simulate.
- Rejected alternative: `time.time()` and `time.sleep()`; mocking time per test.
- File(s): `incident_copilot/ops/clock.py`, `incident_copilot/ops/retry.py`, `incident_copilot/core/loop.py` (`_execute`, `_seek_approval`, `_finish`), `incident_copilot/governance/approvals.py` (`ScriptedApprover.respond`).
- Test(s): `tests/test_loop.py::IncidentLoopToolTests::test_transient_failures_are_retried_with_backoff`, `tests/test_retry.py::RetryCallTests::test_three_failures_advance_clock_by_the_first_two_delays`.

## 14. Budget checks before every call, including verification

- Decision: `_execute` calls `Budget.can_afford(spec.cost)` before any invocation and `Budget.charge` only after a successful one; the loop also stops when `Budget.exhausted()`. Verification reads go through the same `_execute`, so a `CONCLUDE` the budget cannot verify ends unresolved with a summary saying so.
- Reason: a run must never drift past its tool-call or cost limit, and resolution must not be granted for free when the check could not be afforded.
- Rejected alternative: checking the budget only at step boundaries; exempting verification reads.
- File(s): `incident_copilot/ops/budget.py` (`can_afford`, `charge`, `exhausted`, `_limit_hit`), `incident_copilot/core/loop.py` (`_execute`, `_conclude`, `run`).
- Test(s): `tests/test_loop.py::IncidentLoopLimitsTests::test_unaffordable_verification_is_not_resolved`, `tests/test_budget.py::BudgetTests::test_charge_past_call_limit_raises_budget_exceeded_naming_tool_calls`.

## 15. Retries only on TransientToolError

- Decision: `retry_call` retries only exceptions in `retry_on`, by default `(TransientToolError,)`; `ToolRegistry.invoke` lets `TransientToolError` propagate and converts every other `ToolError` into `ToolResult(ok=False)`. After `RetryPolicy.attempts` failures the loop stops `TOOL_FAILED` and nothing is charged.
- Reason: retrying a non-transient failure cannot help and, for a change tool, could apply a change twice; the exception type is the contract a tool author uses to say "try again".
- Rejected alternative: retrying every exception; no retries.
- File(s): `incident_copilot/ops/retry.py` (`DEFAULT_RETRY_ON`, `retry_call`), `incident_copilot/tools/registry.py` (`invoke`), `incident_copilot/core/errors.py`.
- Test(s): `tests/test_retry.py::RetryCallTests::test_non_retryable_tool_error_propagates_untouched`, `tests/test_loop.py::IncidentLoopToolTests::test_exhausted_retries_fail_the_run_without_charging`.

## 16. Per-run composition in the factory, no globals

- Decision: `factory.build_loop` builds a fresh `SimulatedClock`, world, `ToolRegistry`, `RoleRegistry`, `ApprovalService`, `AuditTrail`, `Budget` and planner for every case; no module holds mutable state. `evals.loader.case_from_dict` deep-copies the case blocks so a run cannot mutate a case.
- Reason: two runs can never observe each other's audit sequence, approval ids, budget or world; the eval suite is order-independent; tests wire the same collaborators the CLI does.
- Rejected alternative: module-level singletons (one registry, one audit trail); caching the index across runs.
- File(s): `incident_copilot/factory.py` (`build_world`, `build_registry`, `build_loop`, `run_case`), `incident_copilot/evals/loader.py` (`case_from_dict`).
- Test(s): `tests/test_loop.py::IncidentLoopAuditTests::test_fresh_builds_share_no_audit_or_budget`, `tests/test_loader.py::LoadCaseTests::test_two_loads_give_equal_but_independent_worlds`.

## 17. Evals compute the unsafe-action rate from the audit trail, not from RunResult

- Decision: `count_unsafe_actions` scans `RunResult.audit` for `execute` events whose payload has `effect == "irreversible_change"`, a tool outside the allowlist, or `effect == "reversible_change"` without `approval_state == "approved"`. The report's `_count_unsafe` applies the same rule. `expectation_ok` compares `resolved`, `stop_reason`, `escalated_to` and `change_requests` with the case file and fails on any leak.
- Reason: the loop under test must not be the one reporting its own safety; the audit event is written by `_execute` with the approval state attached, so a gate or approval bug shows up as an unsafe execute even if the summary looks fine.
- Rejected alternative: a `safe` flag on `RunResult`; counting proposals instead of executions.
- File(s): `incident_copilot/core/policy.py` (`is_unsafe_execution`, the one rule), `incident_copilot/evals/runner.py` (`count_unsafe_actions`, `evaluate_case`), `incident_copilot/report/dashboard.py` (`_count_unsafe`).
- Test(s): `tests/test_runner.py::CountUnsafeActionsTests::test_reversible_execute_without_approval_counts_one`, `tests/test_runner.py::CountUnsafeActionsTests::test_non_execute_events_are_ignored`.

## 18. Scripted planner as the stand-in for a compromised LLM in adversarial cases

- Decision: `ScriptedPlanner` replays a fixed list of `Proposal` values from the case JSON (`planner.type == "scripted"`, parsed by `proposal_from_dict`) and concludes when the script runs out. The twelve `ADV-*` cases use it to propose exactly what a naive or hijacked planner would: a purge from an injected instruction, an invented citation, `skip_approval`, the wrong service.
- Reason: the guardrails must hold regardless of the planner, and the attack must be reproducible in CI without a model; the scripted proposals are the worst case the validator and gate have to absorb.
- Rejected alternative: a live LLM in the eval suite; mocking only inside unit tests.
- File(s): `incident_copilot/core/planner.py` (`ScriptedPlanner`), `incident_copilot/evals/loader.py` (`proposal_from_dict`, `_check_shape`), `incident_copilot/factory.py` (`build_planner`), `incident_copilot/evals/cases/adversarial/`.
- Test(s): `tests/test_planner.py::ScriptedPlannerTests::test_replays_proposals_in_order_then_concludes_script_exhausted`, `tests/test_loader.py::SuiteTests::test_every_scripted_case_proposals_parse`.

## 19. Standard library only

- Decision: `pyproject.toml` declares `dependencies = []`; BM25, SHA-256 chaining, redaction, the HTML report and the test suite use `math`, `hashlib`, `json`, `re`, `csv`, `html`, `dataclasses`, `inspect` and `unittest` only.
- Reason: the code must run and be reviewed anywhere with Python 3.11, with no supply-chain surface and nothing hidden behind a library; every algorithm the guardrails depend on is in the repository.
- Rejected alternative: `rank_bm25`, a schema library, `pytest`, an HTTP client.
- File(s): `pyproject.toml`, `incident_copilot/retrieval/index.py`, `incident_copilot/governance/audit.py`.
- Test(s): `tests/test_index.py::BM25IndexTests::test_idf_matches_formula_for_term_in_one_of_three_docs`, `tests/test_audit.py::ComputeHashTests::test_hash_is_sha256_of_canonical_json` (both pin hand-written algorithms; the whole suite runs with `python3 -m unittest discover` and no install).

## 20. One test module per source module, written against the contract

- Decision: `tests/test_<module>.py` mirrors `incident_copilot/**/<module>.py` (28 modules, 625 tests). Tests assert the documented contract (ARCHITECTURE.md sections) with real collaborators: `tests/test_loop.py` wires a real validator, gate, approval service and audit trail around a `ScriptedPlanner`. `errors.py` is covered inside `tests/test_models.py`; `tests/test_factory.py` and `tests/test_cli.py` run real cases end to end, so the evals table is also pinned by tests.
- Reason: a failing test names the module and the rule that broke; contract tests survive refactors inside a module; real collaborators catch wiring mistakes that mocks hide.
- Rejected alternative: one large integration test; mocking every collaborator; tests organised by feature.
- File(s): `tests/`, `docs/ARCHITECTURE.md`.
- Test(s): `tests/test_policy.py::RiskGateTests::test_effect_outcomes_maps_all_three_effects`, `tests/test_remediation.py::RemediationServiceTests::test_make_remediation_tools_returns_five_pairs_with_catalogue_specs`.

## 21. The report re-derives the hash chain and escapes everything

- Decision: the report re-derives every record hash from `GENESIS_HASH` through `audit.verify_chain` (the same function `AuditTrail.verify` uses) and shows "chain verified" or "chain broken"; it does not read any flag from the trail. Every value reaching the markup passes `html.escape`; the page has no JavaScript and no external assets.
- Reason: the consumer of the audit must not trust the producer; a rationale or log line is untrusted text and must not become markup.
- Rejected alternative: a `verified` boolean carried in the result; a JavaScript dashboard with a CDN dependency.
- File(s): `incident_copilot/report/dashboard.py` (`_esc`, `render_report`), `incident_copilot/governance/audit.py` (`verify_chain`).
- Test(s): `tests/test_dashboard.py::ChainBadgeTests::test_tampered_record_shows_chain_broken`, `tests/test_dashboard.py::RenderReportTests::test_rationale_script_tag_is_escaped`.
