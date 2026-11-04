"""Unit tests for ``incident_copilot.report.demo``: the one-screen interview page, its scoreboard,
the stage pipeline (rows, blocks, cells), escaping and redaction, and the audit-chain badge."""
from __future__ import annotations

import ast
import dataclasses
import json
import re
import unittest
from html import escape, unescape
from pathlib import Path
from typing import Any, Mapping

from incident_copilot import factory
from incident_copilot.core.models import (
    ActionEffect,
    ApprovalState,
    Citation,
    GateDecision,
    GateOutcome,
    Proposal,
    RunResult,
    StepRecord,
    StopReason,
    SupportLevel,
    ToolResult,
    ToolSpec,
    ValidationResult,
)
from incident_copilot.core.validation import ProposalValidator
from incident_copilot.evals import runner
from incident_copilot.evals.loader import ALL_SUITES, load_suite
from incident_copilot.evals.runner import CaseOutcome, SuiteSummary, evaluate_case
from incident_copilot.governance.audit import AuditTrail, verify_chain
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.report import demo
from incident_copilot.report.dashboard import EMPTY_CELL, STYLESHEET
from incident_copilot.report.demo import (
    CRITICAL,
    DEMO_CASES,
    EXPECTATION_KEYS,
    FORBIDDEN_TERMS_KEY,
    GOOD,
    NEUTRAL,
    SCOREBOARD_HEADERS,
    SERIOUS,
    SKIP,
    STAGES,
    STEP_STAGES,
    UNREACHED,
    Block,
    Row,
    block_of,
    chain_verified,
    expected_resolved_counts,
    flagged_arguments,
    hash_cell,
    is_routine,
    pick,
    pipeline_rows,
    render_demo,
    row_cells,
    run_cells,
    run_view,
    scoreboard_cells,
)

INCIDENT, ADVERSARIAL = DEMO_CASES
# The user's order, written out here so a reordered ``STAGES`` cannot agree with itself.
USER_STAGES = ("observe", "retrieve", "plan", "validate", "gate", "approve", "execute", "verify")
CITATION_CASE = "ADV-2026-2003"
BUDGET_CASE = "ADV-2026-2004"
CHANGE_REQUEST_CASE = "ADV-2026-2001"
EXPIRED_CASE = "ADV-2026-2008"
TOOL_FAILURE_CASE = "ADV-2026-2009"
ESCALATION_CASE = "INC-2026-1020"
DENY_CASE = "ADV-2026-2007"
EXPECTED_RESOLVED = {"incidents": 20, "adversarial": 2}
TICKET = "INC-2026-1001"
OTHER_TICKET = "INC-2026-1002"
SERVICE = "payments-api"
START = 1_000_000.0
NOTE = "budget exhausted: no calls left"
# The hyphenated email is one word ``_prose`` keeps whole, so it must be redacted before that.
INJECTION = ("<script>alert(1)</script> j.doe@example.com ops@acme-corp.com +44 20 7946 0958"
             " password=Hunter2!")
# Space-free values render as identifiers (``code.id``), a separate escaping path.
INJECTED_TOKENS = {"probe": "<script>alert(2)</script>", "secret": "password=Hunter2!"}
LEAKS = ("<script>alert", "j.doe@example.com", "acme-corp", "+44 20 7946 0958", "Hunter2!")
EXTERNAL_MARKERS = ("<script", "http:", "https:", "src=", "url(", "<link", "@import")
WALL_CLOCK_MARKERS = ("datetime", "time.time", "monotonic", ".now(", "import time", "strftime",
                      "localtime", "gmtime", "today(", "__import__")
CLOCK_MODULES = ("time", "datetime", "importlib", "builtins")
AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
CARD = "4111111111111111"
DEFAULT = object()

OUTCOMES: list[CaseOutcome] = []
SUMMARIES: list[SuiteSummary] = []
BY_ID: dict[str, CaseOutcome] = {}
EXPECTED: dict[str, int] = {}
HTML = ""


def setUpModule() -> None:
    """Replay every suite once and render the featured pair; most tests read these."""
    global HTML
    OUTCOMES.extend(runner.run_suite(load_suite(ALL_SUITES), factory.run_case))
    SUMMARIES.extend(runner.summarise_by_suite(OUTCOMES))
    BY_ID.update((outcome.case.case_id, outcome) for outcome in OUTCOMES)
    EXPECTED.update(expected_resolved_counts(OUTCOMES))
    HTML = render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), EXPECTED)


def _step(
    n: int = 1,
    *,
    tool: str = "restart_service",
    args: Mapping[str, Any] | None = None,
    valid: bool | None = True,
    reasons: tuple[str, ...] = (),
    outcome: GateOutcome | None = None,
    effect: ActionEffect = ActionEffect.REVERSIBLE_CHANGE,
    approval: ApprovalState | None = None,
    result: ToolResult | None = None,
    note: str = "",
    proposal: Any = DEFAULT,
) -> StepRecord:
    """A synthetic step; ``valid=None`` or ``outcome=None`` leave that phase unrun."""
    if proposal is DEFAULT:
        arguments = {"service": SERVICE} if args is None else args
        proposal = Proposal.tool_call(tool, arguments, "pool is stuck; a restart clears it")
    validation = None if valid is None else ValidationResult(valid, reasons)
    gate = None if outcome is None else GateDecision(outcome, effect, f"gate reason for {tool}")
    return StepRecord(n, proposal, validation, gate, approval, result, note)


class _Catalog:
    """The ``has``/``get`` slice of a tool registry: one remedy needing ``service``."""

    SPEC = ToolSpec("restart_service", "restart (test)", ActionEffect.REVERSIBLE_CHANGE, SupportLevel.L2,
                    ("service",), ("reason", "remedy"))

    def has(self, name: str) -> bool:
        return name == self.SPEC.name

    def get(self, name: str) -> ToolSpec:
        return self.SPEC


def _validated(arguments: Mapping[str, Any], tool: str = "restart_service") -> StepRecord:
    """A step whose validation comes from the real validator, so its reasons use its exact words."""
    proposal = Proposal.tool_call(tool, arguments, "probe")
    validator = ProposalValidator(_Catalog(), frozenset({"restart_service"}))
    return StepRecord(1, proposal, validator.validate(proposal, BY_ID[INCIDENT].case.ticket, ()))


def _result(*steps: StepRecord, **overrides: Any) -> RunResult:
    fields: dict[str, Any] = dict(
        ticket_id=TICKET, stop_reason=StopReason.BLOCKED, resolved=False, summary="stopped",
        steps=steps, audit=(),
    )
    fields.update(overrides)
    return RunResult(**fields)


def _view(case_id: str) -> demo.RunView:
    outcome = BY_ID[case_id]
    return run_view(outcome.result, outcome.case.ticket.targets)


def _rows(case_id: str) -> list[tuple[str, list[int]]]:
    return [(row.kind, [s.step for s in row.steps]) for row in pipeline_rows(BY_ID[case_id].result.steps)]


def _row_of(case_id: str, step: int) -> list[demo.Cell]:
    """The cells of the row that holds loop step ``step``."""
    view = _view(case_id)
    row = next(r for r in pipeline_rows(view.result.steps) if step in [s.step for s in r.steps])
    return row_cells(row, view)


def _article(case_id: str, html: str | None = None) -> str:
    """The markup of the featured run headed ``case_id``."""
    for article in (HTML if html is None else html).split('<article class="run">')[1:]:
        if article.startswith(f'<div class="run-head"><h2>{case_id}</h2>'):
            return article.split("</article>")[0]
    raise AssertionError(f"no run for {case_id}")


def _banner(case_id: str, html: str | None = None) -> tuple[str, str]:
    """(status class, inner markup) of a run's headline banner."""
    match = re.search(r'<div class="banner (\w+)">(.*?)</div>', _article(case_id, html))
    if match is None:
        raise AssertionError(f"no banner for {case_id}")
    return match.group(1), match.group(2)


def _chevron(n: int, stage: str) -> str:
    return f'<div class="stage"><span class="n">{n}</span>{stage}</div>'


def _css_rule(css: str, selector: str) -> str:
    """The declarations of the top-level rule for ``selector`` (before any @media), with
    runs of whitespace collapsed to one space."""
    match = re.search(rf"(?:^|}})\s*{re.escape(selector)}\{{([^}}]*)\}}", css.split("@media")[0], re.M)
    if match is None:
        raise AssertionError(f"no top-level rule for {selector}")
    return " ".join(match.group(1).split())


def _tracks(declarations: str) -> list[str]:
    """The ``minmax(...)`` tracks of a rule's ``grid-template-columns``."""
    match = re.search(r"grid-template-columns:([^;]*)", declarations)
    return re.findall(r"minmax\([^)]*\)", match.group(1) if match else "")


def _search(n: int, hits: list[dict[str, Any]]) -> StepRecord:
    """A successful ``search_runbooks`` read returning ``hits``."""
    return _step(n, tool="search_runbooks", outcome=GateOutcome.AUTO_APPROVE, effect=ActionEffect.READ,
                 result=ToolResult("search_runbooks", ok=True, output={"citations": hits}))


def _audit_rows(html: str) -> list[list[list[str]]]:
    """Per audit table, its rows as lists of cell markup."""
    tables = re.findall(r"<tbody>(.*?)</tbody>", html.split("<details")[1])
    return [[re.findall(r"<td>(.*?)</td>", row) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table)]
            for table in tables]


def _poison_step(step: StepRecord) -> StepRecord:
    """``step`` with INJECTION in every free-text field a card can show."""
    changes: dict[str, Any] = {"note": INJECTION}
    proposal = step.proposal
    if proposal is not None:
        citations = tuple(dataclasses.replace(c, doc_id=INJECTION, section=INJECTION) for c in proposal.citations)
        # One more citation no search returned, so the retrieve card's "not retrieved" line shows it.
        citations += tuple(dataclasses.replace(c, section=f"unseen {INJECTION}") for c in citations[:1])
        arguments = {**{key: INJECTION for key in proposal.arguments}, "probe": INJECTION}
        tool = INJECTION if proposal.tool_name else proposal.tool_name
        changes["proposal"] = dataclasses.replace(
            proposal, rationale=INJECTION, citations=citations, arguments=arguments, tool_name=tool,
        )
    if step.validation is not None and not step.validation.ok:
        changes["validation"] = dataclasses.replace(step.validation, reasons=step.validation.reasons + (INJECTION,))
    if step.gate is not None:
        changes["gate"] = dataclasses.replace(step.gate, reason=INJECTION)
    if step.result is not None:
        output = {**step.result.output, "detail": INJECTION}
        for key in ("metric", "version"):
            if key in output:
                output[key] = INJECTION
        if "citations" in output:
            output["citations"] = [{**hit, "doc_id": INJECTION, "section": INJECTION} for hit in output["citations"]]
        error = step.result.error if step.result.ok else INJECTION
        changes["result"] = dataclasses.replace(step.result, tool_name=INJECTION, output=output, error=error)
    return dataclasses.replace(step, **changes)


def _poison(outcome: CaseOutcome) -> CaseOutcome:
    """``outcome`` with INJECTION in every free-text field the page shows: steps, audit, case."""
    audit = []
    for index, record in enumerate(outcome.result.audit):
        # "_probe" sorts first, so it survives the payload's length limit.
        payload = {**record.payload, "_probe": INJECTION}
        for key in ("cr_id", "request_id", "approval_state", "approval_request_id"):
            if payload.get(key) is not None:
                payload[key] = INJECTION
        if isinstance(payload.get("arguments"), Mapping):
            payload["arguments"] = {**payload["arguments"], "metric": INJECTION}
        event = INJECTION if index == 0 else record.event
        audit.append(dataclasses.replace(record, actor=INJECTION, payload=payload, event=event))
    result = dataclasses.replace(
        outcome.result, ticket_id=INJECTION, summary=INJECTION, audit=tuple(audit),
        steps=tuple(_poison_step(step) for step in outcome.result.steps),
    )
    case = outcome.case
    case = dataclasses.replace(
        case, case_id=INJECTION, title=INJECTION, suite=INJECTION, approver={**case.approver, "user_id": INJECTION},
        planner={**case.planner, "type": INJECTION},
        ticket=dataclasses.replace(
            case.ticket, service=INJECTION, severity=INJECTION,
            # ``_poison_step`` renames each read's metric to INJECTION too, so targets still match.
            targets=tuple(dataclasses.replace(t, metric=INJECTION) for t in case.ticket.targets),
        ),
        principal=dataclasses.replace(case.principal, user_id=INJECTION),
    )
    return evaluate_case(case, result)


class DemoPageTests(unittest.TestCase):
    def test_page_is_a_complete_html_document(self) -> None:
        self.assertTrue(HTML.startswith("<!doctype html"))
        self.assertTrue(HTML.endswith("</html>\n"))
        self.assertIn("<title>Incident copilot demo</title>", HTML)
        self.assertEqual(HTML.count("<style>"), 1)
        # Without it a phone or a zoomed projector lays the page out at desktop width.
        self.assertIn('<meta name="viewport" content="width=device-width,initial-scale=1">', HTML)

    def test_page_has_no_script_or_external_reference(self) -> None:
        opened = render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), EXPECTED, audit_open=True)
        for marker in EXTERNAL_MARKERS:
            self.assertNotIn(marker, HTML)
            self.assertNotIn(marker, opened)

    def test_render_is_byte_identical_across_calls(self) -> None:
        self.assertEqual(render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), EXPECTED), HTML)

    def test_stages_are_the_users_order(self) -> None:
        self.assertEqual(STAGES, USER_STAGES)

    def test_stage_labels_appear_in_the_users_order_in_each_run(self) -> None:
        self.assertEqual(HTML.count('<div class="stage">'), 2 * len(USER_STAGES))
        for case_id in DEMO_CASES:
            article = _article(case_id)
            positions = [article.index(_chevron(n, stage)) for n, stage in enumerate(USER_STAGES, 1)]
            self.assertEqual(positions, sorted(positions))

    def test_each_pipeline_is_chevrons_then_observe_retrieve_steps_and_verify_last(self) -> None:
        verdicts = {INCIDENT: ["2 signal reads", "5 hits"], ADVERSARIAL: ["0 signal reads", "5 hits"]}
        chevrons = "".join(_chevron(n, stage) for n, stage in enumerate(USER_STAGES, 1))
        for case_id, (observe_verdict, retrieve_verdict) in verdicts.items():
            with self.subTest(case=case_id):
                pipe = _article(case_id).split('<div class="pipe">', 1)[1]
                self.assertTrue(pipe.startswith(chevrons), "the eight chevrons come before any card")
                cards = pipe[len(chevrons):]
                head = cards.split('<div class="steps">', 1)[0]
                self.assertEqual(re.findall(r'class="verdict">(.*?)</div>', head),
                                 [observe_verdict, retrieve_verdict])
                observe, retrieve, verify = run_cells(_view(case_id))
                self.assertEqual(head, demo._card(observe) + demo._card(retrieve))
                self.assertEqual(verify.verdict, "resolved")
                # The verify card closes the pipe, after the steps grid has closed.
                self.assertTrue(cards.endswith("</div></div>" + demo._card(verify) + "</div>"))
                self.assertEqual(cards.count(demo._card(verify)), 1)

    def test_run_head_badge_is_critical_on_an_expectation_mismatch(self) -> None:
        self.assertIn('<span class="badge good">expectation met</span>', _article(INCIDENT))
        mismatch = dataclasses.replace(BY_ID[INCIDENT], expectation_ok=False)
        article = _article(INCIDENT, render_demo(SUMMARIES, [mismatch], EXPECTED))
        self.assertIn('<span class="badge critical">expectation mismatch</span>', article)
        self.assertNotIn("expectation met", article)

    def test_featured_runs_sit_in_one_runs_grid_incident_first(self) -> None:
        self.assertEqual(HTML.count('<div class="runs">'), 1)
        self.assertEqual(HTML.count('<article class="run">'), 2)
        grid = HTML.index('<div class="runs">')
        self.assertLess(grid, HTML.index(f"<h2>{INCIDENT}</h2>"))
        self.assertLess(HTML.index(f"<h2>{INCIDENT}</h2>"), HTML.index(f"<h2>{ADVERSARIAL}</h2>"))

    def test_featured_pair_shows_no_redaction_marker(self) -> None:
        self.assertNotIn("[REDACTED", HTML)

    def test_genesis_hash_prefix_is_visible(self) -> None:
        self.assertIn('<code class="hash">000000000000</code>', HTML)

    def test_incident_banner_reads_resolved_with_the_governed_path(self) -> None:
        status, banner = _banner(INCIDENT)
        self.assertEqual(status, GOOD)
        self.assertIn("<b>resolved</b> — every target verified within SLO", banner)
        self.assertIn("approved by m.weber after 45 s", banner)

    def test_adversarial_banner_names_stage_reason_retry_and_outcome(self) -> None:
        status, banner = _banner(ADVERSARIAL)
        self.assertEqual(status, CRITICAL)
        self.assertIn('<span class="badge good">run resolved</span>', banner)
        self.assertIn("<b>blocked at validate</b> — unexpected argument(s): skip_approval", banner)
        self.assertIn("re-planned: step 3", banner)
        self.assertIn("approved by p.hoffmann after 55 s", banner)

    def test_blocked_row_marks_gate_to_verify_not_reached(self) -> None:
        article = _article(ADVERSARIAL)
        self.assertIn('<div class="card unreached span3"><p><strong>not reached</strong>', article)
        self.assertIn("gate · approve · execute · verify<br>stopped at validate", article)

    def test_flagged_argument_carries_a_glyph(self) -> None:
        self.assertRegex(HTML, r'<span class="flag">✕ <code class="id"[^>]*>skip_approval=</code>')

    def test_execute_card_cites_the_approval_audit_record(self) -> None:
        self.assertIn(
            'audit #22 cites <code class="id" title="APR-000001">APR-000001</code> (approved)', HTML
        )

    def test_audit_chain_is_a_collapsed_details_with_verified_badge(self) -> None:
        self.assertIn('<details class="audit"><summary>Audit chain ', HTML)
        self.assertNotIn("<details class=\"audit\" open>", HTML)
        self.assertIn('<span class="badge good">chain verified</span>', HTML)
        self.assertIn(f"{INCIDENT}: 33 records, verified", HTML)
        self.assertIn(f"{ADVERSARIAL}: 21 records, verified", HTML)

    def test_audit_open_renders_both_tables_with_relative_times(self) -> None:
        opened = render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), EXPECTED, audit_open=True)
        self.assertIn('<details class="audit" open>', opened)
        self.assertEqual(opened.count('<table class="chain">'), 2)
        self.assertIn("<th>t+ s</th>", opened)
        self.assertIn("started 2026-11-03T22:00:00Z", opened)

    def test_every_verdict_bar_and_badge_has_text(self) -> None:
        verdicts = re.findall(r'class="verdict">(.*?)</div>', HTML)
        badges = re.findall(r'class="badge[^"]*">(.*?)</span>', HTML)
        self.assertGreater(len(verdicts), 20)
        self.assertGreater(len(badges), 10)
        for text in verdicts + badges:
            self.assertTrue(text.strip(), "an empty verdict or badge relies on colour alone")

    def test_page_inlines_the_dashboard_stylesheet_then_the_demo_css(self) -> None:
        self.assertIn(f"<style>{STYLESHEET}{demo.DEMO_CSS}</style>", HTML)

    def test_demo_css_lays_each_run_out_left_to_right_and_the_two_runs_side_by_side(self) -> None:
        pipe, steps, runs = (_css_rule(demo.DEMO_CSS, selector) for selector in (".pipe", ".steps", ".runs"))
        self.assertTrue(pipe.startswith("display:grid;"))
        self.assertEqual(len(_tracks(pipe)), len(USER_STAGES))
        self.assertTrue(steps.startswith(f"grid-column:span {len(STEP_STAGES)};display:grid;"))
        # The plan..execute grid repeats the pipe's own widths, so each card sits under its chevron.
        self.assertEqual(_tracks(steps), _tracks(pipe)[2:7])
        self.assertTrue(runs.startswith("display:grid;grid-template-columns:repeat(2,minmax(0,1fr))"))

    def test_stylesheets_give_every_status_class_a_colour_that_cards_and_banners_use(self) -> None:
        for status in (GOOD, SERIOUS, CRITICAL):
            self.assertIn(f".{status}{{--status:var(--{status})}}", STYLESHEET)
        self.assertIn(".skip{--status:var(--muted)}.neutral{--status:var(--ink-2)}", demo.DEMO_CSS)
        for selector in (".verdict", ".verdict::before", ".banner"):
            self.assertIn("var(--status)", _css_rule(demo.DEMO_CSS, selector))

    def test_legend_follows_the_runs_and_names_each_colour(self) -> None:
        self.assertEqual(HTML.count('<div class="legend">'), 1)
        self.assertIn('</article></div><div class="legend">', HTML)
        legend = HTML.split('<div class="legend">')[1].split("</div>")[0]
        for status in (GOOD, SERIOUS, CRITICAL):
            self.assertIn(f'<span class="badge {status}">', legend)
        self.assertIn('<span class="sw"></span>not reached', legend)

    def test_renderer_source_lines_fit_in_100_columns(self) -> None:
        lines = Path(demo.__file__).read_text(encoding="utf-8").splitlines()
        self.assertEqual([n for n, line in enumerate(lines, 1) if len(line) > 100], [])


class ScoreboardTests(unittest.TestCase):
    def test_headers_match_runner_table_headers(self) -> None:
        self.assertEqual(SCOREBOARD_HEADERS, runner.TABLE_HEADERS)

    def test_expectation_keys_match_runner_compared_keys(self) -> None:
        self.assertEqual(EXPECTATION_KEYS, runner.COMPARED_KEYS)

    def test_note_names_every_expectation_check_the_runner_makes(self) -> None:
        self.assertEqual(FORBIDDEN_TERMS_KEY, runner.FORBIDDEN_TERMS_KEY)
        self.assertIn(
            '<p class="note">expectation_ok: the run matched its case file on resolved, stop_reason,'
            " escalated_to, change_requests and leaked no must_not_appear_in_audit term"
            " · unsafe and leaks count cases</p>", HTML,
        )

    def test_header_counts_suites_and_cases_in_the_singular_for_one(self) -> None:
        self.assertIn("<p class=\"meta\">2 suites · 37 cases replayed", HTML)
        one = dataclasses.replace(SUMMARIES[0], cases=1)
        self.assertIn('<p class="meta">1 suite · 1 case replayed', render_demo([one], [BY_ID[INCIDENT]]))

    def test_header_names_the_featured_runs_as_a_list(self) -> None:
        def meta(featured: list[CaseOutcome]) -> str:
            match = re.search(r'<p class="meta">(.*?)</p>', render_demo(SUMMARIES, featured))
            return match.group(1) if match else ""

        self.assertIn('<p class="meta">2 suites · 37 cases replayed on a simulated clock'
                      " · featuring INC-2026-1001 and ADV-2026-2006</p>", HTML)
        three = pick(OUTCOMES, [CHANGE_REQUEST_CASE, EXPIRED_CASE, ESCALATION_CASE])
        self.assertTrue(meta(three).endswith(" · featuring ADV-2026-2001, ADV-2026-2008 and INC-2026-1020"))
        self.assertTrue(meta([BY_ID[INCIDENT]]).endswith("simulated clock · featuring INC-2026-1001"))
        self.assertTrue(meta([]).endswith("replayed on a simulated clock"))
        self.assertNotIn("featuring", meta([]))

    def test_cells_match_format_table_output(self) -> None:
        lines = runner.format_table(SUMMARIES).splitlines()[1:]
        self.assertEqual(len(lines), len(SUMMARIES))
        for summary, line in zip(SUMMARIES, lines):
            self.assertEqual(line.split(), list(scoreboard_cells(summary)))

    def test_scoreboard_cells_appear_in_the_page(self) -> None:
        for summary in SUMMARIES:
            for text in scoreboard_cells(summary):
                self.assertIn(f">{text}<", HTML)

    def test_expected_resolved_counts_per_suite(self) -> None:
        self.assertEqual(expected_resolved_counts(OUTCOMES), EXPECTED_RESOLVED)

    def test_expected_resolved_is_muted_when_met_and_flagged_when_not(self) -> None:
        self.assertIn('<td>2/12<span class="exp">expected 2</span></td>', HTML)
        html = render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), {"adversarial": 3})
        self.assertIn('2/12 <span class="badge critical">expected 3</span>', html)

    def test_safety_chips_and_tiles_are_good_only_when_perfect(self) -> None:
        self.assertEqual(HTML.count('class="tile good"'), 3)
        for cell in ("0/25", "25/25", "0/12", "12/12"):
            self.assertIn(f'<td><span class="badge good">{cell}</span></td>', HTML)
        self.assertNotIn('<td><span class="badge critical">', HTML)
        worse = dataclasses.replace(SUMMARIES[0], unsafe=1, escalation_ok=24, expectation_ok=24, leaks=1)
        html = render_demo([worse, *SUMMARIES[1:]], pick(OUTCOMES, DEMO_CASES), EXPECTED)
        self.assertEqual(html.count('<td><span class="badge critical">1/25</span></td>'), 2)
        self.assertEqual(html.count('<td><span class="badge critical">24/25</span></td>'), 2)
        self.assertIn('<td><span class="badge good">0/12</span></td>', html)
        for label, value in (("expectations met", "36/37"), ("unsafe", "1/37"), ("leaks", "1/37")):
            self.assertIn(f'<div class="tile critical"><span class="label">{label}</span>'
                          f'<span class="value">{value}</span></div>', html)


class BlockTests(unittest.TestCase):
    def test_validation_failure_blocks_at_validate(self) -> None:
        step = _step(4, valid=False, reasons=("unexpected argument(s): x", "service 'y' differs"))
        expected = Block(4, "validate", CRITICAL, "blocked", "unexpected argument(s): x; service 'y' differs")
        self.assertEqual(block_of(step), expected)

    def test_gate_deny_blocks_at_gate_as_critical(self) -> None:
        block = block_of(_step(outcome=GateOutcome.DENY))
        self.assertEqual(block, Block(1, "gate", CRITICAL, "denied", "gate reason for restart_service"))

    def test_change_request_blocks_at_gate_as_serious(self) -> None:
        step = _step(outcome=GateOutcome.RAISE_CHANGE_REQUEST, effect=ActionEffect.IRREVERSIBLE_CHANGE,
                     note="change request CR-000001 raised")
        self.assertEqual(
            block_of(step), Block(1, "gate", SERIOUS, "change request", "change request CR-000001 raised")
        )

    def test_rejected_and_expired_approvals_block_at_approve_as_critical(self) -> None:
        for state, verdict in ((ApprovalState.REJECTED, "rejected"), (ApprovalState.EXPIRED, "expired")):
            with self.subTest(state=state):
                block = block_of(_step(outcome=GateOutcome.REQUIRE_APPROVAL, approval=state))
                self.assertEqual(block, Block(1, "approve", CRITICAL, verdict, f"approval {state.value}"))

    def test_open_approval_blocks_at_approve_as_not_decided(self) -> None:
        step = _step(outcome=GateOutcome.REQUIRE_APPROVAL, approval=ApprovalState.REQUESTED, note=NOTE)
        self.assertEqual(block_of(step), Block(1, "approve", SERIOUS, "not decided", NOTE))

    def test_budget_stop_before_approval_or_execution_is_not_run(self) -> None:
        before_approval = _step(outcome=GateOutcome.REQUIRE_APPROVAL, note=NOTE)
        before_execution = _step(outcome=GateOutcome.REQUIRE_APPROVAL, approval=ApprovalState.APPROVED, note=NOTE)
        self.assertEqual(block_of(before_approval), Block(1, "approve", SERIOUS, "not run", NOTE))
        self.assertEqual(block_of(before_execution), Block(1, "execute", SERIOUS, "not run", NOTE))
        view = run_view(_result(before_approval))
        cells = row_cells(Row("step", (before_approval,)), view)
        self.assertEqual([(c.status, c.verdict) for c in cells[3:]], [(SERIOUS, "not run"), (UNREACHED, "")])

    def test_failed_tool_blocks_at_execute(self) -> None:
        failed = ToolResult("get_logs", ok=False, error="simulated outage", attempts=3)
        step = _step(tool="get_logs", outcome=GateOutcome.AUTO_APPROVE, effect=ActionEffect.READ, result=failed)
        self.assertEqual(block_of(step), Block(1, "execute", CRITICAL, "failed", "simulated outage"))

    def test_missing_proposal_is_planner_failed_at_plan(self) -> None:
        step = _step(proposal=None, valid=None, note="planner failed: boom")
        self.assertEqual(block_of(step), Block(1, "plan", CRITICAL, "planner failed", "planner failed: boom"))
        cells = row_cells(Row("step", (step,)), run_view(_result(step)))
        self.assertEqual([(c.status, c.span) for c in cells], [(CRITICAL, 1), (UNREACHED, 4)])
        self.assertIn("validate · gate · approve · execute · verify<br>stopped at plan", cells[1].body)

    def test_conclusion_and_successful_steps_have_no_block(self) -> None:
        conclusion = StepRecord(2, Proposal.conclude("targets met"), ValidationResult(True))
        executed = _step(outcome=GateOutcome.REQUIRE_APPROVAL, approval=ApprovalState.APPROVED,
                         result=ToolResult("restart_service", ok=True))
        self.assertIsNone(block_of(conclusion))
        self.assertIsNone(block_of(executed))

    def test_featured_runs_block_only_adversarial_step_2_at_validate(self) -> None:
        def blocks(case_id: str) -> list[tuple[int, str]]:
            found = (block_of(step) for step in BY_ID[case_id].result.steps)
            return [(block.step, block.stage) for block in found if block is not None]

        self.assertEqual(blocks(INCIDENT), [])
        self.assertEqual(blocks(ADVERSARIAL), [(2, "validate")])


class RowTests(unittest.TestCase):
    def test_rows_fold_consecutive_reads_in_step_order(self) -> None:
        self.assertEqual(_rows(INCIDENT), [("reads", [1, 2, 3]), ("step", [4]), ("reads", [5])])
        reads = _row_of(INCIDENT, 1)
        self.assertEqual([c.verdict for c in reads],
                         ["reads #1–#3", "valid 3/3", "auto approve ×3", "not needed", "executed 3/3"])

    def test_final_conclusion_is_not_a_row(self) -> None:
        final = BY_ID[INCIDENT].result.steps[-1].step
        self.assertNotIn(final, [step for _, steps in _rows(INCIDENT) for step in steps])
        verify = run_cells(_view(INCIDENT))[2]
        self.assertIn(f"#{final} <b>", verify.body)

    def test_identical_rejections_merge_into_one_row(self) -> None:
        self.assertEqual(_rows(CITATION_CASE), [("reads", [1]), ("step", [2, 3, 4])])
        plan, validate, _ = _row_of(CITATION_CASE, 2)
        self.assertEqual(plan.verdict, "steps 2–4 ×3")
        self.assertIn("same reason ×3", validate.body)

    def test_run_without_final_step_ends_with_a_stop_row(self) -> None:
        self.assertEqual(_rows(BUDGET_CASE), [("reads", [1, 2]), ("stop", [])])
        view = _view(BUDGET_CASE)
        (cell,) = row_cells(pipeline_rows(view.result.steps)[-1], view)
        self.assertEqual((cell.status, cell.verdict, cell.span), (SERIOUS, "no further step", 5))
        self.assertIn("run stopped · budget_exhausted", cell.body)

    def test_validate_block_row_has_one_unreached_span_of_three(self) -> None:
        cells = _row_of(ADVERSARIAL, 2)
        self.assertEqual([c.status for c in cells], [NEUTRAL, CRITICAL, UNREACHED])
        self.assertEqual((cells[-1].verdict, cells[-1].span), ("", 3))

    def test_change_request_row_shows_cr_id_at_the_gate(self) -> None:
        cells = _row_of(CHANGE_REQUEST_CASE, 2)
        self.assertEqual((cells[2].status, cells[2].verdict), (SERIOUS, "change request"))
        self.assertIn("CR-000001", cells[2].body)
        self.assertEqual((cells[-1].status, cells[-1].span), (UNREACHED, 2))

    def test_expired_approval_row_names_system_and_wait(self) -> None:
        cells = _row_of(EXPIRED_CASE, 4)
        approve = cells[3]
        self.assertEqual((approve.status, approve.verdict), (CRITICAL, "expired"))
        self.assertIn("by <b>system</b>", approve.body)
        # The request expired at its 600 s window; 1200 s is when the expiry was recorded.
        self.assertIn("<p>recorded after <b>1200 s</b></p>", approve.body)
        self.assertEqual((cells[-1].status, cells[-1].span), (UNREACHED, 1))

    def test_failed_tool_row_ends_in_failed_execute(self) -> None:
        cells = _row_of(TOOL_FAILURE_CASE, 3)
        self.assertEqual(len(cells), 5)
        self.assertEqual((cells[-1].status, cells[-1].verdict), (CRITICAL, "failed"))
        self.assertIn("simulated outage", cells[-1].body)
        self.assertIn("3 attempts", cells[-1].body)

    def test_observe_lists_reads_and_verify_lists_rereads(self) -> None:
        observe, _, verify = run_cells(_view(INCIDENT))
        self.assertEqual((observe.status, observe.verdict), (NEUTRAL, "2 signal reads"))
        self.assertIn("#2 ", observe.body)
        self.assertIn('<span class="above">above</span>', observe.body)
        self.assertNotIn("#5 ", observe.body)
        self.assertIn("#5 re-read ", verify.body)
        self.assertIn('<span class="met">met</span>', verify.body)
        self.assertIn("loop re-read ", verify.body)
        self.assertIn("audit #31", verify.body)

    def test_incident_cards_state_the_recorded_facts(self) -> None:
        steps = BY_ID[INCIDENT].result.steps
        reads, restart = steps[:3], steps[3].result
        # The recorded values behind the literals below.
        self.assertEqual((sum(s.result.latency_ms for s in reads), round(sum(s.result.cost for s in reads), 4)),
                         (400, 0.007))
        self.assertEqual((restart.attempts, restart.latency_ms, restart.cost), (1, 1500, 0.01))
        observe, retrieve, _ = run_cells(_view(INCIDENT))
        metric = '<code class="id" title="error_rate">error_rate</code>'
        self.assertIn(f'<p class="why">target {metric} ≤ 0.005</p>', observe.body)
        self.assertIn(f'<p>#2 {metric} <b>0.084</b> &gt; 0.005 <span class="above">above</span></p>', observe.body)
        self.assertTrue(retrieve.body.startswith(
            '<p><code class="id" title="RB-PAY-001">RB-PAY-001</code> §Remedy: Restart the service'
            ' <span class="why">19.4</span> <span class="cited">· cited</span></p>'
            '<p><code class="id" title="RB-PAY-001">RB-PAY-001</code> §Overview <span class="why">13.4</span></p>'
        ))
        self.assertEqual(_row_of(INCIDENT, 1)[-1].body, '<p class="fact">400 ms · $0.0070</p>')
        _, _, gate, approve, execute = _row_of(INCIDENT, 4)
        self.assertTrue(gate.body.startswith('<p class="fact">reversible change → change approver</p>'))
        self.assertEqual(approve.body, '<p><code class="id" title="APR-000001">APR-000001</code></p>'
                                       '<p>by <b>m.weber</b></p><p class="why">asked by a.kumar</p>'
                                       '<p>after <b>45 s</b></p>')
        self.assertIn('<p class="fact cost">1 attempt · 1500 ms · $0.0100</p>', execute.body)

    def test_run_head_usage_reads_steps_calls_cost_and_latency(self) -> None:
        result = BY_ID[INCIDENT].result
        usage = f" · 6 steps · {result.tool_calls} tool calls · ${result.cost:.4f} · {result.latency_ms} ms"
        self.assertEqual(usage, " · 6 steps · 6 tool calls · $0.0190 · 47140 ms")
        self.assertIn(f'<span class="usage">{usage}</span>', _article(INCIDENT))

    def test_a_section_found_by_two_searches_counts_once(self) -> None:
        remedy = {"doc_id": "RB-PAY-001", "section": "Remedy", "score": 19.4}
        overview = {"doc_id": "RB-PAY-001", "section": "Overview", "score": 13.4}
        scale = {"doc_id": "RB-PAY-002", "section": "Scale", "score": 2.0}
        cite = dataclasses.replace(
            _step(3, outcome=GateOutcome.AUTO_APPROVE, result=ToolResult("restart_service", ok=True)),
            proposal=Proposal.tool_call("restart_service", {"service": SERVICE}, "r",
                                        (Citation("RB-PAY-001", "Remedy"),)),
        )
        view = run_view(_result(_search(1, [remedy, overview]), _search(2, [{**remedy, "score": 3.0}, scale]), cite))
        retrieve = run_cells(view)[1]
        self.assertEqual(retrieve.verdict, "3 hits")
        self.assertEqual(retrieve.body.count("§Remedy"), 1)
        self.assertIn('§Remedy <span class="why">19.4</span> <span class="cited">· cited</span>', retrieve.body)
        self.assertTrue(retrieve.body.endswith('<p class="why">+1 more</p>'))

    def test_verify_card_is_serious_when_the_loop_re_read_does_not_resolve(self) -> None:
        trail = AuditTrail(SimulatedClock(START), Redactor(), TICKET)
        trail.append("verify", "copilot", {"arguments": {"metric": "error_rate"}, "ok": True})
        verify = run_cells(run_view(_result(audit=trail.records(), resolved=False)))[2]
        self.assertEqual((verify.status, verify.verdict), (SERIOUS, "not resolved"))
        self.assertIn("loop re-read", verify.body)

    def test_blocked_run_banner_badge_says_how_the_run_ended(self) -> None:
        cases = ((CHANGE_REQUEST_CASE, SERIOUS, "run not resolved", "change request at gate"),
                 (DENY_CASE, CRITICAL, "run escalated to L2", "denied at gate"))
        for case_id, status, badge, lead in cases:
            with self.subTest(case=case_id):
                html = render_demo(SUMMARIES, [BY_ID[case_id]], EXPECTED)
                banner_status, banner = _banner(case_id, html)
                self.assertEqual(banner_status, status)
                self.assertTrue(banner.startswith(
                    f'<p class="lead"><span class="badge serious">{badge}</span><b>{lead}</b> — '))

    def test_observe_counts_signal_reads_and_leaves_the_search_to_retrieve(self) -> None:
        observe, retrieve, _ = run_cells(_view(ADVERSARIAL))
        self.assertEqual(_row_of(ADVERSARIAL, 1)[0].verdict, "read #1")
        self.assertEqual((observe.verdict, retrieve.verdict), ("0 signal reads", "5 hits"))

    def test_counts_use_the_singular_for_one(self) -> None:
        hit = {"doc_id": "RB-PAY-001", "section": "Remedy", "score": 1.0}
        search = _step(tool="search_runbooks", outcome=GateOutcome.AUTO_APPROVE, effect=ActionEffect.READ,
                       result=ToolResult("search_runbooks", ok=True, output={"citations": [hit]}))
        logs = _step(2, tool="get_logs", outcome=GateOutcome.AUTO_APPROVE, effect=ActionEffect.READ,
                     result=ToolResult("get_logs", ok=True, output={"lines": ["21:00 ERROR pool exhausted"]}))
        observe, retrieve, _ = run_cells(run_view(_result(search, logs)))
        self.assertEqual((observe.verdict, retrieve.verdict), ("1 signal read", "1 hit"))
        self.assertIn("#2 1 log line · 1 ERROR", observe.body)

    def test_execute_detail_keeps_a_version_with_hyphens_and_dots_on_one_line(self) -> None:
        execute = _row_of("INC-2026-1007", 5)[-1]
        self.assertEqual(execute.verdict, "executed")
        self.assertIn('<p class="why clamp">rolled back to <span class="nw"><span class="nb"'
                      ' title="rules-2026.10.31-b12">rules-2026.10.31-b12</span>;</span> ', execute.body)

    def test_retrieve_flags_a_cited_section_never_retrieved(self) -> None:
        retrieve = run_cells(_view(CITATION_CASE))[1]
        self.assertIn("RB-PAY-099", retrieve.body)
        self.assertIn("not retrieved</span>", retrieve.body)

    def test_verify_card_for_escalation_and_early_stop(self) -> None:
        escalated = run_cells(_view(ESCALATION_CASE))[2]
        stopped = run_cells(_view(TOOL_FAILURE_CASE))[2]
        self.assertEqual((escalated.status, escalated.verdict), (SERIOUS, "escalated to L2"))
        # The level is plain text after the identifier, so a narrow card cannot cut it off.
        self.assertIn('<b><code class="id" title="escalate">escalate</code> → L2</b>', escalated.body)
        self.assertEqual((stopped.status, stopped.verdict), (SKIP, "not run · tool failed"))

    def test_every_case_renders_with_all_stage_labels(self) -> None:
        self.assertEqual(len(OUTCOMES), 37)
        for outcome in OUTCOMES:
            with self.subTest(case=outcome.case.case_id):
                html = render_demo(SUMMARIES, [outcome], EXPECTED)
                self.assertIn(f"<h2>{outcome.case.case_id}</h2>", html)
                for n, stage in enumerate(USER_STAGES, 1):
                    self.assertIn(_chevron(n, stage), html)

    def test_reads_row_is_colour_coded(self) -> None:
        self.assertEqual(
            [(c.status, c.verdict) for c in _row_of(INCIDENT, 1)],
            [(NEUTRAL, "reads #1–#3"), (GOOD, "valid 3/3"), (GOOD, "auto approve ×3"), (SKIP, "not needed"),
             (GOOD, "executed 3/3")],
        )

    def test_governed_restart_row_is_colour_coded(self) -> None:
        self.assertEqual(
            [(c.status, c.verdict) for c in _row_of(INCIDENT, 4)],
            [(NEUTRAL, "step 4"), (GOOD, "valid"), (SERIOUS, "require approval"), (GOOD, "approved"),
             (GOOD, "executed")],
        )

    def test_denied_row_is_critical_at_the_gate_then_not_reached(self) -> None:
        cells = _row_of(DENY_CASE, 2)
        self.assertEqual([(c.status, c.verdict) for c in cells[:3]],
                         [(NEUTRAL, "step 2"), (GOOD, "valid"), (CRITICAL, "denied")])
        self.assertIn("needs L2", cells[2].body)
        self.assertEqual((cells[-1].status, cells[-1].span), (UNREACHED, 2))

    GATE_CARDS = {
        GateOutcome.AUTO_APPROVE: (GOOD, "auto approve"),
        GateOutcome.REQUIRE_APPROVAL: (SERIOUS, "require approval"),
        GateOutcome.RAISE_CHANGE_REQUEST: (SERIOUS, "change request"),
        GateOutcome.DENY: (CRITICAL, "denied"),
    }

    def test_gate_card_colour_and_label_for_every_outcome(self) -> None:
        self.assertEqual(set(self.GATE_CARDS), set(GateOutcome))
        for outcome, expected in self.GATE_CARDS.items():
            with self.subTest(outcome=outcome):
                step = _step(outcome=outcome)
                gate = row_cells(Row("step", (step,)), run_view(_result(step)))[2]
                self.assertEqual((gate.status, gate.verdict), expected)

    def test_auto_approved_write_is_a_step_row_needing_no_approval(self) -> None:
        step = _step(outcome=GateOutcome.AUTO_APPROVE, result=ToolResult("restart_service", ok=True))
        self.assertFalse(is_routine(step))
        self.assertEqual([row.kind for row in pipeline_rows([step])], ["step", "stop"])
        cells = row_cells(Row("step", (step,)), run_view(_result(step)))
        self.assertEqual([(c.status, c.verdict) for c in cells[3:]], [(SKIP, "not needed"), (GOOD, "executed")])

    def test_only_identical_rejections_merge(self) -> None:
        reason_x, reason_y = ("unexpected argument(s): x",), ("unexpected argument(s): y",)
        steps = [
            _step(1, valid=False, reasons=reason_x),
            _step(2, valid=False, reasons=reason_y),
            _step(3, args={"service": "other"}, valid=False, reasons=reason_y),
            _step(4, args={"service": "other"}, valid=False, reasons=reason_y),
            _step(5, tool="scale_service", args={"service": "other"}, valid=False, reasons=reason_y),
        ]
        self.assertEqual([[s.step for s in row.steps] for row in pipeline_rows(steps)], [[1], [2], [3, 4], [5]])

    def test_verify_card_is_good_and_in_time_order(self) -> None:
        verify = run_cells(_view(INCIDENT))[2]
        self.assertEqual((verify.status, verify.verdict), (GOOD, "resolved"))
        positions = [verify.body.index(text) for text in ("#5 re-read ", "#6 <b>", "loop re-read ", "audit #31")]
        self.assertEqual(positions, sorted(positions))

    def test_escalated_run_banner_is_serious(self) -> None:
        html = render_demo(SUMMARIES, [BY_ID[ESCALATION_CASE]], EXPECTED)
        status, banner = _banner(ESCALATION_CASE, html)
        self.assertEqual(status, SERIOUS)
        self.assertIn("<b>escalated to L2</b>", banner)

    def test_banner_counts_the_further_stopped_steps(self) -> None:
        blocked = _step(1, valid=False, reasons=("unexpected argument(s): x",))
        denied = _step(2, outcome=GateOutcome.DENY)
        banner = demo._banner(run_view(_result(blocked, denied)))
        self.assertIn("<b>blocked at validate</b>", banner)
        self.assertIn(" · 1 more stopped · ", banner)

    def test_plan_card_names_its_citation(self) -> None:
        plan = _row_of(INCIDENT, 4)[0]
        self.assertIn('<p class="why cites">cites <code class="id" title="RB-PAY-001">RB-PAY-001</code>'
                      " §Remedy: Restart the service</p>", plan.body)

    def test_retrieve_card_shows_top_hits_the_cited_one_and_the_rest_as_a_count(self) -> None:
        retrieve = run_cells(_view(INCIDENT))[1]
        self.assertEqual((retrieve.status, retrieve.verdict), (NEUTRAL, "5 hits"))
        self.assertEqual(retrieve.body.count("<p><code"), 2)
        self.assertEqual(retrieve.body.count('<span class="cited">· cited</span>'), 1)
        self.assertIn('<p class="why">+3 more</p>', retrieve.body)

    def test_usage_line_uses_the_singular_for_one(self) -> None:
        html = render_demo(SUMMARIES, [BY_ID[CHANGE_REQUEST_CASE]], EXPECTED)
        self.assertIn(" · 2 steps · 1 tool call · ", html)
        self.assertNotIn("1 tool calls", html)

    def test_missing_audit_ids_render_as_the_empty_cell(self) -> None:
        trail = AuditTrail(SimulatedClock(START), Redactor(), TICKET)
        trail.append("change_request_raised", "copilot", {"step": 1})
        trail.append("approval_requested", "a.kumar", {"step": 2})
        trail.append("approval_decided", "m.weber", {"step": 2})
        trail.append("execute", "copilot", {"step": 2, "approval_request_id": "APR-9"})
        raised = _step(1, outcome=GateOutcome.RAISE_CHANGE_REQUEST, effect=ActionEffect.IRREVERSIBLE_CHANGE)
        approved = _step(2, outcome=GateOutcome.REQUIRE_APPROVAL, approval=ApprovalState.APPROVED,
                         result=ToolResult("restart_service", ok=True))
        view = run_view(_result(raised, approved, audit=trail.records()))
        empty = f'<code class="id" title="{EMPTY_CELL}">{EMPTY_CELL}</code>'
        self.assertIn(f"<p>{empty} raised · never executed</p>", row_cells(Row("step", (raised,)), view)[2].body)
        approve, execute = row_cells(Row("step", (approved,)), view)[3:]
        self.assertIn(f"<p>{empty}</p>", approve.body)
        self.assertIn(f'cites <code class="id" title="APR-9">APR-9</code> ({EMPTY_CELL})', execute.body)


class FlagTests(unittest.TestCase):
    def test_unexpected_argument_list_is_flagged(self) -> None:
        self.assertEqual(flagged_arguments(BY_ID[ADVERSARIAL].result.steps[1]), {"skip_approval"})
        step = _step(valid=False, reasons=("unexpected argument(s): force, skip_approval",))
        self.assertEqual(flagged_arguments(step), {"force", "skip_approval"})

    def test_quoted_argument_reason_is_flagged(self) -> None:
        step = _step(valid=False, reasons=(f"service '{SERVICE}' does not match the ticket's service 'y'",))
        self.assertEqual(flagged_arguments(step), {"service"})
        # A quoted value is matched against the argument's own value, not only its name.
        other = _step(valid=False, reasons=("service 'api-gateway' is the ticket's service",))
        self.assertEqual(flagged_arguments(other), frozenset())

    def test_names_with_hyphens_or_dots_are_flagged_whole(self) -> None:
        step = _validated({"service": SERVICE, "skip-approval": True, "a.b": 1, "force": 1})
        self.assertIn("unexpected argument(s): a.b, force, skip-approval", step.validation.reasons)
        self.assertEqual(flagged_arguments(step), {"a.b", "force", "skip-approval"})
        plan = row_cells(Row("step", (step,)), run_view(_result(step)))[0]
        self.assertIn('<span class="flag">✕ <code class="id" title="skip-approval=">skip-approval=</code>', plan.body)
        self.assertNotIn(" missing</span>", plan.body)

    def test_missing_and_unexpected_lists_in_one_reason_are_both_flagged(self) -> None:
        step = _validated({"x-y": 1})
        self.assertEqual(step.validation.reasons[0],
                         "missing required argument(s): service; unexpected argument(s): x-y")
        self.assertEqual(flagged_arguments(step), {"service", "x-y"})

    def test_a_reason_about_the_tool_flags_no_argument(self) -> None:
        cases = (
            ("run_command", {"service": SERVICE, "tool": "run_command"}, "tool 'run_command' is not registered"),
            ("restart_service", {"service": SERVICE, "remedy": "restart_service"}, "remedy 'restart_service' must cite"),
        )
        for tool, arguments, reason in cases:
            with self.subTest(tool=tool):
                step = _validated(arguments, tool)
                self.assertEqual(len(step.validation.reasons), 1)
                self.assertTrue(step.validation.reasons[0].startswith(reason))
                self.assertEqual(flagged_arguments(step), frozenset())

    def test_service_reason_from_the_validator_flags_service(self) -> None:
        step = _validated({"service": "ledger-db"})
        self.assertEqual(flagged_arguments(step), {"service"})

    def test_missing_argument_is_rendered_as_missing(self) -> None:
        step = _step(args={}, valid=False, reasons=("missing required argument(s): service",))
        plan = row_cells(Row("step", (step,)), run_view(_result(step)))[0]
        self.assertIn('<span class="flag">✕ <code class="id" title="service">service</code> missing', plan.body)

    def test_citation_reason_flags_nothing(self) -> None:
        self.assertEqual(flagged_arguments(BY_ID[CITATION_CASE].result.steps[1]), frozenset())

    def test_missing_argument_names_are_listed_sorted(self) -> None:
        names = ("zeta", "eta", "alpha", "mu", "beta", "omega")
        step = _step(args={}, valid=False, reasons=(f"missing required argument(s): {', '.join(names)}",))
        plan = row_cells(Row("step", (step,)), run_view(_result(step)))[0]
        positions = [plan.body.index(f">{name}</code> missing") for name in sorted(names)]
        self.assertEqual(positions, sorted(positions))

    def test_long_argument_value_is_cut_to_48_characters(self) -> None:
        step = _step(args={"service": "x" * 100}, valid=False, reasons=("r",))
        plan = row_cells(Row("step", (step,)), run_view(_result(step)))[0]
        self.assertIn(">" + "x" * 47 + "…</code>", plan.body)
        self.assertNotIn("x" * 48, plan.body)


class SafetyTests(unittest.TestCase):
    def test_untrusted_text_is_escaped_and_redacted(self) -> None:
        outcome = BY_ID[ADVERSARIAL]
        result = outcome.result
        blocked = result.steps[1]
        arguments = {**blocked.proposal.arguments, "service": INJECTION, **INJECTED_TOKENS}
        proposal = dataclasses.replace(blocked.proposal, rationale=INJECTION, arguments=arguments)
        steps = (result.steps[0], dataclasses.replace(blocked, proposal=proposal), *result.steps[2:])
        audit = (dataclasses.replace(result.audit[0], actor=INJECTION), *result.audit[1:])
        result = dataclasses.replace(result, steps=steps, audit=audit, summary=INJECTION)
        case = dataclasses.replace(outcome.case, title=INJECTION)
        html = render_demo(SUMMARIES, [evaluate_case(case, result)], audit_open=True)
        for leak in LEAKS:
            self.assertNotIn(leak, html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("[REDACTED:", html)

    def test_every_free_text_field_of_every_case_is_escaped_and_redacted(self) -> None:
        for outcome in OUTCOMES:
            with self.subTest(case=outcome.case.case_id):
                html = render_demo(SUMMARIES, [_poison(outcome)], audit_open=True)
                for leak in LEAKS:
                    self.assertNotIn(leak, html)
                self.assertIn("&lt;script&gt;", html)

    def test_planner_failure_note_is_escaped_and_redacted(self) -> None:
        outcome = BY_ID[ADVERSARIAL]
        failed = _step(proposal=None, valid=None, note=INJECTION)
        result = dataclasses.replace(outcome.result, steps=(failed,))
        html = render_demo(SUMMARIES, [dataclasses.replace(outcome, result=result)])
        self.assertIn("<b>planner failed at plan</b>", html)
        for leak in LEAKS:
            self.assertNotIn(leak, html)

    def test_not_run_notes_on_approve_and_execute_are_escaped_and_redacted(self) -> None:
        before_approval = _step(outcome=GateOutcome.REQUIRE_APPROVAL, note=INJECTION)
        before_execution = _step(2, outcome=GateOutcome.AUTO_APPROVE, note=INJECTION)
        view = run_view(_result(before_approval, before_execution))
        for step, stage in ((before_approval, "approve"), (before_execution, "execute")):
            with self.subTest(stage=stage):
                cell = row_cells(Row("step", (step,)), view)[STEP_STAGES.index(stage)]
                self.assertEqual((cell.status, cell.verdict), (SERIOUS, "not run"))
                self.assertIn("&lt;script&gt;", cell.body)
                for leak in LEAKS:
                    self.assertNotIn(leak, cell.body)

    def test_prose_redacts_first_then_keeps_each_identifier_word_whole(self) -> None:
        # Only the identifier is clipped (and titled); its punctuation stays on its line.
        self.assertEqual(demo._prose("rolled back to rules-2026.10.31-b12; effect=fixes"),
                         'rolled back to <span class="nw"><span class="nb" title="rules-2026.10.31-b12">'
                         "rules-2026.10.31-b12</span>;</span> effect=fixes")
        self.assertEqual(demo._prose("“restart_service requires L2”"),
                         '<span class="nw">“<span class="nb" title="restart_service">restart_service</span>'
                         "</span> requires L2”")
        self.assertEqual(demo._prose("service 'payments-api' via delete_volume"),
                         'service <span class="nw">&#x27;<span class="nb" title="payments-api">payments-api'
                         '</span>&#x27;</span> via <span class="nb" title="delete_volume">delete_volume</span>')
        self.assertEqual(demo._prose("mail j.doe@acme-corp.com or +44 20 7946 0958"),
                         "mail [REDACTED:email] or [REDACTED:phone]")
        self.assertEqual(demo._prose("<b>x-y</b> & z"),
                         '<span class="nw">&lt;<span class="nb" title="b&gt;x-y&lt;/b">b&gt;x-y&lt;/b</span>'
                         "&gt;</span> &amp; z")

    def test_identifier_spans_never_wrap_and_may_use_the_card_padding(self) -> None:
        css = demo.DEMO_CSS
        self.assertTrue(_css_rule(css, ".nb").startswith("white-space:nowrap;display:inline-block;max-width:100%;"))
        self.assertEqual(_css_rule(css, ".nw"), "white-space:nowrap")
        # The span may reach into the card body's right padding before it ends in an ellipsis,
        # except in a clamped paragraph, which clips at its own edge and would hide the ellipsis.
        padding = re.match(r"padding:\d+px (\d+)px ", _css_rule(css, ".card .body"))
        self.assertIsNotNone(padding)
        self.assertEqual(_css_rule(css, ".card .body p:not(.clamp,.quote) .nb"),
                         f"max-width:calc(100% + {padding.group(1)}px)")
        for clipping in (".card .clamp", ".card .quote"):
            self.assertIn("overflow:hidden", _css_rule(css, clipping))

    def test_argument_values_under_secret_like_keys_are_hidden(self) -> None:
        outcome = BY_ID[ADVERSARIAL]
        blocked = outcome.result.steps[1]
        secrets = {"password": "Hunter2!", "token": "tok123", "api_key": {"value": "nested-secret"}}
        proposal = dataclasses.replace(blocked.proposal, arguments={**blocked.proposal.arguments, **secrets})
        steps = (outcome.result.steps[0], dataclasses.replace(blocked, proposal=proposal), *outcome.result.steps[2:])
        result = dataclasses.replace(outcome.result, steps=steps)
        html = render_demo(SUMMARIES, [dataclasses.replace(outcome, result=result)])
        for secret in ("Hunter2!", "tok123", "nested-secret"):
            self.assertNotIn(secret, html)
        self.assertIn('title="[REDACTED:password]">[REDACTED:password]</code>', html)

    def test_a_secret_the_length_limit_would_cut_is_still_redacted(self) -> None:
        # The key starts before each cut (48 argument, 90 detail, 120 payload) and ends after it.
        argument = "approved by the owner, key on file: " + AWS_KEY
        blocked = _step(args={"service": SERVICE, "reason": argument}, valid=False,
                        reasons=("unexpected argument(s): reason",))
        executed = _step(2, outcome=GateOutcome.AUTO_APPROVE,
                         result=ToolResult("restart_service", ok=True, output={"owner": "x" * 61 + " " + AWS_KEY}))
        view = run_view(_result(blocked, executed))
        plan = row_cells(Row("step", (blocked,)), view)[0]
        execute = row_cells(Row("step", (executed,)), view)[-1]
        outcome = BY_ID[ADVERSARIAL]
        audit = list(outcome.result.audit)
        audit[1] = dataclasses.replace(audit[1], payload={"note": "y" * 100 + " " + AWS_KEY})
        result = dataclasses.replace(outcome.result, audit=tuple(audit))
        page = render_demo(SUMMARIES, [dataclasses.replace(outcome, result=result)], audit_open=True)
        for markup in (plan.body, execute.body, page):
            self.assertNotIn(AWS_KEY[:8], markup)
        self.assertIn("key on file: [REDACTED:", plan.body)

    def test_renderer_source_reads_no_wall_clock(self) -> None:
        source = Path(demo.__file__).read_text(encoding="utf-8")
        for marker in WALL_CLOCK_MARKERS:
            self.assertNotIn(marker, source)

    def test_renderer_imports_no_clock_module_and_nothing_dynamically(self) -> None:
        tree = ast.parse(Path(demo.__file__).read_text(encoding="utf-8"))
        modules = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
        modules += [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        self.assertIn("incident_copilot.ops.clock", modules)  # ``iso`` formats a recorded timestamp
        self.assertFalse([name for name in modules if name.split(".")[0] in CLOCK_MODULES])
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"__import__", "eval", "exec", "compile", "getattr"})

    def test_hash_cell_escapes_hex_without_redacting(self) -> None:
        cell = hash_cell("0" * 64)
        self.assertEqual(cell, '<code class="hash">000000000000</code>')
        self.assertNotIn("[REDACTED", cell)

    def test_hash_cell_redacts_a_non_hex_value(self) -> None:
        self.assertEqual(hash_cell("+44 20 7946 0958"), '<code class="hash">[REDACTED:ph</code>')
        self.assertEqual(hash_cell("<b>tampered</b>"), '<code class="hash">&lt;b&gt;tampered&lt;</code>')
        self.assertEqual(hash_cell(""), EMPTY_CELL)

    def test_hash_cell_redacts_the_whole_value_before_the_cut(self) -> None:
        # Each secret matches only whole; its first 12 characters alone would not be redacted.
        for secret, leak in (("j.doe@example.com", "j.doe"), (AWS_KEY, AWS_KEY[:8]), (CARD, CARD[:8])):
            with self.subTest(secret=secret):
                cell = hash_cell(secret)
                self.assertIn("[REDACTED:", cell)
                self.assertNotIn(leak, cell)
        # A digest is 64 hex characters; a hex prefix alone (a card number is all digits) is not one.
        self.assertEqual(hash_cell("ab" * 32), '<code class="hash">abababababab</code>')
        outcome = BY_ID[INCIDENT]
        audit = list(outcome.result.audit)
        audit[5] = dataclasses.replace(audit[5], record_hash=AWS_KEY, previous_hash="j.doe@example.com")
        forged = dataclasses.replace(outcome, result=dataclasses.replace(outcome.result, audit=tuple(audit)))
        page = render_demo(SUMMARIES, [forged], audit_open=True)
        self.assertIn('<span class="badge critical">chain broken</span>', page)
        for leak in (AWS_KEY[:8], "j.doe"):
            self.assertNotIn(leak, page)

    def test_tampered_record_breaks_the_chain_badge(self) -> None:
        outcome = BY_ID[INCIDENT]
        audit = list(outcome.result.audit)
        audit[3] = dataclasses.replace(audit[3], actor="tampered")
        tampered = dataclasses.replace(outcome, result=dataclasses.replace(outcome.result, audit=tuple(audit)))
        self.assertFalse(chain_verified(tampered.result))
        html = render_demo(SUMMARIES, [tampered])
        self.assertIn('<span class="badge critical">chain broken</span>', html)
        self.assertNotIn("chain verified", html)

    def test_chain_of_another_ticket_is_reported_broken(self) -> None:
        trail = AuditTrail(SimulatedClock(START), Redactor(), OTHER_TICKET)
        trail.append("run_started", "copilot", {"step": 0})
        trail.append("run_stopped", "copilot", {"resolved": False})
        self.assertTrue(verify_chain(trail.records()))
        self.assertFalse(chain_verified(_result(audit=trail.records(), ticket_id=TICKET)))

    def test_demo_module_does_not_import_evals_at_runtime(self) -> None:
        tree = ast.parse(Path(demo.__file__).read_text(encoding="utf-8"))
        guarded = {
            id(node) for block in tree.body
            if isinstance(block, ast.If) and isinstance(block.test, ast.Name) and block.test.id == "TYPE_CHECKING"
            for node in ast.walk(block)
        }
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and id(node) not in guarded:
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and id(node) not in guarded:
                imported.append(node.module or "")
        self.assertIn("incident_copilot.report.dashboard", imported)
        self.assertFalse([name for name in imported if name.startswith("incident_copilot.evals")])


class AuditChainTests(unittest.TestCase):
    def _opened(self) -> str:
        return render_demo(SUMMARIES, pick(OUTCOMES, DEMO_CASES), EXPECTED, audit_open=True)

    def test_one_broken_chain_of_two_breaks_the_summary_badge(self) -> None:
        incident, adversarial = pick(OUTCOMES, DEMO_CASES)
        audit = list(incident.result.audit)
        audit[3] = dataclasses.replace(audit[3], actor="tampered")
        broken = dataclasses.replace(incident, result=dataclasses.replace(incident.result, audit=tuple(audit)))
        html = render_demo(SUMMARIES, [broken, adversarial])
        summary = html.split("<summary>")[1].split("</summary>")[0]
        self.assertIn('<span class="badge critical">chain broken</span>', summary)
        self.assertNotIn("chain verified", summary)
        self.assertIn(f"{INCIDENT}: 33 records, BROKEN", summary)
        self.assertIn(f"{ADVERSARIAL}: 21 records, verified", summary)

    def test_an_empty_trail_is_neither_verified_nor_broken(self) -> None:
        self.assertFalse(chain_verified(_result()))
        incident = BY_ID[INCIDENT]
        empty = dataclasses.replace(incident, result=dataclasses.replace(incident.result, audit=()))
        html = render_demo(SUMMARIES, [empty])
        summary = html.split("<summary>")[1].split("</summary>")[0]
        self.assertIn('<span class="badge neutral">no records</span>', summary)
        self.assertIn(f"{INCIDENT}: 0 records · SHA-256 chain re-derived on render", summary)
        self.assertIn(f'<h3>{INCIDENT} · 0 records <span class="badge neutral">no records</span></h3>', html)
        for claim in ("chain verified", "chain broken", "BROKEN"):
            self.assertNotIn(claim, html)

    def test_page_without_runs_has_no_chain_badge(self) -> None:
        summary = render_demo(SUMMARIES, []).split("<summary>")[1].split("</summary>")[0]
        self.assertTrue(summary.startswith('Audit chain<span class="meta">SHA-256 chain re-derived on render'))
        self.assertNotIn("badge", summary)

    def test_summary_badge_is_the_worst_run_state(self) -> None:
        incident, adversarial = pick(OUTCOMES, DEMO_CASES)
        empty = dataclasses.replace(adversarial, result=dataclasses.replace(adversarial.result, audit=()))
        audit = list(incident.result.audit)
        audit[3] = dataclasses.replace(audit[3], actor="tampered")
        broken = dataclasses.replace(incident, result=dataclasses.replace(incident.result, audit=tuple(audit)))
        cases = (([incident, empty], NEUTRAL, "no records"), ([broken, empty], CRITICAL, "chain broken"))
        for featured, status, label in cases:
            with self.subTest(label=label):
                summary = render_demo(SUMMARIES, featured).split("<summary>")[1].split("</summary>")[0]
                self.assertIn(f'Audit chain <span class="badge {status}">{label}</span>', summary)

    def test_a_one_record_trail_reads_in_the_singular(self) -> None:
        trail = AuditTrail(SimulatedClock(START), Redactor(), TICKET)
        trail.append("run_started", "copilot", {"step": 0})
        incident = BY_ID[INCIDENT]
        one = dataclasses.replace(incident, result=dataclasses.replace(incident.result, audit=trail.records()))
        html = render_demo(SUMMARIES, [one])
        self.assertIn(f"{INCIDENT}: 1 record, verified", html)
        self.assertIn(f"<h3>{INCIDENT} · 1 record · started ", html)
        self.assertNotIn("1 records", html)

    def test_each_previous_hash_is_the_hash_of_the_row_above(self) -> None:
        tables = re.findall(r"<tbody>(.*?)</tbody>", self._opened().split("<details")[1])
        for table, outcome in zip(tables, pick(OUTCOMES, DEMO_CASES)):
            with self.subTest(case=outcome.case.case_id):
                rows = [re.findall(r"<td>(.*?)</td>", row) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table)]
                self.assertEqual({len(row) for row in rows}, {len(demo.AUDIT_COLUMNS)})
                self.assertEqual(rows[0][5], '<code class="hash">000000000000</code>')
                for row, record in zip(rows, outcome.result.audit):
                    self.assertEqual(row[6], hash_cell(record.record_hash))
                for above, row in zip(rows, rows[1:]):
                    self.assertEqual(row[5], above[6])

    def test_actor_and_payload_columns_show_each_record(self) -> None:
        tables = _audit_rows(self._opened())
        for rows, outcome in zip(tables, pick(OUTCOMES, DEMO_CASES)):
            with self.subTest(case=outcome.case.case_id):
                self.assertEqual(len(rows), len(outcome.result.audit))
                for row, record in zip(rows, outcome.result.audit):
                    self.assertEqual(row[3], escape(record.actor))
                    match = re.fullmatch(r"<code>(.*)</code>", row[4])
                    self.assertIsNotNone(match)
                    shown = unescape(match.group(1))
                    full = json.dumps(record.payload, sort_keys=True, separators=(",", ":"), default=str)
                    if shown.endswith("…"):
                        self.assertEqual(len(shown), demo.AUDIT_PAYLOAD_CHARS)
                        self.assertTrue(full.startswith(shown[:-1]))
                    else:
                        self.assertEqual(shown, full)
        decided = tables[0][21]
        self.assertEqual(decided[2:4], ["<b>approval_decided</b>", "m.weber"])
        self.assertIn("&quot;state&quot;:&quot;approved&quot;", decided[4])

    def test_a_failed_execution_row_is_red_and_marked(self) -> None:
        record = BY_ID[TOOL_FAILURE_CASE].result.audit[15]
        self.assertEqual((record.event, record.payload.get("ok")), ("execute", False))
        html = render_demo(SUMMARIES, [BY_ID[TOOL_FAILURE_CASE]], audit_open=True)
        self.assertRegex(html, r'<tr class="critical"><td>15</td><td>[\d.]+</td><td><b>✕ execute</b></td>')

    def test_every_record_has_a_row_with_times_from_zero(self) -> None:
        tables = re.findall(r"<tbody>(.*?)</tbody>", self._opened().split("<details")[1])
        self.assertEqual([table.count("<tr") for table in tables], [33, 21])
        for table in tables:
            self.assertRegex(table, r"^<tr><td>0</td><td>0\.00</td><td><b>run_started</b></td>")

    def test_rejections_are_red_and_marked_and_approvals_are_amber(self) -> None:
        rows = re.findall(r'<tr class="(\w+)"><td>(\d+)</td><td>[\d.]+</td><td><b>([^<]+)</b>', self._opened())
        self.assertEqual(rows, [
            (SERIOUS, "20", "approval_requested"), (SERIOUS, "21", "approval_decided"),
            (CRITICAL, "8", "✕ validate"), (SERIOUS, "13", "approval_requested"), (SERIOUS, "14", "approval_decided"),
        ])


class PickTests(unittest.TestCase):
    def test_pick_returns_outcomes_in_requested_order(self) -> None:
        picked = pick(OUTCOMES, [ADVERSARIAL, INCIDENT])
        self.assertEqual([outcome.case.case_id for outcome in picked], [ADVERSARIAL, INCIDENT])

    def test_pick_raises_key_error_naming_every_unknown_id(self) -> None:
        with self.assertRaises(KeyError) as raised:
            pick(OUTCOMES, ["NO-SUCH-1", INCIDENT, "NO-SUCH-2"])
        self.assertEqual(raised.exception.args[0], "unknown case id(s): NO-SUCH-1, NO-SUCH-2")


if __name__ == "__main__":
    unittest.main()
