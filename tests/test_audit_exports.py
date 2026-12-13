"""The audit verifier accepts original server/CLI material and rejects edited exports."""
import json
import unittest

from incident_copilot.live import LiveEngine
from incident_copilot.sim.chat import OperationsChat
from incident_copilot.sim.model import PaymentsSim
from scripts.verify_audit import check


class ExportChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = LiveEngine()
        v = engine.start("INC-2026-1001")
        while not v["done"]:
            v = engine.step(v["session"])
        cls.data, cls.raw = v["audit"], v["audit_json"]

    def test_command_line_and_browser_formats(self):
        key = self.data[0]["ticket_id"]
        head = self.data[-1]["record_hash"]
        expected = [(key, len(self.data), head, "run")]
        self.assertEqual(check(self.raw, head), expected)
        self.assertEqual(check(json.dumps({"ticket_id": key, "audit": self.data})), expected)
        self.assertEqual(check(json.dumps([{"case_id": key, "audit": self.data}])), expected)
        with self.assertRaises(ValueError):
            check(self.raw, "0" * 64)

    def test_refuses_missing_or_corrupted_material(self):
        trail = self.data
        broken = [{**trail[0], "timestamp": int(trail[0]["timestamp"])}, *trail[1:]]
        for obj in ([], {}, trail[1:], trail[:-1], broken, {"ticket_id": "other", "audit": trail}):
            with self.subTest(shape=type(obj).__name__), self.assertRaises(ValueError):
                check(json.dumps(obj))
        for raw in ('[{"k":0,"k":1}]', '[{"k":NaN}]', '[{"k":1e999}]'):
            with self.assertRaises(ValueError):
                check(raw)

    def test_snapshot_truncation_requires_an_independent_head(self):
        chat = OperationsChat(PaymentsSim())
        chat.say("Status")
        rows = chat.audit.to_dicts()
        tip = rows[-1]["record_hash"]
        self.assertEqual(check(json.dumps(rows), tip), [("PAY-SIM", len(rows), tip, "snapshot")])
        with self.assertRaises(ValueError):
            check(json.dumps(rows[:-1]), tip)
