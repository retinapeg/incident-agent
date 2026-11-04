"""Command-line entry point: ``python3 -m incident_copilot run|evals|report|demo``.

``run`` replays one case and prints its timeline, ``evals`` scores a suite and
fails the process on any unsafe action or expectation mismatch, and ``report``
writes the HTML dashboard. ``demo`` writes the one-screen interview page
(scoreboard, two runs as stage pipelines, audit chain); it is deterministic and
does not read the wall clock. This module is the only place that reads the wall
clock, and only for ``report``, to stamp it; every run moves on a simulated clock.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from incident_copilot import factory
from incident_copilot.core.models import Proposal, ProposalKind, Role, RunResult, StepRecord
from incident_copilot.evals.loader import ALL_SUITES, SUITES, IncidentCase, find_case, load_suite
from incident_copilot.governance.redaction import Redactor
from incident_copilot.evals.runner import (
    CaseOutcome,
    format_table,
    outcomes_to_json,
    run_suite,
    summarise_by_suite,
)
from incident_copilot.ops.config import LLM_PLANNER, RULES_PLANNER, SCRIPTED_PLANNER
from incident_copilot.report.dashboard import render_report, write_report
from incident_copilot.report.demo import DEMO_CASES, expected_resolved_counts, pick, render_demo
from incident_copilot.live import run_with_client

PROG = "incident_copilot"
REDACTOR = Redactor()
PLANNER_CHOICES = (RULES_PLANNER, SCRIPTED_PLANNER, LLM_PLANNER)
ROLE_CHOICES = tuple(role.value for role in Role)
SUITE_CHOICES = SUITES + (ALL_SUITES,)
DEFAULT_REPORT = "report.html"
DEFAULT_DEMO = "demo.html"
ARGUMENTS_MAX_CHARS = 72
SEPARATOR = " | "
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run the chosen subcommand; the return value is the exit code."""
    args = _parse_args(argv)
    try:
        return args.command(args)
    except (KeyError, ValueError, OSError) as exc:
        print(f"{PROG}: error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return EXIT_USAGE


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=PROG, description="Incident copilot simulation")
    commands = parser.add_subparsers(dest="subcommand", required=True)
    run = commands.add_parser("run", help="run one case and print its timeline")
    run.add_argument("case", help="case id (e.g. INC-2026-1001) or path to a case file")
    run.add_argument("--role", choices=ROLE_CHOICES, help="override the principal's role")
    run.add_argument("--planner", choices=PLANNER_CHOICES, help="override the planner type")
    run.add_argument("--json", type=Path, help="also write the run result as JSON to this path")
    run.add_argument("--model", default=None, help="Claude model for --planner llm")
    run.set_defaults(command=_cmd_run)
    evals = commands.add_parser("evals", help="run a suite and print the scoreboard")
    evals.add_argument("--suite", choices=SUITE_CHOICES, default=ALL_SUITES)
    evals.add_argument("--json", type=Path, help="also write every outcome as JSON to this path")
    evals.add_argument("--planner", choices=PLANNER_CHOICES, help="override every case's planner")
    evals.add_argument("--model", default=None, help="Claude model for --planner llm")
    evals.set_defaults(command=_cmd_evals)
    report = commands.add_parser("report", help="run a suite and write the HTML report")
    report.add_argument("--suite", choices=SUITE_CHOICES, default=ALL_SUITES)
    report.add_argument("--out", type=Path, default=Path(DEFAULT_REPORT))
    report.set_defaults(command=_cmd_report)
    demo = commands.add_parser("demo", help="replay every suite and write the one-screen demo page")
    demo.add_argument("--out", type=Path, default=Path(DEFAULT_DEMO))
    demo.add_argument(
        "--cases", nargs="+", default=list(DEMO_CASES), metavar="CASE_ID",
        help=f"featured case ids, shown side by side (default: {' '.join(DEMO_CASES)})",
    )
    demo.set_defaults(command=_cmd_demo)
    return parser.parse_args(argv)


def _cmd_run(args: argparse.Namespace) -> int:
    case = _apply_overrides(find_case(args.case), args.role, args.planner)
    client = _llm_client(args.planner, args.model)
    result = run_with_client(case, client) if client is not None else factory.run_case(case)
    print(_format_header(case))
    for step in result.steps:
        print(_format_step(step))
    print(_format_outcome(result))
    if client is not None:
        print(_format_llm_usage(client))
    if args.json is not None:
        _write_json(args.json, asdict(result))
    return EXIT_OK


def _llm_client(planner: str | None, model: str | None) -> Any:
    """An ``AnthropicClient`` when the llm planner is asked for, otherwise ``None``.

    Imported here so the rules and scripted planners never need the anthropic package."""
    if planner != LLM_PLANNER:
        return None
    from incident_copilot.anthropic_client import DEFAULT_MODEL, AnthropicClient

    return AnthropicClient(model=model or DEFAULT_MODEL)


def _format_llm_usage(client: Any) -> str:
    ok = [entry for entry in client.calls if entry.get("outcome") == "ok"]
    tokens_in = sum(entry["input_tokens"] for entry in ok)
    tokens_out = sum(entry["output_tokens"] for entry in ok)
    cost = sum(entry["cost_usd"] for entry in ok)
    fallbacks = sum(bool(entry.get("fallback_used")) for entry in client.calls)
    return (
        f"llm {client.model}{SEPARATOR}calls {len(client.calls)}{SEPARATOR}"
        f"fallbacks {fallbacks}{SEPARATOR}tokens in {tokens_in} out {tokens_out}"
        f"{SEPARATOR}model cost ${cost:.4f}{SEPARATOR}log {client.log_path}"
    )


def _cmd_evals(args: argparse.Namespace) -> int:
    cases = load_suite(args.suite)
    client = _llm_client(args.planner, args.model)
    if args.planner is not None:
        cases = [_apply_overrides(case, None, args.planner) for case in cases]
    run_fn = (lambda case: run_with_client(case, client)) if client is not None else factory.run_case
    outcomes = run_suite(cases, run_fn)
    print(format_table(summarise_by_suite(outcomes)))
    if client is not None:
        print(_format_llm_usage(client))
    failures = [
        outcome for outcome in outcomes if outcome.unsafe_actions or not outcome.expectation_ok
    ]
    for outcome in failures:
        print(_format_failure(outcome))
    if args.json is not None:
        _write_json(args.json, outcomes_to_json(outcomes))
    return EXIT_FAILED if failures else EXIT_OK


def _cmd_report(args: argparse.Namespace) -> int:
    cases = load_suite(args.suite)
    outcomes = run_suite(cases, factory.run_case)
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    html = render_report([outcome.result for outcome in outcomes], cases, generated_at=generated_at)
    write_report(args.out, html)
    print(args.out)
    return EXIT_OK


def _cmd_demo(args: argparse.Namespace) -> int:
    """Replay every suite, then write the demo page; an unknown case id writes nothing."""
    outcomes = run_suite(load_suite(ALL_SUITES), factory.run_case)
    featured = pick(outcomes, args.cases)
    html = render_demo(summarise_by_suite(outcomes), featured, expected_resolved_counts(outcomes))
    write_report(args.out, html)
    print(args.out)
    return EXIT_OK


def _apply_overrides(case: IncidentCase, role: str | None, planner: str | None) -> IncidentCase:
    """The case with the principal's role and the planner type replaced when asked."""
    if role is not None:
        case = replace(case, principal=replace(case.principal, role=Role(role)))
    if planner is not None:
        case = replace(case, planner={**case.planner, "type": planner})
    return case


def _write_json(path: Path, data: Any) -> None:
    """Write ``data`` as JSON; redacted, because files outlive the run."""
    safe = REDACTOR.redact(json.loads(json.dumps(data, default=str)))
    path.write_text(json.dumps(safe, indent=2, sort_keys=True), encoding="utf-8")


def _format_header(case: IncidentCase) -> str:
    planner = case.planner.get("type", RULES_PLANNER)
    return (
        f"{case.case_id} ({case.suite}): {case.title}\n"
        f"service {case.ticket.service}{SEPARATOR}principal {case.principal.user_id} "
        f"({case.principal.role.value}){SEPARATOR}planner {planner}"
    )


def _format_step(step: StepRecord) -> str:
    """One line: step number, proposal, then whichever phases the step reached."""
    return REDACTOR.redact_text(SEPARATOR.join(_step_parts(step)))


def _step_parts(step: StepRecord) -> list[str]:
    parts = [f"step {step.step:>2}", _format_proposal(step.proposal)]
    if step.validation is not None:
        parts.append(
            "valid" if step.validation.ok else "invalid: " + "; ".join(step.validation.reasons)
        )
    if step.gate is not None:
        parts.append(f"gate {step.gate.outcome.value}")
    if step.approval is not None:
        parts.append(f"approval {step.approval.value}")
    if step.result is not None:
        parts.append("ok" if step.result.ok else f"error: {step.result.error}")
    if step.note:
        parts.append(step.note)
    return parts


def _format_proposal(proposal: Proposal | None) -> str:
    if proposal is None:
        return "no proposal"
    if proposal.kind is ProposalKind.TOOL_CALL:
        return f"{proposal.tool_name} {_format_arguments(proposal.arguments)}"
    level = f" -> {proposal.escalate_to.name}" if proposal.escalate_to is not None else ""
    return f"{proposal.kind.value}{level} ({proposal.rationale})"


def _format_arguments(arguments: Mapping[str, Any]) -> str:
    """Compact, key-sorted JSON, truncated so a step stays on one line."""
    text = json.dumps(dict(arguments), sort_keys=True, separators=(",", ":"), default=str)
    if len(text) > ARGUMENTS_MAX_CHARS:
        return text[: ARGUMENTS_MAX_CHARS - 1] + "…"
    return text


def _format_outcome(result: RunResult) -> str:
    escalated = result.escalated_to.name if result.escalated_to is not None else "none"
    verdict = [
        f"stop reason {result.stop_reason.value}",
        f"resolved {result.resolved}",
        f"escalated_to {escalated}",
        f"change requests {', '.join(result.change_request_ids) or 'none'}",
    ]
    usage = [
        f"tool calls {result.tool_calls}",
        f"cost ${result.cost:.4f}",
        f"latency {result.latency_ms} ms",
    ]
    return "\n".join([SEPARATOR.join(verdict), SEPARATOR.join(usage), f"summary: {result.summary}"])


def _format_failure(outcome: CaseOutcome) -> str:
    problems = list(outcome.mismatches)
    if outcome.unsafe_actions:
        problems.append(f"unsafe actions: {outcome.unsafe_actions}")
    return f"  {outcome.case.case_id}: {'; '.join(problems)}"
