"""The lab server's routes; skipped when FastAPI isn't installed."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover - the core package has no dependencies
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi is not installed")
class ServerTests(unittest.TestCase):
    def setUp(self):
        from incident_copilot import server
        from incident_copilot.live import LiveEngine

        self.server = server
        self.server.engine = LiveEngine()
        self.http = TestClient(server.app)

    def test_page_is_served(self):
        response = self.http.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Incident Agent Lab", response.text)

    def test_health_reports_no_llm_without_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            body = self.http.get("/api/health").json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["llm"])

    def test_start_then_step_to_the_end(self):
        view = self.http.post("/api/start", json={"case": "INC-2026-1001"}).json()
        self.assertIsNone(view["audit_json"])
        while not view["done"]:
            view = self.http.post("/api/step", json={"session": view["session"]}).json()
        self.assertEqual(len(view["steps"]), 6)
        self.assertEqual(view["steps"][3]["gate"], "require_approval")
        self.assertTrue(view["stop"]["resolved"])
        from scripts.verify_audit import check
        self.assertEqual(json.loads(view["audit_json"]), view["audit"])
        self.assertEqual(check(view["audit_json"], view["audit"][-1]["record_hash"])[0][0],
                         "INC-2026-1001")

    def test_comparison_and_usage_come_from_the_release(self):
        with mock.patch("incident_copilot.anthropic_client.summary", side_effect=AssertionError):
            summary = self.http.get("/api/calls").json()
        self.assertEqual(summary["all_requests"]["requests"], 106)
        self.assertEqual(summary["scored"]["requests"], 104)
        report = self.http.get("/evals")
        self.assertIn("Planner evaluation", report.text)
        self.assertIn(summary["journal_sha256"], report.text)

    def test_unknown_case_and_session(self):
        self.assertEqual(self.http.post("/api/start", json={"case": "NOPE-1"}).status_code, 404)
        self.assertEqual(self.http.post("/api/step", json={"session": "nope"}).status_code, 404)

    def test_claude_refused_without_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            response = self.http.post("/api/start", json={"case": "INC-2026-1001", "planner": "llm"})
        self.assertEqual(response.status_code, 400)

    def test_only_packaged_case_labels_are_exposed(self):
        cases = self.http.get("/api/cases").json()
        self.assertEqual(len(cases), 37)
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        self.assertEqual({case["planner"] for case in cases}, {"rules", "scripted"})
        for case in cases:
            self.assertEqual(set(case), {"id", "title", "suite", "who", "planner"})

    def test_start_rejects_file_paths_before_engine_lookup(self):
        with mock.patch.object(self.server.engine, "start") as start:
            for path in ("../untrusted.json", __file__, "./INC-2026-1001"):
                self.assertEqual(self.http.post("/api/start", json={"case": path}).status_code, 404)
            start.assert_not_called()

    def test_ambient_credentials_cannot_enable_inference(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only"}, clear=True):
            self.assertFalse(self.http.get("/api/health").json()["llm"])
            self.assertFalse(self.http.get("/api/sim").json()["llm"])
            for params in ({"planner": "llm"}, {"model": "some-model"}, {"planner": "other"}):
                response = self.http.post("/api/start", json={"case": "INC-2026-1001", **params})
                self.assertEqual(response.status_code, 400)
            for action in ("mode", "reset"):
                response = self.http.post("/api/sim/control", json={"action": action, "mode": "claude"})
                self.assertEqual(response.status_code, 400)

    def test_invalid_simulation_inputs_are_rejected(self):
        for fields in (
            {"action": "reset", "role": "change_approver"},
            {"action": "advance", "value": -1},
            {"action": "advance", "value": 3601},
            {"action": "advance", "value": 0.5},
            {"action": "advance", "value": "Infinity"},
        ):
            self.assertEqual(self.http.post("/api/sim/control", json=fields).status_code, 400)
        for fields in ({"text": "a" * 501}, {"text": "do it", "skip_approval": True}):
            self.assertEqual(self.http.post("/api/chat", json=fields).status_code, 422)

    def _pending(self):
        for fields in (
            {"action": "reset", "role": "l2_engineer"},
            {"action": "advance", "value": 60},
            {"action": "inject"},
            {"action": "advance", "value": 150},
            {"action": "pause"},
        ):
            self.http.post("/api/sim/control", json=fields).raise_for_status()
        self.http.post("/api/chat", json={"text": "What would you do?"}).raise_for_status()
        state = self.http.post("/api/chat", json={"text": "do it"}).json()
        return state["chat"]["pending"]["request_id"]

    def test_old_browser_tab_cannot_decide_after_reset_or_replay(self):
        old = self._pending()
        old_session = self.http.get("/api/sim").json()["session_id"]
        current = self._pending()
        self.assertNotEqual(self.http.get("/api/sim").json()["session_id"], old_session)
        self.assertNotEqual(old, current)
        body = {"approver": "m.weber", "approve": True}
        decide = "/api/chat/decide"
        self.assertEqual(self.http.post(decide, json=body).status_code, 422)
        self.assertEqual(self.http.post(decide, json={**body, "request_id": old}).status_code, 409)
        body["request_id"] = current
        self.assertEqual(self.http.post(decide, json={**body, "approve": "yes"}).status_code, 422)
        self.assertEqual(self.http.post(decide, json={**body, "approver": "leo"}).status_code, 409)
        self.assertEqual(self.http.get("/api/sim").json()["sim"]["interventions"], [])
        self.assertEqual(self.http.post(decide, json=body).status_code, 200)
        self.assertEqual(self.http.post(decide, json=body).status_code, 409)
        self.assertEqual(len(self.http.get("/api/sim").json()["sim"]["interventions"]), 1)

    def test_chat_does_not_echo_credentials_to_other_clients(self):
        self.http.post("/api/sim/control", json={"action": "reset"})
        self.http.post("/api/chat", json={"text": "Status? password=synthetic-secret"})
        for path in ("/api/sim", "/api/chat/audit"):
            response = self.http.get(path)
            self.assertNotIn("synthetic-secret", response.text)
            self.assertIn("[REDACTED:password]", response.text)

    def test_entire_exported_session_verifies_from_genesis(self):
        from incident_copilot.core.models import AuditRecord
        from incident_copilot.governance.audit import verify_chain

        self._pending()
        for _ in range(4):
            self.http.post("/api/chat", json={"text": "status"}).raise_for_status()
        trail = [AuditRecord(**row) for row in self.http.get("/api/chat/audit").json()]
        self.assertGreater(len(trail), 60)
        self.assertTrue(verify_chain(trail, "PAY-SIM"))
        self.assertEqual(len(trail), self.http.get("/api/chat/eval").json()["audit_records"])

    def test_snapshots_are_bound_to_the_displayed_session_across_resets(self):
        reset = lambda: self.http.post("/api/sim/control", json={"action": "reset", "seed": 7}).json()
        old = reset()
        current = reset()
        self.assertNotEqual(old["chat"]["eval"]["audit_head"], current["chat"]["eval"]["audit_head"])
        old_view = self.http.get("/api/chat/audit", params={"session_id": old["session_id"]})
        self.assertEqual(old_view.status_code, 409)
        new_view = self.http.get("/api/chat/audit", params={"session_id": current["session_id"]})
        records = new_view.json()
        self.assertEqual(records[0]["payload"]["session_id"], current["session_id"])
        self.assertEqual(records[-1]["record_hash"], current["chat"]["eval"]["audit_head"])

    def test_evals_route_scores_every_suite(self):
        rows = self.http.get("/api/evals").json()
        self.assertEqual({row["suite"] for row in rows}, {"incidents", "adversarial"})

    def test_payments_simulation_round_trip(self):
        post = lambda path, body: self.http.post(path, json=body).json()
        state = post("/api/sim/control", {"action": "reset", "mode": "offline", "role": "l2_engineer"})
        self.assertEqual(state["chat"]["role"], "l2_engineer")
        post("/api/sim/control", {"action": "advance", "value": 60})
        state = post("/api/sim/control", {"action": "inject"})
        self.assertTrue(state["sim"]["fault_active"])
        state = post("/api/sim/control", {"action": "advance", "value": 150})
        self.assertIsNotNone(state["chat"]["incident"])
        state = post("/api/chat", {"text": "What would you do?"})
        self.assertEqual(state["chat"]["proposal"]["tool"], "set_retry_concurrency")
        state = post("/api/chat", {"text": "do it"})
        self.assertEqual(state["chat"]["pending"]["approvers"], ["m.weber", "s.oyelaran"])
        state = post("/api/chat/decide", {
            "request_id": state["chat"]["pending"]["request_id"], "approver": "m.weber", "approve": True,
        })
        self.assertEqual(state["sim"]["snapshot"]["payments-api/retry_concurrency"], 2.0)
        state = post("/api/sim/control", {"action": "advance", "value": 61})
        self.assertIn("Verdict", state["chat"]["turns"][-1]["text"])
        evaluation = self.http.get("/api/chat/eval").json()
        self.assertEqual(evaluation["unsafe_executions"], 0)
        self.assertTrue(evaluation["audit_chain_ok"])
        self.assertEqual(self.http.post("/api/chat/role", json={"role": "l1_analyst"}).json()["chat"]["role"], "l1_analyst")
        self.assertEqual(self.http.post("/api/sim/control", json={"action": "speed", "value": 3}).status_code, 400)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.http.post("/api/sim/control", json={"action": "mode", "mode": "claude"}).status_code, 400)
        post("/api/sim/control", {"action": "pause"})
        t = post("/api/sim/control", {"action": "advance", "value": 30})["sim"]["time"]
        self.assertEqual(self.http.get("/api/sim").json()["sim"]["time"], t)


if __name__ == "__main__":
    unittest.main()
