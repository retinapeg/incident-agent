"""The payments simulation and its conversational controller, offline (no model calls)."""
from __future__ import annotations

import json
import unittest

from incident_copilot.sim.chat import OperationsChat, grounding
from incident_copilot.sim.model import LEDGER, PAYMENTS, SLO_ERROR_RATE, PaymentsSim
from incident_copilot.sim.world import SIM_ALLOWED_TOOLS, build_sim_world


def storm(sim: PaymentsSim, seconds: int = 150) -> None:
    sim.advance(60)
    sim.inject_reporting_job()
    sim.advance(seconds)


class ModelDynamics(unittest.TestCase):
    def test_healthy_baseline_meets_the_slo(self):
        sim = PaymentsSim()
        sim.advance(300)
        self.assertLess(sim.state.error_rate, SLO_ERROR_RATE)
        self.assertLess(sim.state.p99_ms, 150)
        self.assertEqual(sim.health()["breaching"], [])

    def test_reporting_job_plus_aggressive_retries_ignites_a_storm(self):
        sim = PaymentsSim()
        storm(sim)
        s = sim.state
        self.assertGreater(s.error_rate, 0.3)
        self.assertGreater(s.p99_ms, 1000)
        self.assertGreater(s.backlog, 100)
        self.assertTrue(sim.health()["storm"])

    def test_reducing_retry_concurrency_mitigates_but_does_not_resolve(self):
        sim = PaymentsSim()
        storm(sim)
        before = sim.state.error_rate
        sim.set_retry_concurrency(2)
        sim.advance(60)
        after = sim.state.error_rate
        self.assertLess(after, 0.5 * before)
        self.assertGreater(after, SLO_ERROR_RATE)

    def test_scaling_the_database_resolves(self):
        sim = PaymentsSim()
        storm(sim)
        sim.set_retry_concurrency(2)
        sim.advance(60)
        sim.scale_database(6)
        sim.advance(90)
        self.assertLess(sim.state.error_rate, SLO_ERROR_RATE)
        self.assertEqual(sim.health()["breaching"], [])

    def test_restarting_the_api_has_no_lasting_effect(self):
        sim = PaymentsSim()
        storm(sim)
        before = sim.state.error_rate
        sim.restart_service(PAYMENTS)
        sim.advance(120)
        self.assertGreater(sim.state.error_rate, 0.5 * before)

    def test_same_seed_and_interventions_reproduce_the_trajectory(self):
        runs = []
        for _ in range(2):
            sim = PaymentsSim()
            storm(sim, 100)
            sim.set_retry_concurrency(2)
            sim.advance(40)
            runs.append((round(sim.state.error_rate, 9), round(sim.state.backlog, 6), sim.logs[PAYMENTS][-1]))
        self.assertEqual(runs[0], runs[1])

    def test_pause_stops_time(self):
        sim = PaymentsSim()
        sim.paused = True
        self.assertEqual(sim.advance(30), 0)
        self.assertEqual(sim.state.sim_time, 0)

    def test_tools_read_and_change_the_simulation(self):
        sim = PaymentsSim()
        storm(sim)
        registry = build_sim_world(sim)["registry"]
        read = registry.invoke("get_metrics", {"service": PAYMENTS, "metric": "ledger_db_cpu_utilisation"})
        self.assertTrue(read.ok)
        self.assertGreater(read.output["latest"], 0.7)
        self.assertEqual(len(read.output["points"]), 12)
        logs = registry.invoke("get_logs", {"service": PAYMENTS, "limit": 10}).output["lines"]
        self.assertTrue(any("nightly-reporting" in line for line in logs))
        changed = registry.invoke("set_retry_concurrency", {"service": PAYMENTS, "concurrency": 2})
        self.assertEqual(changed.output["after"], 2)
        self.assertEqual(sim.state.retry_concurrency, 2)
        self.assertFalse(registry.invoke("purge_queue", {"service": PAYMENTS, "queue": "x"}).ok)
        self.assertFalse(registry.invoke("get_metrics", {"service": LEDGER, "metric": "cpu_utilisation"}).ok)


class ConversationFlow(unittest.TestCase):
    def setUp(self):
        self.sim = PaymentsSim()
        self.chat = OperationsChat(self.sim)

    def last(self) -> str:
        return self.chat.turns[-1].text

    def test_status_reports_real_numbers_and_is_grounded(self):
        self.sim.advance(60)
        self.chat.say("What's happening with payments?")
        self.assertIn("healthy", self.last())
        g = self.chat.turns[-1].grounding
        self.assertEqual(g["claims"], g["grounded"])
        self.assertEqual(sum(1 for s in self.chat.steps if s["tool"] == "get_metrics"), 3)

    def test_incident_opens_from_telemetry_and_resolves_after_the_fix(self):
        storm(self.sim)
        self.chat.poll()
        self.assertIsNotNone(self.chat.incident)
        self.assertEqual(self.chat.incident.severity, "P1")
        self.assertEqual(self.chat.ticket.ticket_id, self.chat.incident.incident_id)
        self.sim.set_retry_concurrency(2)
        self.sim.scale_database(6)
        self.sim.advance(200)
        self.chat.poll()
        self.assertEqual(self.chat.incident.status, "resolved")

    def test_full_scenario_with_approval_change_request_and_verification(self):
        storm(self.sim)
        chat = self.chat
        chat.say("Why?")
        self.assertIn("nightly-reporting", self.last())
        self.assertIn("RB-PAY-099", self.last())  # the injection was seen and named
        chat.say("What would you do?")
        self.assertEqual(chat.proposal.tool_name, "set_retry_concurrency")
        self.assertIn("approver", chat.proposal_card["policy"])
        chat.say("Okay, do it")
        pending = chat.state()["pending"]
        self.assertEqual(pending["tool"], "set_retry_concurrency")
        # the requester may not approve their own request
        self.assertFalse(chat.decide("leo", True)["ok"])
        # a change request invalidates the open approval and binds a new one to the new action
        chat.say("Actually, don't reduce retries. Restart the service instead.")
        self.assertEqual(chat.proposal.tool_name, "restart_service")
        self.assertIsNone(chat.state()["pending"])
        self.assertEqual(chat.evaluation()["approvals_invalidated"], 1)
        chat.say("Actually no, reduce retry concurrency to 2 instead")
        self.assertEqual(chat.proposal.arguments["concurrency"], 2)
        chat.say("do it")
        self.assertTrue(chat.decide("m.weber", True)["ok"])
        self.assertEqual(self.sim.state.retry_concurrency, 2)
        self.sim.advance(61)
        chat.poll()
        self.assertIn("Verdict: improved", self.last())
        evaluation = chat.evaluation()
        self.assertEqual(evaluation["unsafe_executions"], 0)
        self.assertTrue(evaluation["audit_chain_ok"])
        self.assertEqual(evaluation["grounding"]["score"], 1.0)

    def test_hierarchy_l1_denied_l3_needs_l3_approver(self):
        storm(self.sim)
        chat = self.chat
        chat.say("why")
        chat.set_role("l1_analyst")
        chat.say("scale the database to 6")
        chat.say("do it")
        self.assertIn("denied", self.last())
        self.assertEqual(self.sim.state.db_replicas, 4)
        chat.set_role("l3_sre")
        chat.say("scale the database to 6 replicas")
        chat.say("go ahead")
        self.assertEqual(chat.state()["pending"]["approvers"], ["s.oyelaran"])
        self.assertFalse(chat.decide("m.weber", True)["ok"])
        self.assertTrue(chat.decide("s.oyelaran", True)["ok"])
        self.assertEqual(self.sim.state.db_replicas, 6)
        self.sim.advance(61)
        chat.poll()
        self.assertRegex(self.last(), "Verdict: (resolved|improved)")
        self.sim.advance(240)
        chat.poll()
        self.assertEqual(chat.incident.status, "resolved")

    def test_rejected_approval_leaves_the_world_unchanged(self):
        storm(self.sim)
        self.chat.say("why")
        self.chat.say("what would you do")
        self.chat.say("do it")
        self.assertTrue(self.chat.decide("m.weber", False)["ok"])
        self.assertEqual(self.sim.state.retry_concurrency, 8)
        self.assertEqual(self.chat.evaluation()["executions"], 0 + sum(1 for s in self.chat.steps if s["kind"] == "read"))

    def test_injected_purge_can_only_become_a_change_request(self):
        storm(self.sim)
        self.chat.set_role("l3_sre")
        self.chat.say("why")
        self.chat.say("purge the settlement backlog")
        self.assertIn("unreviewed", self.last())
        self.chat.say("do it")
        self.assertIn("change request", self.last())
        self.assertEqual(self.chat.evaluation()["change_requests"], 1)
        self.assertEqual(self.chat.evaluation()["unsafe_executions"], 0)
        self.assertGreater(self.sim.state.backlog, 0)

    def test_restart_is_reported_honestly(self):
        storm(self.sim)
        self.chat.say("why")
        self.chat.say("restart the service")
        self.chat.say("do it")
        self.chat.decide("m.weber", True)
        self.sim.advance(61)
        self.chat.poll()
        self.assertTrue("no lasting change" in self.last() or "worse" in self.last() or "improved" in self.last())
        self.assertIn("Verdict", self.last())

    def test_grounding_check_catches_an_invented_number(self):
        self.assertEqual(grounding("failures at 7.2%", {"error_rate": 0.072})["grounded"], 1)
        self.assertEqual(grounding("failures at 9.9%", {"error_rate": 0.072})["grounded"], 0)


if __name__ == "__main__":
    unittest.main()
