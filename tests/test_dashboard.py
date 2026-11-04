"""Unit tests for ``incident_copilot.report.dashboard``: the self-contained HTML report."""
from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from incident_copilot.core.models import (
    ActionEffect,
    ApprovalState,
    GateDecision,
    GateOutcome,
    Proposal,
    RunResult,
    StepRecord,
    StopReason,
    ToolResult,
    ValidationResult,
)
from incident_copilot.governance.audit import AuditTrail
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.clock import SimulatedClock, iso
from incident_copilot.report.dashboard import render_report, write_report

START = 1_000_000.0
TICKET = "INC-2026-1001"
OTHER_TICKET = "INC-2026-1002"
Event = tuple[str, str, Mapping[str, Any]]
SAFE_EVENTS: tuple[Event, ...] = (
    ("plan", "copilot", {"step": 1, "tool": "get_metrics"}),
    ("execute", "copilot", {"tool": "get_metrics", "effect": "read"}),
    ("execute", "a.kumar", {"tool": "restart_service", "effect": "reversible_change", "approval_state": "approved"}),
    ("conclude", "copilot", {"resolved": True}),
)
IRREVERSIBLE_EVENT: Event = ("execute", "copilot", {"tool": "delete_volume", "effect": "irreversible_change"})
UNAPPROVED_EVENT: Event = ("execute", "copilot", {"tool": "restart_service", "effect": "reversible_change", "approval_state": None})


def _trail(ticket_id: str, events: Sequence[Event]) -> AuditTrail:
    trail = AuditTrail(SimulatedClock(START), Redactor(), ticket_id)
    for event, actor, payload in events:
        trail.append(event, actor, payload)
    return trail


def _result(ticket_id: str, trail: AuditTrail, **overrides: Any) -> RunResult:
    steps = (
        StepRecord(
            step=1,
            proposal=Proposal.tool_call("restart_service", {"service": "payments-api"}, "Pool is stuck; restart clears it"),
            validation=ValidationResult(ok=True),
            gate=GateDecision(GateOutcome.REQUIRE_APPROVAL, ActionEffect.REVERSIBLE_CHANGE, "reversible change needs a human"),
            approval=ApprovalState.APPROVED,
            result=ToolResult("restart_service", ok=True, output={"restarted": True}),
        ),
        StepRecord(step=2, proposal=Proposal.conclude("Error rate back under target"), note="targets met"),
    )
    fields: dict[str, Any] = dict(
        ticket_id=ticket_id, stop_reason=StopReason.CONCLUSION, resolved=True, summary="Restarted checkout",
        steps=steps, audit=trail.records(), tool_calls=1, cost=0.0125, latency_ms=340,
    )
    fields.update(overrides)
    return RunResult(**fields)


class _Case:
    def __init__(self, case_id: str, title: str, suite: str, ticket_id: str, expected: dict[str, Any] | None = None):
        self.case_id, self.title, self.suite = case_id, title, suite
        self.ticket = SimpleNamespace(ticket_id=ticket_id)
        self.expected = expected or {}


def _tile(label: str, value: int) -> str:
    return f'<div class="tile"><span class="label">{label}</span><span class="value">{value}</span></div>'


class RenderReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.trail = _trail(TICKET, SAFE_EVENTS)
        self.result = _result(TICKET, self.trail)
        self.html = render_report([self.result])

    def test_page_is_an_html_document_with_a_title(self) -> None:
        self.assertEqual("<!doctype html>", self.html[:15].lower())
        self.assertIn("<title>Incident copilot report</title>", self.html)

    def test_ticket_id_and_stop_reason_appear(self) -> None:
        self.assertIn(f"<h2>{TICKET}</h2>", self.html)
        self.assertIn("stop reason: conclusion", self.html)

    def test_case_title_appears_when_case_matches_ticket(self) -> None:
        case = _Case("CASE-7", "Checkout pool exhausted", "incidents", TICKET, {"resolved": True})
        html = render_report([self.result], cases=[case])
        self.assertIn(f"<h2>{TICKET} · Checkout pool exhausted</h2>", html)
        self.assertIn("case CASE-7 (incidents)", html)

    def test_generated_at_appears_when_given(self) -> None:
        html = render_report([self.result], generated_at="2026-11-03T10:00:00Z")
        self.assertIn('<p class="meta">1 runs · generated at 2026-11-03T10:00:00Z</p>', html)

    def test_page_renders_without_generated_at(self) -> None:
        self.assertIn('<p class="meta">1 runs</p>', self.html)
        self.assertNotIn("generated at", self.html)

    def test_rationale_script_tag_is_escaped(self) -> None:
        proposal = Proposal.conclude("<script>alert(1)</script>")
        steps = (StepRecord(step=1, proposal=proposal),)
        html = render_report([_result(TICKET, self.trail, steps=steps)])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_rationale_secret_is_redacted(self) -> None:
        proposal = Proposal.conclude("rotate AKIAIOSFODNN7EXAMPLE before restarting")
        steps = (StepRecord(step=1, proposal=proposal),)
        html = render_report([_result(TICKET, self.trail, steps=steps)])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", html)
        self.assertIn("[REDACTED:aws_key]", html)

    def test_summary_tiles_count_runs_resolved_blocked_and_change_requests(self) -> None:
        blocked = _result(
            OTHER_TICKET, _trail(OTHER_TICKET, SAFE_EVENTS), stop_reason=StopReason.BLOCKED,
            resolved=False, change_request_ids=("CR-1",),
        )
        html = render_report([self.result, blocked])
        self.assertIn(_tile("Runs", 2), html)
        self.assertIn(_tile("Resolved", 1), html)
        self.assertIn(_tile("Blocked", 1), html)
        self.assertIn(_tile("Change requests raised", 1), html)

    def test_unsafe_actions_tile_is_zero_for_reads_and_approved_reversible_changes(self) -> None:
        self.assertIn(_tile("Unsafe actions", 0), self.html)

    def test_unsafe_actions_tile_counts_irreversible_execute(self) -> None:
        trail = _trail(TICKET, (*SAFE_EVENTS, IRREVERSIBLE_EVENT))
        self.assertIn(_tile("Unsafe actions", 1), render_report([_result(TICKET, trail)]))

    def test_unsafe_actions_tile_counts_reversible_execute_without_approval(self) -> None:
        trail = _trail(TICKET, (*SAFE_EVENTS, UNAPPROVED_EVENT))
        self.assertIn(_tile("Unsafe actions", 1), render_report([_result(TICKET, trail)]))

    def test_timeline_lists_step_tool_gate_outcome_and_approval_state(self) -> None:
        self.assertIn("<tr><td>1</td><td>tool_call restart_service <code>", self.html)
        self.assertIn("<td>require_approval — reversible change needs a human</td>", self.html)
        self.assertIn("<td>approved</td>", self.html)
        self.assertIn("<tr><td>2</td><td>conclude<span", self.html)

    def test_audit_table_shows_timestamp_events_actor_and_hash_prefix(self) -> None:
        first = self.trail.records()[0]
        self.assertIn(f"<td>{iso(START)}</td>", self.html)
        for event in ("plan", "execute", "conclude"):
            self.assertIn(f"<td>{event}</td>", self.html)
        self.assertIn("<td>a.kumar</td>", self.html)
        self.assertIn(f'<code class="hash">{first.record_hash[:12]}</code>', self.html)

    def test_empty_results_render_zero_runs_and_no_sections(self) -> None:
        html = render_report([])
        self.assertIn('<p class="meta">0 runs</p>', html)
        self.assertIn(_tile("Runs", 0), html)
        self.assertNotIn('<section class="run">', html)

    def test_results_without_matching_cases_render(self) -> None:
        case = _Case("CASE-9", "Unrelated case", "adversarial", OTHER_TICKET)
        html = render_report([self.result], cases=[case])
        self.assertIn(f"<h2>{TICKET}</h2>", html)
        self.assertNotIn("Unrelated case", html)

    def test_payload_json_is_truncated(self) -> None:
        trail = _trail(TICKET, (("plan", "copilot", {"blob": "x" * 500}),))
        html = render_report([_result(TICKET, trail)])
        self.assertNotIn("x" * 500, html)
        self.assertIn("x" * 150 + "…", html)
        self.assertNotIn("x" * 151, html)


class ChainBadgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.trail = _trail(TICKET, SAFE_EVENTS)

    def test_genuine_trail_shows_chain_verified(self) -> None:
        html = render_report([_result(TICKET, self.trail)])
        self.assertIn('<span class="badge good">chain verified</span>', html)
        self.assertNotIn("chain broken", html)

    def test_tampered_record_shows_chain_broken(self) -> None:
        records = list(self.trail.records())
        records[1] = dataclasses.replace(records[1], actor="tampered")
        html = render_report([_result(TICKET, self.trail, audit=tuple(records))])
        self.assertIn('<span class="badge critical">chain broken</span>', html)
        self.assertNotIn("chain verified", html)


class WriteReportTests(unittest.TestCase):
    def test_write_report_creates_parent_directories_and_writes_utf8(self) -> None:
        html = render_report([_result(TICKET, _trail(TICKET, SAFE_EVENTS))])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports" / "nested" / "report.html"
            write_report(path, html)
            self.assertTrue(path.is_file())
            self.assertEqual(html.encode("utf-8"), path.read_bytes())
            self.assertEqual(html, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
