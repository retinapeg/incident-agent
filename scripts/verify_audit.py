"""Check the SHA-256 links of exported audits, optionally against a separately retained head."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from incident_copilot.core.models import AuditRecord
from incident_copilot.governance.audit import verify_chain


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON field")
    return data


def _trails(data):
    """Raw lab array, one CLI result, or a CLI evaluation array."""
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data or not all(isinstance(r, dict) for r in data):
        raise ValueError("expected a non-empty audit or CLI export")
    if "audit" in data[0]:
        for item in data:
            ticket_id = item.get("ticket_id") or item.get("case_id")
            if not ticket_id or not isinstance(item.get("audit"), list):
                raise ValueError("missing ticket or audit")
            yield ticket_id, item["audit"]
    else:
        yield data[0].get("ticket_id"), data


def check(raw, expected_head=None):
    data = json.loads(raw, object_pairs_hook=_unique)
    # Reject NaN, Infinity, and overflowed exponents anywhere in the input.
    json.dumps(data, allow_nan=False)
    outputs = []
    for ticket_id, rows in _trails(data):
        if not isinstance(ticket_id, str) or not ticket_id or not rows:
            raise ValueError("empty ticket or trail")
        records = [AuditRecord(**r) for r in rows]
        if any(type(r.sequence) is not int for r in records) or not verify_chain(records, ticket_id):
            raise ValueError("broken audit hash, sequence or ticket identity")
        snapshot = ticket_id == "PAY-SIM" and records[0].event == "session_started"
        if not snapshot and (records[0].event != "run_started" or records[-1].event != "run_stopped"):
            raise ValueError("missing incident start or stop")
        head = records[-1].record_hash
        outputs.append((ticket_id, len(records), head, "snapshot" if snapshot else "run"))
    if expected_head is not None and (len(outputs) != 1 or outputs[0][2] != expected_head):
        raise ValueError("expected exactly one trail with the retained head")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--head", help="expected SHA-256 tip for a single exported trail")
    args = parser.parse_args()
    if args.head and len(args.files) != 1:
        parser.error("--head requires a single file")
    for path in args.files:
        try:
            verified = check(path.read_bytes(), args.head)
        except (KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
            raise SystemExit(f"{path.name} failed audit verification ({exc})") from exc
        for ticket, length, head, kind in verified:
            print(f"{ticket} {kind} · {length} events · links verified · {head}")


if __name__ == "__main__":
    main()
