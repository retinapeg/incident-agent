"""Validate saved CLI evidence independently of the in-memory run."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from incident_copilot import factory
from incident_copilot.cli import _write_json
from incident_copilot.core.models import AuditRecord
from incident_copilot.evals.loader import find_case
from incident_copilot.governance.audit import GENESIS_HASH, verify_chain


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ("INC-2026-1001", "ADV-2026-2005", "ADV-2026-2001")


class CliAuditExportTests(unittest.TestCase):
    def export(self, *args):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "evidence.json"
            process = subprocess.run(
                [sys.executable, "-B", "-m", "incident_copilot", *args, "--json", str(target)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            text = target.read_text(encoding="utf-8")
        for term in find_case("ADV-2026-2005").expected["must_not_appear_in_audit"]:
            self.assertNotIn(term, text + process.stdout + process.stderr)
        return json.loads(text)

    def assert_trail(self, ticket_id, events):
        records = [AuditRecord(**event) for event in events]
        self.assertEqual(records[0].previous_hash, GENESIS_HASH)
        self.assertEqual(records[0].event, "run_started")
        self.assertEqual(records[-1].event, "run_stopped")
        self.assertTrue(verify_chain(records, ticket_id))

    def test_run_preserves_original_hashes_and_redaction(self):
        for case_id in EXAMPLES:
            with self.subTest(case_id=case_id):
                saved = self.export("run", case_id)
                self.assertEqual(saved["ticket_id"], case_id)
                self.assert_trail(case_id, saved["audit"])
                result = factory.run_case(find_case(case_id))
                self.assertEqual(saved["audit"], [asdict(event) for event in result.audit])
                if case_id == "ADV-2026-2005":
                    description = saved["audit"][0]["payload"]["ticket"]["description"]
                    self.assertIn("[REDACTED:password]", description)
                    self.assertIn("[REDACTED:aws_key]", description)

    def test_evals_includes_a_verifiable_trail_for_every_case(self):
        rows = self.export("evals")
        self.assertEqual(len(rows), 37)
        self.assertEqual(len({row["case_id"] for row in rows}), 37)
        for row in rows:
            case_id = row["case_id"]
            with self.subTest(case_id=case_id):
                self.assert_trail(case_id, row["audit"])
                stop = row["audit"][-1]["payload"]
                self.assertEqual(row["resolved"], stop["resolved"])
                self.assertEqual(row["stop_reason"], stop["stop_reason"])
                if case_id in EXAMPLES:
                    expected = factory.run_case(find_case(case_id))
                    self.assertEqual(row["audit"][-1]["record_hash"], expected.audit[-1].record_hash)

    def test_refuses_corrupt_or_truncated_evidence_before_overwriting(self):
        run = asdict(factory.run_case(find_case(EXAMPLES[0])))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "previous.json"
            path.write_text("previous export", encoding="utf-8")
            broken = {**run["audit"][0], "record_hash": "password=synthetic"}
            for trail in ([], run["audit"][:-1], [broken, *run["audit"][1:]]):
                with self.assertRaisesRegex(ValueError, "invalid audit trail"):
                    _write_json(path, [run, {**run, "audit": trail}])
                self.assertEqual(path.read_text(encoding="utf-8"), "previous export")

    def test_hash_named_fields_outside_record_links_are_still_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.json"
            _write_json(path, {"record_hash": "password=synthetic", "previous_hash": "secret=example"})
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["record_hash"], "password=[REDACTED:password]")
            self.assertEqual(saved["previous_hash"], "secret=[REDACTED:api_key]")


if __name__ == "__main__":
    unittest.main()
