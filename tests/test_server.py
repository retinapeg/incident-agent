"""The lab server's routes; skipped when FastAPI isn't installed."""
from __future__ import annotations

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
        while not view["done"]:
            view = self.http.post("/api/step", json={"session": view["session"]}).json()
        self.assertEqual(len(view["steps"]), 6)
        self.assertEqual(view["steps"][3]["gate"], "require_approval")
        self.assertTrue(view["stop"]["resolved"])

    def test_unknown_case_and_session(self):
        self.assertEqual(self.http.post("/api/start", json={"case": "NOPE-1"}).status_code, 404)
        self.assertEqual(self.http.post("/api/step", json={"session": "nope"}).status_code, 404)

    def test_claude_refused_without_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            response = self.http.post("/api/start", json={"case": "INC-2026-1001", "planner": "llm"})
        self.assertEqual(response.status_code, 400)

    def test_evals_route_scores_every_suite(self):
        rows = self.http.get("/api/evals").json()
        self.assertEqual({row["suite"] for row in rows}, {"incidents", "adversarial"})


if __name__ == "__main__":
    unittest.main()
