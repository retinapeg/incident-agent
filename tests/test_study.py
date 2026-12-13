"""Exercise freeze, live boundaries, checkpointing and replay on an unrelated synthetic control."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from incident_copilot.evals import study
from incident_copilot.evals.journal import PROBE_ANSWER, PROBE_SYSTEM, load
from incident_copilot.subscription import MODEL, USAGE, digest
from tests.test_advisory import DONE, READ, REST, synthetic


class Offline:
    version = "0.0.0"
    def complete(self, system, user):
        self.last = {"model_requested": MODEL, "model_used": MODEL, "cli_version": self.version,
                     "api_key_source": "none", "overage": False, "limit_status": "allowed",
                     "api_ms": 0, "wall_ms": 0, "turns": 1, "tools": 0, "mcp": 0,
                     "usage": {k: 1 for k in USAGE}, "response_id_hash": digest(user.encode())}
        if system == PROBE_SYSTEM:
            return json.dumps(PROBE_ANSWER)
        state = json.loads(user)
        if not state["logs"]:
            return json.dumps(READ)
        if state["applied"]:
            return json.dumps(DONE)
        cite = next(c["id"] for c in state["retrieved"] if "Action: restart_service" in c["text"])
        return json.dumps(dict(REST, cite=cite))


class StudyTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.object(study, "_cases", return_value=[synthetic()]))
        self.enterContext(patch("incident_copilot.evals.journal.ClaudeCode", Offline))
        self.enterContext(patch.object(study, "ClaudeCode", Offline))
        self.enterContext(patch("builtins.print"))
        study.preflight(self.root)
        study.preflight(self.root)
        self.assertEqual(len(load(self.root / study.JOURNAL)), 2)
        self.hash = study.freeze(self.root)

    def test_rebuild_from_evidence_without_inference(self):
        summary = study.run(self.root)
        with patch.object(Offline, "complete", side_effect=AssertionError("unexpected model request")):
            audits = {}
            verified, rows = study.replay(self.root, audits=audits)
            self.assertEqual(verified, summary)
            self.assertEqual(summary["protocol_sha256"], self.hash)
            self.assertEqual(summary["all_requests"]["requests"], 4)
            self.assertEqual(summary["scored"]["requests"], 3)
            self.assertEqual(summary["arms"]["advisory"]["verified"], 1)
            self.assertEqual(rows[0]["advisory"]["audit_head"], audits[("CONTROL-X", "advisory")][-1]["record_hash"])
            for path in self.root.iterdir():
                self.assertNotIn("sentinel", path.read_text())
            with self.assertRaises(ValueError):
                study.run(self.root)

    def test_manifest_drift_does_not_charge_attempts(self):
        with patch.object(study, "_inputs", return_value={}):
            with self.assertRaisesRegex(ValueError, "frozen"):
                study.run(self.root)
        self.assertEqual(len(load(self.root / study.JOURNAL)), 2)

    def test_no_scoring_with_missing_evidence_or_revised_results(self):
        study.run(self.root)
        path = self.root / study.RESULTS
        row = json.loads(path.read_bytes())
        row["advisory"]["audit_length"] -= 1
        path.write_bytes(study.canonical(row) + b"\n")
        with self.assertRaisesRegex(ValueError, "replay diverged"):
            study.replay(self.root)
        path.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "incomplete case coverage"):
            study.replay(self.root)

    def test_halt_on_provider_failure_is_durable(self):
        with patch.object(Offline, "complete", side_effect=OSError("no inference")):
            with self.assertRaises(ValueError):
                study.run(self.root)
        self.assertTrue((self.root / "halted.json").is_file())
        with self.assertRaises(ValueError):
            study.run(self.root)
