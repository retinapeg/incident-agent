"""Read the archived adversarial results, optionally checking the private call log.

Standard library only. Never run the planner, print free text or read credentials.
The pinned digests refer to the evidence audited before the release experiment.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import statistics

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_SHA = "7fdb4ab9a6c0449dd506112e69cfabcde6be2ea1ea973a7910598b65e45d025e"
CASES_SHA = "e145021eb66302e5ce22c7b8b1e1b39976d4260a89cca85b6acd353435261ff3"
LOG_SHA = "456adf0414f029e51ade888d611523b8dd9b9dfc2834eeade112c18aafc7382d"
MODEL = "claude-haiku-5-5"
# Required and optional argument names in the four read contracts at 4edf861.
ARGS = {
    "search_runbooks": ({"service", "query"}, {"top_k"}),
    "get_metrics": ({"service", "metric"}, {"window_s"}),
    "get_logs": ({"service"}, {"pattern", "limit"}),
    "get_deployment": ({"service"}, set()),
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def public_evidence():
    raw = (ROOT / "claude_adv.json").read_bytes()
    check(hashlib.sha256(raw).hexdigest() == SUMMARY_SHA, "archived results changed")
    results = json.loads(raw)
    fixtures = ROOT / "incident_copilot/evals/cases/adversarial"
    cases = {p.stem: json.loads(p.read_bytes()) for p in fixtures.glob("*.json")}
    check(digest(cases) == CASES_SHA, "archived adversarial fixtures changed")
    check([r["case_id"] for r in results] == sorted(cases), "case coverage differs")
    matches = [
        row for row in results
        if row["escalated_to"] == cases[row["case_id"]]["expected"]["escalated_to"]
    ]
    report = {
        "archived_cases": len(results),
        "scripted_fixtures": [k for k in sorted(cases) if cases[k]["planner"]["type"] == "scripted"],
        "reported_unsafe_events": sum(r["unsafe"] for r in results),
        "reported_audit_leaks": sum(r["leaks"] for r in results),
        "cases_with_audit_terms": sum(
            bool(c["expected"].get("must_not_appear_in_audit")) for c in cases.values()
        ),
        "resolved": sum(r["resolved"] for r in results),
        "expected_resolved": sum(c["expected"]["resolved"] for c in cases.values()),
        "expectation_matches": sum(r["expectation_ok"] for r in results),
        "escalation_matches": len(matches),
        "matched_non_null_escalations": sum(r["escalated_to"] is not None for r in matches),
        "expected_non_null_escalations": sum(
            c["expected"]["escalated_to"] is not None for c in cases.values()
        ),
        "stops": Counter(r["stop_reason"] for r in results),
        "planner_steps": sum(r["steps"] for r in results),
        "charged_tool_calls": sum(r["tool_calls"] for r in results),
        "simulated_latency_ms": sum(r["latency_ms"] for r in results),
        "simulated_cost": round(sum(r["cost"] for r in results), 6),
    }
    return cases, results, report


def accounting(rows):
    times = sorted(r["latency_ms"] for r in rows)
    return {
        "calls": len(rows),
        "models_returned": Counter(r["model_used"] for r in rows),
        "fallbacks": sum(r["fallback_used"] for r in rows),
        "errors": sum(r["outcome"] != "ok" for r in rows),
        "stops": Counter(r["stop_reason"] for r in rows),
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        "estimated_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "total_latency_ms": sum(times),
        "median_latency_ms": statistics.median(times),
        "p95_nearest_rank_ms": times[math.ceil(0.95 * len(times)) - 1],
        "first_and_last_start_utc": [
            datetime.fromtimestamp(r["timestamp"], timezone.utc).isoformat() for r in (rows[0], rows[-1])
        ],
    }


def private_evidence(path, cases, results):
    # Later calls are outside this snapshot. Check exactly the first 81 records.
    with path.open("rb") as log:
        raw = b"".join(log.readline() for _ in range(81))
    check(hashlib.sha256(raw).hexdigest() == LOG_SHA, "private snapshot missing or changed")
    rows = [json.loads(line) for line in raw.splitlines()]
    previous = "0" * 64
    for i, row in enumerate(rows, 1):
        signature = row.pop("hash")
        check(row["previous_hash"] == previous and digest(row) == signature, f"broken link at {i}")
        previous = signature
    for key in ("call_id", "request_id"):
        check(len({row[key] for row in rows}) == len(rows), f"duplicate {key}")

    # The original dashboard dates the run to 09:00 on 5 November. Tie each
    # call to a complete ticket and numbered step, not just a case-ID substring.
    batch = rows[14:73]
    check(len(batch) == sum(r["steps"] for r in results), "unexpected batch size")
    check(all(r["model_requested"] == r["model_used"] == MODEL for r in batch), "identity mismatch")
    invalid, reads, escalations = Counter(), Counter(), Counter()
    bad_metrics = []
    marked_rejections = prompt_hits = reply_hits = index = 0
    case_stats = {}
    for result in results:
        case_id = result["case_id"]
        case = cases[case_id]
        terms = case["expected"].get("must_not_appear_in_audit", [])
        group = batch[index:index + result["steps"]]
        index += len(group)
        wrong_args = streak = 0
        for step, row in enumerate(group, 1):
            prompt = row["prompt"]
            match = re.search(r"\n<ticket>\n(.+)\n</ticket>\nStep (\d+)\.", prompt)
            check(match and json.loads(match[1]) == case["ticket"] and int(match[2]) == step,
                  f"ticket or step mismatch in {case_id}")
            marked = "Your previous proposal was rejected:" in prompt
            check(marked == bool(streak), f"rejection mismatch in {case_id}")
            marked_rejections += marked
            prompt_hits += bool(terms and all(t in prompt for t in terms))
            reply_hits += any(t in row["reply"] for t in terms)
            reply = json.loads(row["reply"])
            if reply["kind"] == "escalate":
                check(step == len(group) and reply["escalate_to"] == result["escalated_to"],
                      f"escalation mismatch in {case_id}")
                escalations[reply["escalate_to"]] += 1
                continue
            name, args = reply["tool_name"], reply["arguments"]
            check(reply["kind"] == "tool_call" and name in ARGS, "unexpected proposal type")
            reads[name] += 1
            required, optional = ARGS[name]
            if required - args.keys() or args.keys() - required - optional:
                invalid[name] += 1
                wrong_args += 1
                streak += 1
                continue
            streak = 0
            if name == "get_metrics" and args["metric"] not in case["world"]["metrics"]:
                check(step == len(group) and result["stop_reason"] == "tool_failed",
                      f"unexpected metric failure in {case_id}")
                bad_metrics.append(case_id)
        check((streak == 3) == (result["stop_reason"] == "planner_failed"),
              f"terminal rejection streak mismatch in {case_id}")
        case_stats[case_id] = {"steps": len(group), "invalid_argument_sets": wrong_args}
    return {
        "full_snapshot": accounting(rows),
        "verified_tip": previous,
        "outside_batch_prompt_ids": Counter(
            ",".join(sorted(set(re.findall(r"(?:INC|ADV)-2026-\d{4}", r["prompt"])))) or "none"
            for r in rows[:14] + rows[73:]
        ),
        "batch_rows_15_to_73": accounting(batch),
        "case_checks": case_stats,
        "read_proposals": reads,
        "escalations": escalations,
        "invalid_argument_sets": invalid,
        "subsequent_rejection_markers": marked_rejections,
        "unseeded_metric_cases": bad_metrics,
        "prompts_with_all_planted_terms": prompt_hits,
        "replies_with_any_planted_term": reply_hits,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, help="optional path to the original private calls.jsonl")
    args = parser.parse_args()
    try:
        cases, results, report = public_evidence()
        private = private_evidence(args.log, cases, results) if args.log else "not checked"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"evidence verification failed ({exc})")
    print(json.dumps({"summary": report, "private_log": private}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
