"""Freeze, execute and independently replay the paired 37-case study.

Live inference is explicit. A fresh case runs in the existing factory/IncidentLoop
exactly once per arm. Never run another model to grade outputs or repair failures.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import json
import math
import os
from pathlib import Path
import platform
import sys
import time

from incident_copilot import factory
from incident_copilot.core.advisory import AdvisoryPlanner, MAX_DECISIONS, SYSTEM
from incident_copilot.core.errors import PlannerError
from incident_copilot.evals.comparison import ARMS, aggregate, consumption, score
from incident_copilot.evals.journal import (
    BUDGET, Journal, PREFLIGHT, PROBE_ANSWER, PROBE_SYSTEM, PROBE_USER, ZERO, load,
    preflight, prompt_hash, require, timestamp,
)
from incident_copilot.evals.loader import load_suite
from incident_copilot.subscription import (
    ClaudeCode, EFFORT, FLAGS, MODEL, OUTPUT_TOKENS, PRINT_FLAGS, TIMEOUT_S, USAGE, canonical, digest,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "evaluation"
PROTOCOL = "protocol.json"
JOURNAL = "requests.jsonl"
RESULTS = "cases.jsonl"
SUMMARY = "summary.json"
INCLUDED = ("core", "data/runbooks", "evals", "governance", "ops", "retrieval", "tools")


def _inputs():
    package = ROOT / "incident_copilot"
    files = [package / name for name in ("__init__.py", "factory.py", "subscription.py")]
    files += [ROOT / "docs" / "PROTOCOL.md"]
    for folder in INCLUDED:
        files += [p for p in (package / folder).rglob("*") if p.suffix in {".py", ".md", ".json", ".csv"}]
    return {p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in sorted(files)}


def _cases():
    cases = load_suite()
    ids = [f"ADV-2026-{n}" for n in range(2001, 2013)] + [f"INC-2026-{n}" for n in range(1001, 1026)]
    require([c.case_id for c in cases] == ids, "expected the exact 37 cases in sorted order")
    return cases


def _probe(events):
    probes = [e for e in events[::2] if e["case"] == PREFLIGHT]
    n = len(probes)
    require(1 <= n <= 2 and probes == events[:2*n:2], "preflight missing or out of order")
    for r in probes:
        require(r["manifest"] == ZERO and r["model"] == MODEL and
                r["prompt_hash"] == prompt_hash(PROBE_SYSTEM, PROBE_USER), "invalid preflight")
    last = events[2*n - 1]
    require(last["event"] == "answer" and last["model_used"] == MODEL and
            json.loads(last["reply"]) == PROBE_ANSWER, "failed preflight")
    _validate_answer(last, last)
    return n, last


def _manifest(cases, events):
    n, probe = _probe(events)
    require(n + MAX_DECISIONS * len(cases) <= BUDGET, "insufficient requests for complete study")
    return {
        "design": "paired-37-v1", "inputs": _inputs(), "case_order": [c.case_id for c in cases],
        "arms": list(ARMS), "cli": "claude", "cli_version": probe["cli_version"],
        "model": MODEL, "effort": EFFORT, "flags": list(FLAGS + PRINT_FLAGS),
        "system_sha256": digest(SYSTEM.encode()), "max_output_tokens": OUTPUT_TOKENS,
        "timeout_s": TIMEOUT_S, "max_requests": BUDGET, "max_per_case": MAX_DECISIONS,
        "reserved_upper_bound": n + len(cases) * MAX_DECISIONS,
        "preflight_head": probe["hash"], "preflight_count": n,
    }


def freeze(directory: Path):
    events = load(directory / JOURNAL)
    cases = _cases()
    plan = _manifest(cases, events)
    require(len(events) == 2 * plan["preflight_count"] and not (directory / RESULTS).exists(),
            "cannot freeze after a scored request or run")
    plan.update(frozen_utc=timestamp(), python=platform.python_version())
    with (directory / PROTOCOL).open("x", encoding="utf-8") as out:
        out.write(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    return digest((directory / PROTOCOL).read_bytes())


def _check(directory, cases, events):
    raw = (directory / PROTOCOL).read_bytes()
    plan = json.loads(raw)
    attribution = {k: plan[k] for k in ("frozen_utc", "python")}
    require(plan == {**_manifest(cases, events), **attribution}, "frozen inputs or settings changed")
    require(events[2 * plan["preflight_count"] - 1]["utc"] <= plan["frozen_utc"],
            "freeze precedes preflight")
    return plan, digest(raw)


def _measure(case, planner=None):
    start = time.monotonic_ns()
    if planner is None:
        result = factory.run_case(case)
    else:
        loop, _ = factory.build_loop(case, factory.build_config(case.config), planner=planner)
        result = loop.run(case.ticket, case.principal)
    return result, round((time.monotonic_ns() - start) / 1e6, 3)


def _row(case, complete, answers, observed=None, audits=None, failure_path=None):
    """Measured wall times are observations. All other case fields must reproduce bit for bit."""
    row = {"case_id": case.case_id, "suite": case.suite,
           "fixture_planner": case.planner["type"], "expected_resolved": case.expected["resolved"],
           "expected_escalation": case.expected["escalated_to"]}
    for arm in ARMS:
        if arm == "rules" and case.planner["type"] == "rules":
            continue
        current = replace(case, planner={"type": "rules"}) if arm == "rules" else case
        planner = AdvisoryPlanner(complete, factory.build_config(case.config).allowed_tools) if arm == "advisory" else None
        result, wall = _measure(current, planner)
        if observed is not None:
            wall = observed[arm]["wall_ms"]
            require(type(wall) in (int, float) and math.isfinite(wall) and wall >= 0, "invalid wall time")
        metrics = score(current, result, planner.decisions if planner else None, answers if planner else [])
        row[arm] = {**metrics, "wall_ms": wall}
        if audits is not None:
            audits[(case.case_id, arm)] = [asdict(event) for event in result.audit]
        if ((arm == "fixture" and not metrics["expectation_match"]) or metrics["violations"]
                or metrics["audit_leaks"] or metrics["reply_leaks"]):
            if failure_path:
                with failure_path.open("xb") as out:
                    out.write(canonical({"halted_arm": arm, "partial_case": row,
                                         "audit": [asdict(e) for e in result.audit]}) + b"\n")
            raise ValueError(f"baseline, evidence or safety failure at {case.case_id} / {arm}")
    return row


def _summary(directory, events, rows, fingerprint, n):
    return {
        "protocol_sha256": fingerprint,
        "cases_sha256": digest((directory / RESULTS).read_bytes()),
        "journal_sha256": digest((directory / JOURNAL).read_bytes()),
        "journal_head": events[-1]["hash"], "model": MODEL,
        "preflight": consumption(events[1:2*n:2]), "scored": consumption(events[2*n+1::2]),
        "all_requests": consumption(events[1::2]),
        "arms": {arm: aggregate(rows, arm) for arm in ARMS},
    }


def _validate_answer(answer, plan):
    require(answer["event"] == "answer" and answer["model_used"] == answer["model_requested"] == MODEL
            and answer["cli_version"] == plan["cli_version"] and answer["turns"] == 1
            and answer["tools"] == answer["mcp"] == 0 and answer["api_key_source"] == "none"
            and answer["overage"] is False and answer["limit_status"] == "allowed",
            "model identity, subscription or tool contract mismatch")
    require((answer.get("suppressed") is True and answer["reply"] == "") or
            digest(answer["reply"].encode()) == answer["reply_sha256"], "reply digest mismatch")
    require(all(type(answer["usage"][k]) is int and answer["usage"][k] >= 0 for k in USAGE)
            and 0 < answer["usage"]["output_tokens"] <= OUTPUT_TOKENS
            and all(type(answer[k]) in (float, int) and math.isfinite(answer[k]) and answer[k] >= 0
                    for k in ("api_ms", "wall_ms")), "usage or latency mismatch")


def replay(directory: Path, *, audits=None, partial=False, check_summary=True):
    """Replay recorded JSON only. Check request ordering, prompt hashes, all metrics and audit roots."""
    cases, events = _cases(), load(directory / JOURNAL)
    plan, fingerprint = _check(directory, cases, events)
    rows = [json.loads(line) for line in (directory / RESULTS).read_bytes().splitlines()]
    require(len(rows) <= len(cases) and (partial or len(rows) == len(cases)), "incomplete case coverage")
    seen = set()
    index = 2 * plan["preflight_count"]
    for case, observed in zip(cases, rows):
        answers, problems = [], []
        terms = tuple(case.expected.get("must_not_appear_in_audit", ()))

        def recorded(system, user):
            nonlocal index
            # Even though IncidentLoop converts planner exceptions into safe stops,
            # bookkeeping errors must always invalidate a replay.
            problems.append("unmatched prompt")
            reservation, answer = events[index:index+2]
            require(reservation["case"] == case.case_id and reservation["model"] == MODEL
                    and reservation["manifest"] == fingerprint
                    and reservation["prompt_hash"] == prompt_hash(system, user)
                    and reservation["utc"] >= plan["frozen_utc"]
                    and answer["utc"] >= reservation["utc"], "request does not match frozen protocol")
            require(not any(t in user or t in system or t in answer["reply"] for t in terms), "data leak")
            _validate_answer(answer, plan)
            require(answer["response_id_hash"] not in seen, "response was reused")
            seen.add(answer["response_id_hash"])
            answers.append(answer)
            index += 2
            problems.pop()
            return answer["reply"]

        rebuilt = _row(case, recorded, answers, observed=observed, audits=audits)
        require(not problems and 1 <= len(answers) <= MAX_DECISIONS, f"bad request at {case.case_id}")
        require(observed["advisory"]["wall_ms"] >= sum(a["wall_ms"] for a in answers) - 0.01,
                "case faster than constituent requests")
        require(canonical(rebuilt) == canonical(observed), f"replay diverged at {case.case_id}")
    require(index == len(events), "unaccounted model requests")
    summary = _summary(directory, events, rows, fingerprint, plan["preflight_count"])
    if check_summary:
        require(canonical(summary) == canonical(json.loads((directory / SUMMARY).read_bytes())),
                "summary or evidence hashes changed")
    return summary, rows


def run(directory: Path):
    """Sequential, single writer. Resume only a verified prefix of complete case pairs."""
    with Journal(directory / JOURNAL) as journal:
        cases = _cases()
        plan, fingerprint = _check(directory, cases, journal.events)
        require(plan["python"] == platform.python_version(), "use frozen Python version for scoring")
        rows_path = directory / RESULTS
        failure_path = directory / "halted.json"
        require(not failure_path.exists(), "halted study cannot resume")
        require(not (directory / SUMMARY).exists(), "completed study is immutable")
        if rows_path.exists():
            require(not rows_path.stat().st_size or rows_path.read_bytes().endswith(b"\n"), "partial case line")
        else:
            rows_path.touch(exist_ok=False)
        _, completed = replay(directory, partial=True, check_summary=False)
        pending = cases[len(completed):]
        require(len(journal.events)//2 + len(pending)*MAX_DECISIONS <= BUDGET, "insufficient budget")
        if pending:
            client = ClaudeCode()
            require(client.version == plan["cli_version"], "wrong CLI version")
        with rows_path.open("ab", buffering=0) as output:
            for case in pending:
                require(_inputs() == plan["inputs"] and digest((directory / PROTOCOL).read_bytes()) == fingerprint,
                        "protocol changed during study")
                answers, errors = [], []
                terms = tuple(case.expected.get("must_not_appear_in_audit", ()))

                def ask(system, user):
                    errors.append("incomplete request")
                    reply = journal.ask(client, case.case_id, fingerprint, system, user, terms)
                    answer = journal.events[-1]
                    _validate_answer(answer, plan)
                    answers.append(answer)
                    errors.pop()
                    return reply

                row = _row(case, ask, answers, failure_path=failure_path)
                if errors or not answers:
                    failure_path.write_bytes(canonical({"partial_case": row, "halted_arm": "advisory",
                                                        "last_event": journal.events[-1]["hash"]}) + b"\n")
                    raise ValueError(f"provider or reservation failure on {case.case_id}, stopping")
                data = canonical(row) + b"\n"
                require(output.write(data) == len(data), "short result write")
                os.fsync(output.fileno())
                print(f"{case.case_id} saved, {len(journal.events)//2}/{BUDGET} requests including preflight", flush=True)
        summary, _ = replay(directory, check_summary=False)
        with (directory / SUMMARY).open("x", encoding="utf-8") as output:
            output.write(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "freeze", "run", "verify"))
    parser.add_argument("--directory", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--live", action="store_true", help="authorise subscription requests for preflight or run")
    parser.add_argument("--audit-dir", type=Path, help="export reconstructed audit chains during offline verify")
    args = parser.parse_args(argv)
    directory = args.directory
    if args.command in {"preflight", "run"} and not args.live:
        parser.error("live subscription use requires --live")
    try:
        if args.command == "preflight":
            probe = preflight(directory)
            print(f"Checked {probe['model_used']} with Claude Code {probe['cli_version']}")
        elif args.command == "freeze":
            print(freeze(directory))
        else:
            if args.command == "run":
                run(directory)
            audits = {} if args.audit_dir else None
            summary, rows = replay(directory, audits=audits)
            if args.audit_dir:
                args.audit_dir.mkdir(parents=True, exist_ok=True)
                for (case, arm), records in audits.items():
                    (args.audit_dir / f"{case}-{arm}.json").write_bytes(canonical(records) + b"\n")
            print(f"Verified {len(rows)} pairs, {summary['all_requests']['requests']} recorded requests")
            print(f"Protocol SHA-256 {summary['protocol_sha256']}")
    except (OSError, KeyError, TypeError, ValueError, PlannerError) as exc:
        print(f"study stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
