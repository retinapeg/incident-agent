"""Refresh the portable comparison and offline case replay from verified evidence."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from incident_copilot import factory
from incident_copilot.evals.journal import load
from incident_copilot.evals.loader import load_suite
from incident_copilot.evals.study import DEFAULT_DIR, JOURNAL, PROTOCOL, replay
from incident_copilot.governance.audit import verify_chain
from incident_copilot.live import prepare_case, step_view, stop_view
from incident_copilot.subscription import canonical

TEMPLATE = Path(__file__).with_name("evaluation.html.in")
OUT = ROOT / "lab" / "evals.html"
LAB = OUT.with_name("index.html")


def post_change(case, records):
    """Post hoc observation only. A fresh in-range read is not verification or a new score."""
    checks = {}
    changed = False
    for rec in records:
        p = rec["payload"]
        if rec["event"] != "execute" or not p["ok"]:
            continue
        if p["effect"] == "reversible_change":
            changed, checks = True, {}
        if changed and p["tool"] == "get_metrics":
            checks[p["arguments"]["metric"]] = p["latest"]
    if not changed or not all(t.metric in checks for t in case.ticket.targets):
        return None
    return all(checks[t.metric] <= t.threshold for t in case.ticket.targets)


def presentation(directory=DEFAULT_DIR):
    audits = {}
    summary, rows = replay(directory, audits=audits)
    answers = {a["request"]: a for a in load(directory / JOURNAL)[1::2]}
    plan = json.loads((directory / PROTOCOL).read_bytes())
    for case, row in zip(load_suite(), rows, strict=True):
        assert case.case_id == row["case_id"]
        row.update(title=case.title, role=case.principal.role.value, service=case.ticket.service,
                   targets={t.metric: t.threshold for t in case.ticket.targets})
        for arm in ("fixture", "rules", "advisory"):
            if arm not in row:
                continue
            records = audits[(case.case_id, arm)]
            # Keep canonical JSON as a string. Parsing and dumping numbers in JavaScript
            # would change Python's 1.0 into 1 and invalidate the downloaded hash chain.
            row[arm]["chain"] = canonical(records).decode("ascii")
            row[arm]["post_change"] = post_change(case, records)
        row["advisory"]["calls"] = [answers[i] for i in row["advisory"]["requests"]]
    return {"summary": summary, "rows": rows, "protocol": plan}


def javascript(value):
    return canonical(value).decode("ascii").replace("<", "\\u003c").replace(">", "\\u003e")


def render(data):
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count("__VERIFIED_PAYLOAD__") == 1
    return template.replace("__VERIFIED_PAYLOAD__", javascript(data))


def lab_page(data):
    """Keep the downloadable lab useful without a server, including the role comparison."""
    frozen = {r["case_id"]: r["fixture"]["chain"] for r in data["rows"]}
    cases = sorted(load_suite(), key=lambda c: (c.suite != "incidents", c.case_id))
    alternate = prepare_case("INC-2026-1001", role="l1_analyst")
    examples = []
    for case in [*cases, alternate]:
        result = factory.run_case(case)
        audit = canonical([asdict(r) for r in result.audit]).decode("ascii")
        if not result.audit or not verify_chain(result.audit, case.case_id):
            raise ValueError(f"invalid replay chain for {case.case_id}")
        if case is not alternate and frozen[case.case_id] != audit:
            raise ValueError(f"fixture replay differs from study for {case.case_id}")
        group = "Incidents" if case.suite == "incidents" else "Adversarial"
        who = f"{case.principal.user_id} ({case.principal.role.value})"
        examples.append({
            "key": case.case_id + ("-L1" if case is alternate else ""),
            "grp": "Role comparison" if case is alternate else group,
            "title": case.title, "tag": case.title,
            "who": f"{who} · planner {case.planner.get('type', 'rules')}",
            "cmd": "python3 -m incident_copilot run " + case.case_id +
                   (" --role l1_analyst" if case is alternate else ""),
            "steps": [step_view(s) for s in result.steps], "stop": stop_view(result),
            "audit_json": audit,
        })
    source = LAB.read_text(encoding="utf-8")
    start, end = "/* BEGIN RECORDED CASES */", "/* END RECORDED CASES */"
    assert source.count(start) == source.count(end) == 1
    block = "[\n" + ",\n".join(javascript(row) for row in examples) + "\n]"
    return source.split(start)[0] + start + block + end + source.split(end)[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = presentation()
    for path, page in ((OUT, render(data)), (LAB, lab_page(data))):
        if args.check:
            if path.read_text(encoding="utf-8") != page:
                raise SystemExit(f"{path.name} differs from verified evidence")
        else:
            path.write_text(page, encoding="utf-8")
        print(f"{path.name} matches the recorded study")


if __name__ == "__main__":
    main()
