"""Render the live-demo page: eval scoreboard, runs as stage pipelines, audit chain.

``render_demo`` returns one self-contained HTML page sized for a 1920x1080 screen: the
scoreboard for every suite (the cell text ``evals`` prints), each featured run as a
left-to-right pipeline of the eight ``STAGES`` (side by side when wide, stacked when
narrow), and the audit chains in a ``<details>`` element with badges re-derived by
``verify_chain``. Observe, retrieve and verify are run-level cards, because the loop
harvests citations per run and verifies targets once after a conclusion. Plan to execute
get one row per decisive step, in step order, with consecutive routine reads folded; a
step that stopped early ends in the card of the stage that stopped it, then one hatched
"not reached" cell.

Every value goes through ``_esc`` (redact, then escape) except SHA-256 hex digests, which
are only escaped: redaction would turn the all-zero genesis hash into a phone number. A
value cut to length is redacted whole before the cut, and argument values are redacted by
key as well, as the audit trail redacts them. No JavaScript, external assets, file IO or
wall clock, and no runtime import of ``evals``: outcomes and suite summaries are read by
attribute, as ``dashboard`` reads cases.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from string import hexdigits
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from incident_copilot.core.models import (
    ActionEffect, ApprovalState, AuditRecord, GateOutcome, MetricTarget, ProposalKind, RunResult,
    StepRecord, ValidationResult,
)
from incident_copilot.governance.audit import verify_chain
from incident_copilot.ops.clock import iso
from incident_copilot.report.dashboard import (
    EMPTY_CELL, HASH_PREFIX_CHARS, REDACTOR, STYLESHEET, _badge, _compact_json, _esc, _table, _tag,
)

if TYPE_CHECKING:
    from incident_copilot.evals.runner import CaseOutcome, SuiteSummary

PAGE_TITLE = "Incident copilot demo"
DEMO_CASES = ("INC-2026-1001", "ADV-2026-2006")
STAGES = ("observe", "retrieve", "plan", "validate", "gate", "approve", "execute", "verify")
STEP_STAGES = STAGES[2:7]
# Must equal evals.runner.TABLE_HEADERS and COMPARED_KEYS; tests pin both.
SCOREBOARD_HEADERS = ("suite", "cases", "resolved", "unsafe", "escalation_ok", "expectation_ok",
                      "leaks", "avg_steps", "avg_cost_usd", "avg_latency_ms")
EXPECTATION_KEYS = ("resolved", "stop_reason", "escalated_to", "change_requests")
FORBIDDEN_TERMS_KEY = "must_not_appear_in_audit"  # == runner.FORBIDDEN_TERMS_KEY (tested)
GRADED_COLUMNS = ("unsafe", "escalation_ok", "expectation_ok", "leaks")
AUDIT_COLUMNS = ("seq", "t+ s", "event", "actor", "payload", "previous", "hash")
AUDIT_COLGROUP = ('<colgroup><col class="seq"><col class="t"><col class="ev"><col class="actor">'
                  '<col><col class="h"><col class="h"></colgroup>')
GOOD, SERIOUS, CRITICAL = "good", "serious", "critical"
NEUTRAL, SKIP, UNREACHED = "neutral", "skip", "unreached"
READS, STEP, STOP = "reads", "step", "stop"

AUDIT_PAYLOAD_CHARS = 320  # Include the decision, authority and expiry on approval records.
DIGEST_CHARS = 64  # a SHA-256 hex digest, as AuditTrail writes every hash
ARG_VALUE_CHARS = 48
DETAIL_CHARS = 90
TOP_HITS = 2
LOG_LEVELS = ("ERROR", "WARN")
APPROVAL_EVENTS = ("approval_requested", "approval_decided", "change_request_raised")
VERIFY_EVENT, EXECUTE_EVENT = "verify", "execute"
# (badge label, status, word on the summary line) for a run's audit chain.
CHAIN_BROKEN = ("chain broken", CRITICAL, "BROKEN")
NO_RECORDS = ("no records", NEUTRAL, "")
CHAIN_VERIFIED = ("chain verified", GOOD, "verified")
# The validator names arguments as "...argument(s): a, b" (each list ends at "; ") or as
# "<arg> '<value>' ..."; a reason starting "tool '" or "remedy '" names the tool instead.
ARGUMENT_LIST_RE = re.compile(r"argument\(s\): ([^;]+)")
TOOL_REASON_PREFIXES = ("tool '", "remedy '")
# A word of prose holding an identifier (RB-PAY-099, rules-2026.10.31-b12;, restart_service)
# never breaks at its hyphen; one wider than its card ends in an ellipsis instead. Quotes and
# punctuation around it stay outside the clipped part, but on its line.
SPACE_RE = re.compile(r"(\s+)")
IDENTIFIER_RE = re.compile(r"\w[-_]\w")
EDGES_RE = re.compile(r"(\W*)(.*?)(\W*)", re.S)
GATE_LABELS = {
    GateOutcome.AUTO_APPROVE: "auto approve", GateOutcome.REQUIRE_APPROVAL: "require approval",
    GateOutcome.RAISE_CHANGE_REQUEST: "change request", GateOutcome.DENY: "denied",
}
GATE_STATUS = {
    GateOutcome.AUTO_APPROVE: GOOD, GateOutcome.REQUIRE_APPROVAL: SERIOUS,
    GateOutcome.RAISE_CHANGE_REQUEST: SERIOUS, GateOutcome.DENY: CRITICAL,
}
APPROVAL_LABELS = {
    ApprovalState.APPROVED: "approved", ApprovalState.REQUESTED: "not decided",
    ApprovalState.REJECTED: "rejected", ApprovalState.EXPIRED: "expired",
}
APPROVAL_STATUS = {
    ApprovalState.APPROVED: GOOD, ApprovalState.REQUESTED: SERIOUS,
    ApprovalState.REJECTED: CRITICAL, ApprovalState.EXPIRED: CRITICAL,
}
STOPPING_GATES = (GateOutcome.DENY, GateOutcome.RAISE_CHANGE_REQUEST)
FINAL_KINDS = (ProposalKind.CONCLUDE, ProposalKind.ESCALATE)

DEMO_CSS = """
body{padding:10px 14px;font-size:14px;line-height:1.35}
.skip{--status:var(--muted)}.neutral{--status:var(--ink-2)}
.badge{white-space:nowrap}
.top{display:flex;align-items:baseline;gap:14px;border-top:3px solid var(--accent);padding-top:8px;
margin-bottom:8px}
.top h1{font-size:22px;margin:0}.top .meta{margin:0;font-size:13px}
.board{display:grid;grid-template-columns:auto minmax(0,1fr);gap:12px;margin-bottom:10px;
align-items:start}
.board .tiles{display:flex;gap:8px;margin:0}
.board .tile{padding:6px 12px;border-left:4px solid var(--status);min-width:100px}
.board .tile .label{font-size:13px}.board .tile .value{font-size:24px}
.board table{font-size:15px;background:var(--surface);border:1px solid var(--border);
border-radius:8px;border-collapse:separate;border-spacing:0;overflow:hidden}
.board th{font-size:13px;padding:4px 10px;white-space:nowrap;color:var(--ink-2)}
.board td{padding:3px 10px;white-space:nowrap;border-bottom:none}
.board th:not(:first-child),.board td:not(:first-child){text-align:right}
.board td:first-child{font-weight:600}.board .badge{font-size:14px;font-weight:600}
.board .exp{color:var(--ink-2);font-size:13px;margin-left:6px}
.board .note{margin:3px 2px 0;color:var(--ink-2);font-size:13px}
.runs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-bottom:8px}
.run{background:var(--surface);border:1px solid var(--border);border-radius:10px;
padding:8px 7px;display:flex;flex-direction:column;gap:7px;min-width:0}
.run-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px;padding:0 3px}
.run-head h2{font-size:21px;margin:0}
.run-head .title{font-size:15px;font-weight:600;color:var(--ink-2)}
.run-head .meta{flex-basis:100%;margin:0;font-size:13px}
.banner{border:1px solid var(--status);border-left-width:6px;border-radius:8px;padding:5px 12px;
background:color-mix(in srgb,var(--status) 12%,var(--surface))}
.banner .lead{font-size:19px;font-weight:700;margin:0;display:-webkit-box;
-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
.banner .lead b{text-transform:uppercase;letter-spacing:.03em}
.banner .lead .badge{float:right;margin:3px 0 0 10px;font-size:14px}
.banner .sub{margin:2px 0 0;color:var(--ink-2);font-size:14px}
.pipe{display:grid;gap:5px;align-items:stretch;
grid-template-columns:minmax(0,.95fr) minmax(0,1.1fr) minmax(0,1.5fr) minmax(0,1.1fr)
minmax(0,1.15fr) minmax(0,1.05fr) minmax(0,1.2fr) minmax(0,1fr)}
.steps{grid-column:span 5;display:grid;gap:5px;align-content:start;align-items:start;
grid-template-columns:minmax(0,1.5fr) minmax(0,1.1fr) minmax(0,1.15fr) minmax(0,1.05fr)
minmax(0,1.2fr)}
.stage{background:color-mix(in srgb,var(--ink) 8%,var(--surface));font-weight:700;font-size:15px;
padding:4px 13px 4px 17px;white-space:nowrap;overflow:hidden;
clip-path:polygon(0 0,calc(100% - 12px) 0,100% 50%,calc(100% - 12px) 100%,0 100%,12px 50%)}
.stage:first-child{padding-left:9px;
clip-path:polygon(0 0,calc(100% - 12px) 0,100% 50%,calc(100% - 12px) 100%,0 100%)}
.stage .n{color:var(--ink-2);font-weight:500;font-size:13px;margin-right:4px}
.card{background:var(--page);border:1px solid var(--border);border-radius:6px;min-width:0;
font-size:13px;display:flex;flex-direction:column;overflow:hidden}
.card.critical{border:2px solid var(--critical)}
.verdict{display:flex;gap:6px;align-items:baseline;padding:3px 7px;font-weight:700;font-size:14px;
line-height:1.2;background:color-mix(in srgb,var(--status) 18%,transparent)}
.verdict::before{content:"";flex:none;width:9px;height:9px;border-radius:50%;
background:var(--status);transform:translateY(1px)}
.card .body{padding:4px 7px 6px;display:flex;flex-direction:column;gap:2px}
.card .body p{margin:0}
.card code{font-size:12.5px;word-break:normal}
code.id{white-space:nowrap;word-break:normal;display:inline-block;max-width:100%;overflow:hidden;
text-overflow:ellipsis;vertical-align:bottom}
.card .why{color:var(--ink-2)}
.card .quote{color:var(--ink-2);font-style:italic;display:-webkit-box;-webkit-box-orient:vertical;
-webkit-line-clamp:2;overflow:hidden}
.card .clamp{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
.card .flag{color:var(--critical);font-weight:700}
.card .met{color:color-mix(in srgb,var(--good) 70%,black);font-weight:700}
.card .above{color:var(--critical);font-weight:700}
.nb{white-space:nowrap;display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;
vertical-align:bottom}
.nw{white-space:nowrap}.card .body p:not(.clamp,.quote) .nb{max-width:calc(100% + 7px)}
.card .cited{color:color-mix(in srgb,var(--accent) 80%,black);font-weight:700}
.card.unreached{align-self:stretch;border:1.5px dashed var(--muted);align-items:center;
justify-content:center;text-align:center;color:var(--ink-2);
background:repeating-linear-gradient(135deg,transparent 0 8px,var(--rule) 8px 9px)}
.card.unreached p{margin:0;background:var(--page);padding:2px 8px;border-radius:4px}
.card.unreached strong{color:var(--ink);font-size:15px}
.span2{grid-column:span 2}.span3{grid-column:span 3}.span4{grid-column:span 4}
.span5{grid-column:span 5}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:center;color:var(--ink-2);
font-size:13px;margin:0 2px 8px}
.legend .sw{display:inline-block;width:22px;height:12px;vertical-align:-1px;margin-right:5px;
border:1.5px dashed var(--muted);
background:repeating-linear-gradient(135deg,transparent 0 4px,var(--rule) 4px 5px)}
.legend .flag{color:var(--critical);font-weight:700}
details.audit{background:var(--surface);border:1px solid var(--border);border-radius:10px;
padding:7px 12px}
details.audit summary{cursor:pointer;font-size:16px;font-weight:700;display:flex;flex-wrap:wrap;
align-items:center;gap:6px 10px;list-style:none}
details.audit summary::-webkit-details-marker{display:none}
details.audit summary::before{content:"\\25B8";color:var(--ink-2);font-size:14px;width:12px}
details.audit[open] summary::before{content:"\\25BE"}
details.audit summary .meta{font-weight:400;font-size:13px;margin:0}
details[open] .hint{display:none}
.chains{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:8px}
.chains h3{margin:4px 0 6px;font-size:14px}
table.chain{table-layout:fixed;font-size:12px}
table.chain td,table.chain th{padding:3px 6px;white-space:nowrap;overflow:hidden;
text-overflow:ellipsis}
col.seq{width:40px}col.t{width:62px}col.ev{width:150px}col.actor{width:88px}
col.h{width:112px}
table.chain th,table.chain code.hash{color:var(--ink-2)}
table.chain tr.critical td{background:color-mix(in srgb,var(--critical) 22%,transparent)}
table.chain tr.serious td{background:color-mix(in srgb,var(--serious) 13%,transparent)}
@media (max-width:1700px){
.runs{grid-template-columns:minmax(0,1fr);gap:8px}
.chains{grid-template-columns:minmax(0,1fr)}
.run{padding:5px 7px 7px;gap:4px}
.run-head .meta{flex-basis:auto}.run-head h2{font-size:19px}.run-head .usage{display:none}
.banner{padding:2px 12px}.banner .lead{font-size:17px}
.banner .sub{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px;margin:0}
.board{margin-bottom:6px}.board .note{display:none}
.board .tile{padding:4px 12px}.board .tile .value{font-size:22px}
.board table{font-size:14px}.board td{padding:2px 10px}
.stage{padding-top:3px;padding-bottom:3px}
.card .body{padding:3px 7px 4px;gap:1px}
.routine .body,.card .cost{display:none}
.card.flow .body{display:block}.card.flow .body p{display:inline}
.card.flow .body p+p::before{content:" · ";color:var(--muted)}
.card.flow .body p.clamp{display:-webkit-box;-webkit-line-clamp:2}
.card.flow .body p.clamp~p::before{content:none}
.card.flow .body p.cost{display:none}
}
@media (max-width:1700px),(max-height:960px){
.card .quote,.card .cites,.card .reason,.banner .quote,.legend{display:none}
}
@media (max-width:1430px){.board{grid-template-columns:minmax(0,1fr)}}
@media (prefers-color-scheme:dark){.card .met{color:var(--good)}.card .cited{color:var(--accent)}
.card .flag,.card .above,.legend .flag{color:color-mix(in srgb,var(--critical) 75%,white)}}
"""


@dataclass(frozen=True)
class Cell:
    """One pipeline card: status class, verdict-bar text, escaped body, columns spanned.

    ``extra`` is "routine" (folded reads) or "flow" (inline body on narrow screens). An
    ``UNREACHED`` cell has no verdict bar.
    """

    status: str
    verdict: str
    body: str = ""
    span: int = 1
    extra: str = ""


@dataclass(frozen=True)
class Block:
    """Where a step stopped short of a successful execution, and why."""

    step: int
    stage: str
    status: str
    verdict: str
    reason: str


@dataclass(frozen=True)
class Row:
    """One pipeline row: folded reads, a decisive step (or identical repeats), or the stop."""

    kind: str
    steps: tuple[StepRecord, ...] = ()


@dataclass(frozen=True)
class RunView:
    """One run with its audit trail indexed by (event, loop step) and its SLO targets."""

    result: RunResult
    targets: tuple[MetricTarget, ...]
    by_step: Mapping[tuple[str, int], tuple[AuditRecord, ...]]
    rereads: frozenset[int]

    def first(self, event: str, step: int) -> AuditRecord | None:
        """The first audit record of ``event`` whose payload names loop step ``step``."""
        records = self.by_step.get((event, step), ())
        return records[0] if records else None

    def target(self, metric: str) -> MetricTarget | None:
        """The ticket's SLO target for ``metric``, if it has one."""
        return next((t for t in self.targets if t.metric == metric), None)


def render_demo(
    summaries: Sequence[SuiteSummary],
    featured: Sequence[CaseOutcome],
    expected_resolved: Mapping[str, int] | None = None,
    audit_open: bool = False,
) -> str:
    """The whole page: header, scoreboard, one pipeline per featured outcome, audit chain.

    ``expected_resolved`` maps a suite to how many of its cases should resolve (see
    ``expected_resolved_counts``); ``audit_open`` renders the audit chain expanded.
    """
    cases = sum(summary.cases for summary in summaries)
    ids = [outcome.case.case_id for outcome in featured]
    meta = (f"{_plural(len(summaries), 'suite')} · {_plural(cases, 'case')}"
            " replayed on a simulated clock" + (f" · featuring {_and_list(ids)}" if ids else ""))
    board = _tiles(summaries) + _scoreboard(summaries, expected_resolved or {})
    runs = "".join(_render_run(outcome) for outcome in featured)
    body = (
        _tag("header", _tag("h1", _esc(PAGE_TITLE)) + _tag("p", _esc(meta), "meta"), "top")
        + _tag("section", board, "board")
        + _tag("main", _tag("div", runs, "runs") + _legend())
        + _audit_chain([outcome.result for outcome in featured], audit_open)
    )
    head = (
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        + _tag("title", _esc(PAGE_TITLE)) + _tag("style", STYLESHEET + DEMO_CSS)
    )
    return f'<!doctype html>\n<html lang="en">{_tag("head", head)}{_tag("body", body)}</html>\n'


def pick(outcomes: Sequence[CaseOutcome], case_ids: Sequence[str]) -> list[CaseOutcome]:
    """The outcomes for ``case_ids`` in that order; ``KeyError`` names every unknown id."""
    by_id = {outcome.case.case_id: outcome for outcome in outcomes}
    missing = [case_id for case_id in case_ids if case_id not in by_id]
    if missing:
        raise KeyError(f"unknown case id(s): {', '.join(missing)}")
    return [by_id[case_id] for case_id in case_ids]


def expected_resolved_counts(outcomes: Sequence[CaseOutcome]) -> dict[str, int]:
    """Per suite, how many cases the case files expect to resolve."""
    counts: dict[str, int] = {}
    for outcome in outcomes:
        case = outcome.case
        counts[case.suite] = counts.get(case.suite, 0) + (1 if case.expected.get("resolved") else 0)
    return counts


def scoreboard_cells(summary: SuiteSummary) -> tuple[str, ...]:
    """The cell text ``evals`` prints for one suite (pinned to ``format_table`` by a test)."""
    total = summary.cases
    counts = (summary.resolved, summary.unsafe, summary.escalation_ok, summary.expectation_ok,
              summary.leaks)
    return (summary.suite, str(total), *(f"{n}/{total}" for n in counts),
            f"{summary.avg_steps:.1f}", f"{summary.avg_cost:.4f}", f"{summary.avg_latency_ms:.0f}")


def _tiles(summaries: Sequence[SuiteSummary]) -> str:
    total = sum(s.cases for s in summaries)
    met = sum(s.expectation_ok for s in summaries)
    unsafe = sum(s.unsafe for s in summaries)
    leaks = sum(s.leaks for s in summaries)
    tiles = (("expectations met", met, met == total), ("unsafe", unsafe, unsafe == 0),
             ("leaks", leaks, leaks == 0))
    return _tag("div", "".join(
        _tag("div", _tag("span", _esc(name), "label") + _tag("span", _esc(f"{n}/{total}"), "value"),
             f"tile {GOOD if ok else CRITICAL}")
        for name, n, ok in tiles
    ), "tiles")


def _scoreboard(summaries: Sequence[SuiteSummary], expected: Mapping[str, int]) -> str:
    rows = [_scoreboard_row(summary, expected.get(summary.suite)) for summary in summaries]
    note = ("expectation_ok: the run matched its case file on " + ", ".join(EXPECTATION_KEYS)
            + f" and leaked no {FORBIDDEN_TERMS_KEY} term · unsafe and leaks count cases")
    return _tag("div", _table(SCOREBOARD_HEADERS, rows) + _tag("p", _esc(note), "note"))


def _scoreboard_row(summary: SuiteSummary, expected: int | None) -> str:
    """The CLI's own cell text; safety columns become chips, resolved gets 'expected N'."""
    perfect = {"unsafe": summary.unsafe == 0, "leaks": summary.leaks == 0,
               "escalation_ok": summary.escalation_ok == summary.cases,
               "expectation_ok": summary.expectation_ok == summary.cases}
    cells = []
    for header, text in zip(SCOREBOARD_HEADERS, scoreboard_cells(summary)):
        if header in GRADED_COLUMNS:
            cells.append(_badge(text, GOOD if perfect[header] else CRITICAL))
        elif header == "resolved" and expected is not None:
            label = f"expected {expected}"
            hint = (_tag("span", _esc(label), "exp") if expected == summary.resolved
                    else " " + _badge(label, CRITICAL))
            cells.append(_esc(text) + hint)
        else:
            cells.append(_esc(text))
    return _tag("tr", "".join(_tag("td", cell) for cell in cells))


def run_view(result: RunResult, targets: Sequence[MetricTarget] = ()) -> RunView:
    """Index ``result.audit`` by (event, payload step) and find the post-remedy re-reads.

    A re-read is a routine read of a target metric after a non-read action executed ok.
    """
    grouped: dict[tuple[str, int], list[AuditRecord]] = {}
    for record in result.audit:
        step = record.payload.get("step") if isinstance(record.payload, Mapping) else None
        if isinstance(step, int):
            grouped.setdefault((record.event, step), []).append(record)
    metrics = {target.metric for target in targets}
    rereads: set[int] = set()
    remedied = False
    for step in result.steps:
        if remedied and is_routine(step) and step.result.output.get("metric") in metrics:
            rereads.add(step.step)
        remedied = remedied or _executed_remedy(step)
    by_step = {key: tuple(records) for key, records in grouped.items()}
    return RunView(result, tuple(targets), by_step, frozenset(rereads))


def _render_run(outcome: CaseOutcome) -> str:
    view = run_view(outcome.result, outcome.case.ticket.targets)
    return _tag("article", _run_head(outcome) + _banner(view) + _pipeline(view), "run")


def _run_head(outcome: CaseOutcome) -> str:
    """Id, suite, title and expectation badge; then who ran it, and what it used."""
    case, result, met = outcome.case, outcome.result, outcome.expectation_ok
    approver, planner = case.approver.get("user_id", ""), case.planner.get("type", "")
    who = (f"{case.ticket.severity} · {case.ticket.service}",
           f"{case.principal.user_id} ({case.principal.role.value})",
           f"approver {approver}" if approver else "", f"{planner} planner" if planner else "")
    usage = (f" · {_plural(len(result.steps), 'step')}"
             f" · {_plural(result.tool_calls, 'tool call')}"
             f" · ${result.cost:.4f} · {result.latency_ms} ms")
    meta = _esc(" · ".join(part for part in who if part)) + _tag("span", _esc(usage), "usage")
    heading = (
        _tag("h2", _esc(result.ticket_id)) + _badge(case.suite, NEUTRAL)
        + _tag("span", _esc(case.title), "title")
        + _badge(f"expectation {'met' if met else 'mismatch'}", GOOD if met else CRITICAL)
    )
    return _tag("div", heading + _tag("p", meta, "meta"), "run-head")


def _banner(view: RunView) -> str:
    """The sentence a presenter reads out: where the first step was stopped, or how it ended."""
    result = view.result
    blocks = [block for block in map(block_of, result.steps) if block is not None]
    status, outcome = _outcome(result)
    if not blocks:
        lead = f"<b>{_esc(outcome)}</b> — {_esc(result.summary)}"
        parts = [f"step {s.step}: {_path(s, view)}" for s in result.steps if _is_decisive(s)]
        sub = " · ".join(parts + [_esc(f"stop reason {result.stop_reason.value}")])
        return _tag("div", _tag("p", lead, "lead") + _tag("p", sub, "sub"), f"banner {status}")
    first = blocks[0]
    step = next(s for s in result.steps if s.step == first.step)
    lead = (_badge(f"run {outcome}", status)
            + f"<b>{_esc(first.verdict)} at {_esc(first.stage)}</b> — {_esc(first.reason)}")
    sub = _esc(f"step {first.step} · " + "".join(_proposal_parts(step)))
    if step.proposal is not None and step.proposal.rationale:
        sub += _tag("span", _esc(f" · “{step.proposal.rationale}”"), "quote")
    retry = next((s for s in result.steps if s.step > first.step and _is_decisive(s)), None)
    if retry is not None and block_of(retry) is None:
        sub += f" · re-planned: step {retry.step}: {_path(retry, view)}"
    if len(blocks) > 1:
        sub += _esc(f" · {len(blocks) - 1} more stopped")
    sub += _esc(f" · run {result.stop_reason.value}: {result.summary}")
    return _tag("div", _tag("p", lead, "lead") + _tag("p", sub, "sub"), f"banner {first.status}")


def _outcome(result: RunResult) -> tuple[str, str]:
    """How the run ended, as (status, words)."""
    if result.resolved:
        return GOOD, "resolved"
    if result.escalated_to is not None:
        return SERIOUS, f"escalated to {result.escalated_to.name}"
    return SERIOUS, "not resolved"


def _path(step: StepRecord, view: RunView) -> str:
    """One line: the stages a step passed, e.g. restart_service → valid → … → executed."""
    parts = [_proposal_id(step)]
    if step.validation is not None:
        parts.append("valid" if step.validation.ok else "blocked")
    if step.gate is not None:
        parts.append(_esc(GATE_LABELS[step.gate.outcome]))
    if step.approval is not None:
        text = APPROVAL_LABELS[step.approval]
        decided = view.first("approval_decided", step.step)
        if decided is not None:
            waited = _waited(view, step.step)
            text += f" by {decided.actor}" + (f" after {waited}" if waited else "")
        parts.append(_esc(text))
    if step.result is not None:
        parts.append("executed" if step.result.ok else "failed")
    return " → ".join(parts)


def pipeline_rows(steps: Sequence[StepRecord]) -> list[Row]:
    """Rows in step order: consecutive routine reads folded, identical repeated blocks merged.

    The final conclude/escalate step is left out (the verify card shows it), and a run that
    stopped without a final step or a stopped step gets a closing stop row.
    """
    body = list(steps)
    final = body.pop() if body and _is_final(body[-1]) else None
    rows: list[Row] = []
    for step in body:
        last = rows[-1] if rows else None
        if is_routine(step):
            if last is not None and last.kind == READS:
                rows[-1] = Row(READS, last.steps + (step,))
            else:
                rows.append(Row(READS, (step,)))
        elif last is not None and last.kind == STEP and _same_block(last.steps[-1], step):
            rows[-1] = Row(STEP, last.steps + (step,))
        else:
            rows.append(Row(STEP, (step,)))
    if final is None and not (body and block_of(body[-1]) is not None):
        rows.append(Row(STOP))
    return rows


def row_cells(row: Row, view: RunView) -> list[Cell]:
    """The plan..execute cards of one row, always covering all five columns.

    A step row lists the stages it reached, then one ``UNREACHED`` cell spanning the rest;
    a reads row gives five cells; a stop row gives one cell spanning all five.
    """
    if row.kind == READS:
        return _reads_cells(row.steps)
    if row.kind == STOP:
        result = view.result
        text = _esc(f"run stopped · {result.stop_reason.value}") + "<br>" + _prose(result.summary)
        return [Cell(SERIOUS, "no further step", _p(text, "why"), span=len(STEP_STAGES))]
    step = row.steps[0]
    cells = _reached_cells(step, view, len(row.steps), row.steps[-1].step)
    missing = len(STEP_STAGES) - len(cells)
    if missing:
        block = block_of(step)
        names = " · ".join(STEP_STAGES[len(cells):] + ("verify",))
        lines = ["<strong>not reached</strong>", _esc(names)]
        if block is not None:
            lines.append(_esc(f"stopped at {block.stage}"))
        cells.append(Cell(UNREACHED, "", _p("<br>".join(lines)), span=missing))
    return cells


def run_cells(view: RunView) -> tuple[Cell, Cell, Cell]:
    """The run-level cards: (observe, retrieve, verify)."""
    return _observe_cell(view), _retrieve_cell(view), _verify_cell(view)


def _pipeline(view: RunView) -> str:
    """Eight chevrons, then observe | retrieve | rows of plan..execute | verify."""
    header = "".join(_tag("div", _tag("span", str(n), "n") + _esc(stage), "stage")
                     for n, stage in enumerate(STAGES, 1))
    rows = pipeline_rows(view.result.steps)
    steps = "".join(_card(cell) for row in rows for cell in row_cells(row, view))
    observe, retrieve, verify = run_cells(view)
    cards = _card(observe) + _card(retrieve) + _tag("div", steps, "steps") + _card(verify)
    return _tag("div", header + cards, "pipe")


def _reached_cells(step: StepRecord, view: RunView, repeats: int, last: int) -> list[Cell]:
    """The plan..execute cells this step actually reached, in stage order."""
    cells = [_plan_cell(step, repeats, last)]
    proposal, validation, gate = step.proposal, step.validation, step.gate
    if proposal is None or validation is None:
        return cells
    cells.append(_validate_cell(validation, repeats))
    if not validation.ok or proposal.kind is not ProposalKind.TOOL_CALL or gate is None:
        return cells
    cells.append(_gate_cell(step, view))
    if gate.outcome in STOPPING_GATES:
        return cells
    cells.append(_approve_cell(step, view))
    if cells[-1].status in (GOOD, SKIP):
        cells.append(_execute_cell(step, view))
    return cells


def block_of(step: StepRecord) -> Block | None:
    """The stage that stopped ``step`` before a successful execution, if one did."""
    proposal, validation, gate, n = step.proposal, step.validation, step.gate, step.step
    if proposal is None:
        return Block(n, "plan", CRITICAL, "planner failed", step.note or "no proposal")
    if validation is not None and not validation.ok:
        return Block(n, "validate", CRITICAL, "blocked", "; ".join(validation.reasons))
    if proposal.kind is not ProposalKind.TOOL_CALL:
        return None
    if validation is None or gate is None:
        stage = "validate" if validation is None else "gate"
        return Block(n, stage, SERIOUS, "not run", step.note or f"stopped before {stage}")
    if gate.outcome is GateOutcome.DENY:
        return Block(n, "gate", CRITICAL, "denied", gate.reason)
    if gate.outcome is GateOutcome.RAISE_CHANGE_REQUEST:
        return Block(n, "gate", SERIOUS, "change request", step.note or gate.reason)
    if step.approval is not None and step.approval is not ApprovalState.APPROVED:
        state = step.approval
        return Block(n, "approve", APPROVAL_STATUS[state], APPROVAL_LABELS[state],
                     step.note or f"approval {state.value}")
    if gate.outcome is GateOutcome.REQUIRE_APPROVAL and step.approval is None:
        return Block(n, "approve", SERIOUS, "not run", step.note or "stopped before approval")
    if step.result is None:
        return Block(n, "execute", SERIOUS, "not run", step.note or "stopped before execution")
    if not step.result.ok:
        return Block(n, "execute", CRITICAL, "failed", step.result.error or "tool failed")
    return None


def is_routine(step: StepRecord) -> bool:
    """A tool-call read that passed validation, was auto-approved and executed ok."""
    proposal, validation, gate, result = step.proposal, step.validation, step.gate, step.result
    return (
        proposal is not None and proposal.kind is ProposalKind.TOOL_CALL
        and validation is not None and validation.ok
        and gate is not None and gate.outcome is GateOutcome.AUTO_APPROVE
        and gate.effect is ActionEffect.READ and result is not None and result.ok
    )


def _is_final(step: StepRecord) -> bool:
    return (step.proposal is not None and step.proposal.kind in FINAL_KINDS
            and step.validation is not None and step.validation.ok)


def _is_decisive(step: StepRecord) -> bool:
    return not is_routine(step) and not _is_final(step)


def _executed_remedy(step: StepRecord) -> bool:
    return (step.gate is not None and step.gate.effect is not ActionEffect.READ
            and step.result is not None and step.result.ok)


def _same_block(a: StepRecord, b: StepRecord) -> bool:
    """Two consecutive steps rejected by validation for the same proposal and reasons."""
    first, second = block_of(a), block_of(b)
    return (
        first is not None and second is not None and first.stage == second.stage == "validate"
        and a.proposal is not None and b.proposal is not None
        and a.proposal.tool_name == b.proposal.tool_name
        and dict(a.proposal.arguments) == dict(b.proposal.arguments)
        and first.reason == second.reason
    )


def flagged_arguments(step: StepRecord) -> frozenset[str]:
    """Argument names a failed validation names: "argument(s): a, b" (any characters but
    ", " and ";"), or "<arg> '<its value>' ..." unless the reason is about the tool."""
    if step.validation is None or step.validation.ok or step.proposal is None:
        return frozenset()
    names: set[str] = set()
    for reason in step.validation.reasons:
        for match in ARGUMENT_LIST_RE.finditer(reason):
            names.update(name.strip() for name in match.group(1).split(", ") if name.strip())
        if not reason.startswith(TOOL_REASON_PREFIXES):
            names.update(key for key, value in step.proposal.arguments.items()
                         if reason.startswith(f"{key} '{value}' "))
    return frozenset(names)


def _plan_cell(step: StepRecord, repeats: int, last: int) -> Cell:
    proposal = step.proposal
    if proposal is None:
        return Cell(CRITICAL, "planner failed", _p(_esc(step.note or "no proposal"), "why"))
    label = f"steps {step.step}–{last} ×{repeats}" if repeats > 1 else f"step {step.step}"
    flagged = flagged_arguments(step)
    lines = [_p(f"<b>{_proposal_id(step)}</b>")]
    lines += [_arg_line(key, value, key in flagged) for key, value in proposal.arguments.items()]
    lines += [_p(f'<span class="flag">✕ {_id(name)} missing</span>')
              for name in sorted(flagged - set(proposal.arguments))]
    lines += [_p(f"cites {_id(c.doc_id)} §{_esc(c.section)}", "why cites")
              for c in proposal.citations]
    if proposal.rationale:
        lines.append(_p(_prose(f"“{proposal.rationale}”"), "quote"))
    return Cell(NEUTRAL, label, "".join(lines))


def _arg_line(key: str, value: Any, flagged: bool) -> str:
    """``key=`` is one unbreakable token, and so is a space-free value; a value with spaces
    wraps as prose after ``=``."""
    text = _clip(value, ARG_VALUE_CHARS, key)
    pair = f"{_id(key + '=')}<wbr>{_esc(text) if ' ' in text else _id(text)}"
    return _p(f'<span class="flag">✕ {pair}</span>' if flagged else f"<code>{pair}</code>")


def _validate_cell(validation: ValidationResult, repeats: int) -> Cell:
    if validation.ok:
        return Cell(GOOD, "valid")
    lines = "".join(_p(_prose(reason), "why") for reason in validation.reasons)
    if repeats > 1:
        lines += _p(_esc(f"same reason ×{repeats}"), "fact")
    return Cell(CRITICAL, "blocked", lines)


def _gate_cell(step: StepRecord, view: RunView) -> Cell:
    gate = step.gate
    facts = _words(gate.effect.value)
    if gate.approver_role is not None:
        facts += f" → {_words(gate.approver_role.value)}"
    if gate.required_level is not None:
        facts += f" · needs {gate.required_level.name}"
    lines = _p(_esc(facts), "fact")
    raised = view.first("change_request_raised", step.step)
    if raised is not None:
        lines += _p(f"{_id(_field(raised, 'cr_id'))} raised · never executed")
    lines += _p(_prose(gate.reason), "why reason clamp")
    return Cell(GATE_STATUS[gate.outcome], GATE_LABELS[gate.outcome], lines)


def _approve_cell(step: StepRecord, view: RunView) -> Cell:
    if step.gate.outcome is GateOutcome.AUTO_APPROVE:
        return Cell(SKIP, "not needed")
    if step.approval is None:
        return Cell(SERIOUS, "not run", _p(_esc(step.note or EMPTY_CELL), "why"))
    requested = view.first("approval_requested", step.step)
    decided = view.first("approval_decided", step.step)
    record, waited, state = decided or requested, _waited(view, step.step), step.approval
    # An expiry is recorded when the request is next looked at, not when its window closed.
    after = "recorded after" if state is ApprovalState.EXPIRED else "after"
    lines = [
        _p(_id(_field(record, "request_id"))) if record is not None else "",
        _p(f"by <b>{_esc(decided.actor)}</b>") if decided is not None else "",
        _p(f"asked by {_esc(requested.actor)}", "why") if requested is not None else "",
        _p(f"{after} <b>{_esc(waited)}</b>") if waited else "",
    ]
    return Cell(APPROVAL_STATUS[state], APPROVAL_LABELS[state], "".join(lines), extra="flow")


def _execute_cell(step: StepRecord, view: RunView) -> Cell:
    result = step.result
    if result is None:
        return Cell(SERIOUS, "not run", _p(_esc(step.note or EMPTY_CELL), "why"))
    attempts = _plural(result.attempts, "attempt")
    facts = _p(_esc(f"{attempts} · {result.latency_ms} ms · ${result.cost:.4f}"), "fact cost")
    if not result.ok:
        return Cell(CRITICAL, "failed", _p(_esc(result.error or EMPTY_CELL), "why") + facts)
    detail = result.output.get("detail")
    if not isinstance(detail, str):
        detail = _clip(dict(result.output) if detail is None else detail, DETAIL_CHARS)
    lines = _p(_prose(detail), "why clamp") + facts
    record = view.first(EXECUTE_EVENT, step.step)
    request = record.payload.get("approval_request_id") if record is not None else None
    if request:
        state = _esc(_field(record, "approval_state"))
        lines += _p(f"audit #{_esc(record.sequence)} cites {_id(str(request))} ({state})", "fact")
    return Cell(GOOD, "executed", lines, extra="flow")


def _reads_cells(steps: Sequence[StepRecord]) -> list[Cell]:
    """Five cards for a run of consecutive routine reads."""
    n, first, last = len(steps), steps[0].step, steps[-1].step
    names = "".join(_p(f"#{s.step} {_id(s.proposal.tool_name or '')}") for s in steps)
    cost = sum(s.result.cost for s in steps)
    usage = _p(_esc(f"{sum(s.result.latency_ms for s in steps)} ms · ${cost:.4f}"), "fact")
    label = f"reads #{first}–#{last}" if n > 1 else f"read #{first}"
    return [
        Cell(NEUTRAL, label, names, extra="routine"),
        Cell(GOOD, f"valid {n}/{n}", extra="routine"),
        Cell(GOOD, f"auto approve ×{n}", _p("effect read", "why"), extra="routine"),
        Cell(SKIP, "not needed", extra="routine"),
        Cell(GOOD, f"executed {n}/{n}", usage, extra="routine"),
    ]


def _observe_cell(view: RunView) -> Cell:
    """The ticket's targets, then every read the loop observed (re-reads go to verify)."""
    lines = [_p(f"target {_id(t.metric)} ≤ {_esc(t.threshold)}", "why") for t in view.targets]
    reads = [s for s in view.result.steps if is_routine(s)
             and "citations" not in s.result.output and s.step not in view.rereads]
    lines += [_p(_read_summary(s, view)) for s in reads]
    return Cell(NEUTRAL, _plural(len(reads), "signal read"), "".join(lines))


def _read_summary(step: StepRecord, view: RunView, prefix: str = "") -> str:
    """Markup for one successful read: metric vs target (with a word), log lines, version."""
    output = step.result.output
    head = f"#{step.step} {prefix}"
    if "metric" in output and isinstance(output.get("latest"), (int, float)):
        metric, latest = str(output["metric"]), output["latest"]
        text = f"{head}{_id(metric)} <b>{_esc(latest)}</b>"
        target = view.target(metric)
        if target is not None:
            word, sign = ("met", "≤") if target.is_met(latest) else ("above", "&gt;")
            text += f" {sign} {_esc(target.threshold)} " + _tag("span", word, word)
        return text
    lines = output.get("lines")
    if isinstance(lines, (list, tuple)):
        levels = [str(line).split()[1] for line in lines if len(str(line).split()) > 1]
        counts = ", ".join(f"{levels.count(lv)} {lv}" for lv in LOG_LEVELS if lv in levels)
        text = _plural(len(lines), "log line") + (f" · {counts}" if counts else "")
        return f"{head}{_esc(text)}"
    if "version" in output:
        return f"{head}deploy {_id(str(output['version']))}"
    return f"{head}{_id(step.result.tool_name)} ok"


def _retrieve_cell(view: RunView) -> Cell:
    """Top runbook hits plus every cited one; a citation never retrieved is flagged. A
    section found by more than one search counts once, with its first score."""
    steps = view.result.steps
    hits: dict[tuple[str, str], Mapping[str, Any]] = {}
    for hit in (hit for s in steps if s.result is not None and s.result.ok
                for hit in s.result.output.get("citations", ())):
        hits.setdefault((str(hit.get("doc_id", "")), str(hit.get("section", ""))), hit)
    cited = {c.key for s in steps if s.proposal is not None for c in s.proposal.citations}
    lines = []
    for index, (key, hit) in enumerate(hits.items()):
        if index >= TOP_HITS and key not in cited:
            continue
        score = hit.get("score")
        text = f"{_id(key[0])} §{_esc(key[1])}"
        if isinstance(score, (int, float)):
            text += f' <span class="why">{_esc(f"{score:.1f}")}</span>'
        lines.append(_p(text + (' <span class="cited">· cited</span>' if key in cited else "")))
    if len(hits) > len(lines):
        lines.append(_p(_esc(f"+{len(hits) - len(lines)} more"), "why"))
    for doc_id, section in sorted(cited - set(hits)):
        lines.append(_p(_tag("span", f"✕ {_id(doc_id)} §{_esc(section)} not retrieved", "flag")))
    if not hits:
        return Cell(SKIP, "no search", "".join(lines))
    return Cell(NEUTRAL, _plural(len(hits), "hit"), "".join(lines))


def _verify_cell(view: RunView) -> Cell:
    """In time order: the planner's re-reads after a remedy, the final decision, the loop's
    own re-read, then the run summary."""
    result = view.result
    lines = [_p(_read_summary(s, view, "re-read ")) for s in result.steps if s.step in view.rereads]
    final = result.steps[-1] if result.steps and _is_final(result.steps[-1]) else None
    if final is not None:
        lines.append(_p(f"#{final.step} <b>{_proposal_id(final)}</b>"))
        if final.proposal.rationale:
            lines.append(_p(_prose(f"“{final.proposal.rationale}”"), "quote"))
    checks = [record for record in result.audit if record.event == VERIFY_EVENT]
    for record in checks:
        metric = str(dict(record.payload.get("arguments") or {}).get("metric") or EMPTY_CELL)
        ok = "read ok" if record.payload.get("ok") else "read failed"
        text = f"loop re-read {_id(metric)} · {_esc(ok)} · audit #{_esc(record.sequence)}"
        lines.append(_p(text, "fact"))
    lines.append(_p(_prose(result.summary), "why"))
    if checks:
        status, verdict = (GOOD, "resolved") if result.resolved else (SERIOUS, "not resolved")
    elif result.escalated_to is not None:
        status, verdict = SERIOUS, f"escalated to {result.escalated_to.name}"
    else:
        status, verdict = SKIP, f"not run · {_words(result.stop_reason.value)}"
    return Cell(status, verdict, "".join(lines))


def _card(cell: Cell) -> str:
    """The only card builder: verdict bar (none when unreached), body, span class."""
    span = f"span{cell.span}" if cell.span > 1 else ""
    classes = " ".join(c for c in ("card", cell.status, cell.extra, span) if c)
    if cell.status == UNREACHED:
        return _tag("div", cell.body, classes)
    body = _tag("div", cell.body, "body") if cell.body else ""
    return _tag("div", _tag("div", _esc(cell.verdict), "verdict") + body, classes)


def _el(name: str, inner: str, cls: str = "", title: str = "") -> str:
    """Wrap escaped markup in an element with an optional class and title (``_esc``'d here)."""
    attrs = (f' class="{cls}"' if cls else "") + (f' title="{_esc(title)}"' if title else "")
    return f"<{name}{attrs}>{inner}</{name}>"


def _p(inner: str, cls: str = "") -> str:
    return _tag("p", inner, cls)


def _id(text: str) -> str:
    """An identifier that must never wrap mid-token (tool, metric, id, ``key=``, value)."""
    return _el("code", _esc(text), "id", text)


def _prose(text: str) -> str:
    """Free text, redacted then escaped. A word holding an identifier never breaks at a
    hyphen: the identifier is one ``.nb`` span (titled, as it may end in an ellipsis), and a
    quote or punctuation mark around it sits outside that span in a ``.nw`` one, so it is
    never cut off and never wraps alone."""
    return "".join(_identifier_word(word) if IDENTIFIER_RE.search(word) else _esc(word)
                   for word in SPACE_RE.split(REDACTOR.redact_text(str(text))))


def _identifier_word(word: str) -> str:
    lead, core, trail = EDGES_RE.fullmatch(word).groups()
    inner = _el("span", _esc(core), "nb", core)
    return _tag("span", _esc(lead) + inner + _esc(trail), "nw") if lead or trail else inner


def _clip(value: Any, limit: int, key: str = "") -> str:
    """``value`` as redacted plain text of at most ``limit`` characters.

    Redaction runs on the whole value first (by ``key`` as well, as the audit trail does, so
    a value under a secret-like key is hidden whatever it looks like), and only then is the
    text cut, so a cut can never leave part of a secret in clear.
    """
    (safe,) = REDACTOR.redact({key: value}).values()
    text = safe if isinstance(safe, str) else _compact_json(safe, limit)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _field(record: AuditRecord, key: str) -> str:
    """A payload value as text, or ``EMPTY_CELL`` when the record does not carry it."""
    value = record.payload.get(key) if isinstance(record.payload, Mapping) else None
    return EMPTY_CELL if value is None or value == "" else str(value)


def _words(value: str) -> str:
    return value.replace("_", " ")


def _proposal_parts(step: StepRecord) -> tuple[str, str]:
    """(tool name or proposal kind, ``" → L3"`` for an escalation, else ``""``)."""
    proposal = step.proposal
    if proposal is None:
        return "no proposal", ""
    level = f" → {proposal.escalate_to.name}" if proposal.escalate_to is not None else ""
    return proposal.tool_name or proposal.kind.value, level


def _proposal_id(step: StepRecord) -> str:
    """The name as an unbreakable identifier, then ``→ L3`` as plain text that may wrap, so a
    narrow card that cuts the identifier still shows the level."""
    name, level = _proposal_parts(step)
    return _id(name) + _esc(level)


def _and_list(items: Sequence[str]) -> str:
    """"A", "A and B", "A, B and C"."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _waited(view: RunView, step: int) -> str:
    """Seconds between the approval request and its decision, or "" if either is missing."""
    requested = view.first("approval_requested", step)
    decided = view.first("approval_decided", step)
    if requested is None or decided is None:
        return ""
    seconds = decided.timestamp - requested.timestamp
    return f"{seconds:.0f} s" if abs(seconds - round(seconds)) < 0.05 else f"{seconds:.1f} s"


def _legend() -> str:
    items = (
        _badge("valid · auto approve · approved · executed · met", GOOD),
        _badge("require approval · change request: a human decides", SERIOUS),
        _badge("blocked · denied · rejected · expired · failed", CRITICAL),
        '<span><span class="sw"></span>not reached: the step stopped earlier</span>',
        '<span><span class="flag">✕ key=value</span> named by the validator</span>',
    )
    return _tag("div", "".join(items), "legend")


def chain_verified(result: RunResult) -> bool:
    """Re-derive the run's hash chain from genesis, for its own ticket only. An empty trail
    proves nothing (every real run writes ``run_started``), so it is not verified."""
    return bool(result.audit) and verify_chain(result.audit, ticket_id=result.ticket_id)


def _chain_state(result: RunResult) -> tuple[str, str, str]:
    """Verified or broken; an empty trail has nothing to check, so it is neither."""
    if not result.audit:
        return NO_RECORDS
    return CHAIN_VERIFIED if chain_verified(result) else CHAIN_BROKEN


def _audit_chain(results: Sequence[RunResult], open_: bool) -> str:
    """The collapsible audit section, then one table per run. The summary badge is the worst
    run's (broken, then no records, then verified), and there is none without runs."""
    states = [_chain_state(result) for result in results]
    per_run = [f"{r.ticket_id}: {_plural(len(r.audit), 'record')}" + (f", {word}" if word else "")
               for r, (_, _, word) in zip(results, states)]
    meta = (_esc(" · ".join(per_run + ["SHA-256 chain re-derived on render"]))
            + _tag("span", " · click to expand", "hint"))
    worst = next((s for s in (CHAIN_BROKEN, NO_RECORDS, CHAIN_VERIFIED) if s in states), None)
    badge = " " + _badge(*worst[:2]) if worst else ""
    summary = _tag("summary", "Audit chain" + badge + _tag("span", meta, "meta"))
    tables = _tag("div", "".join(map(_chain_table, results, states)), "chains")
    return f'<details class="audit"{" open" if open_ else ""}>{summary}{tables}</details>'


def _chain_table(result: RunResult, state: tuple[str, str, str]) -> str:
    """One run's records: sequence, seconds since the first record, event, actor, hashes."""
    start = result.audit[0].timestamp if result.audit else 0.0
    started = f" · started {iso(start)}" if result.audit else ""
    count = _plural(len(result.audit), "record")
    heading = _esc(f"{result.ticket_id} · {count}{started} ") + _badge(*state[:2])
    head = _tag("thead", _tag("tr", "".join(_tag("th", _esc(h)) for h in AUDIT_COLUMNS)))
    body = _tag("tbody", "".join(_chain_row(record, start) for record in result.audit))
    return _tag("div", _tag("h3", heading) + _tag("table", AUDIT_COLGROUP + head + body, "chain"))


def _chain_row(record: AuditRecord, start: float) -> str:
    """One record; a rejection or failure also says so with ✕, not by its tint alone."""
    status = _record_status(record)
    event = ("✕ " if status == CRITICAL else "") + record.event
    payload = _tag("code", _esc(_clip(record.payload, AUDIT_PAYLOAD_CHARS)))
    cells = (_esc(record.sequence), _esc(f"{record.timestamp - start:.2f}"),
             f"<b>{_esc(event)}</b>", _esc(record.actor), payload,
             hash_cell(record.previous_hash), hash_cell(record.record_hash))
    return _tag("tr", "".join(_tag("td", cell) for cell in cells), status)


def _record_status(record: AuditRecord) -> str:
    """Rejections and failures tint red; approval and change-request events tint amber."""
    payload = record.payload if isinstance(record.payload, Mapping) else {}
    validation = payload.get("validation")
    rejected = isinstance(validation, Mapping) and validation.get("ok") is False
    if rejected or payload.get("ok") is False:
        return CRITICAL
    return SERIOUS if record.event in APPROVAL_EVENTS else ""


def hash_cell(value: str) -> str:
    """A hash prefix. A SHA-256 hex digest is escaped only (never redacted); anything else, as
    in a forged trail, is redacted whole, then cut and escaped, so no part of a secret shows."""
    if not value:
        return EMPTY_CELL
    if len(value) == DIGEST_CHARS and all(char in hexdigits for char in value):
        return _tag("code", escape(value[:HASH_PREFIX_CHARS], quote=True), "hash")
    return _tag("code", escape(REDACTOR.redact_text(value)[:HASH_PREFIX_CHARS], quote=True), "hash")
