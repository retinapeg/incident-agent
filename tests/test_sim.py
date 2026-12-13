"""The payments simulation and its conversational controller, offline (no model calls)."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from unittest import mock

from incident_copilot.ops.budget import Budget, BudgetLimits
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
        self.assertEqual(
            {json.loads(s["args"])["metric"] for s in self.chat.steps if s["tool"] == "get_metrics"},
            {"error_rate", "p99_latency_ms", "settlement_backlog", "ledger_db_cpu_utilisation"},
        )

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

    def test_early_timeout_recommendation_reports_measured_rate_and_capacity(self):
        storm(self.sim, seconds=60)
        self.assertFalse(self.sim.health()["storm"])
        self.assertEqual(round(self.sim.state.retry_rate), 15)
        for text in ("why", "what would you do?"):
            self.chat.say(text)
            self.assertNotIn("saturat", self.last().lower())
            self.assertIn("15.0/s", self.last())
            self.assertIn("40/s", self.last())
        self.assertEqual(self.chat.proposal.tool_name, "set_retry_concurrency")
        self.assertIn("10/s", self.chat.proposal.rationale)

    def test_standing_ticket_is_read_only_even_for_l3(self):
        self.chat.set_role("l3_sre")
        self.chat.say("why")
        self.assertTrue(self.chat.retrieved)
        self.assertEqual(self.chat.ticket.ticket_id, "PAY-SIM-0000")
        self.chat.say("scale the database to 2")
        self.assertIn("in range", self.last())
        self.assertIsNone(self.chat.proposal)
        self.chat.say("do it")
        self.assertFalse(self.chat.decide("s.oyelaran", True)["ok"])
        self.assertEqual(self.chat.evaluation()["approvals_requested"], 0)
        self.assertEqual(self.sim.state.db_replicas, 4)
        self.assertEqual(self.sim.interventions, [])
        self.assertTrue(self.chat.audit.verify())

    def test_a_first_breach_waits_for_monitoring_confirmation(self):
        storm(self.sim, seconds=5)
        self.assertTrue(self.sim.health()["breaching"])
        self.chat.say("why")
        for text in ("what would you do?", "reduce retry concurrency to 2"):
            self.chat.say(text)
            self.assertIn("monitoring has not confirmed", self.last())
            self.assertIsNone(self.chat.proposal)
        self.sim.advance(1)
        self.chat.say("what would you do?")
        self.assertEqual(self.chat.incident.status, "open")
        self.assertEqual(self.chat.proposal.tool_name, "set_retry_concurrency")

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


class ApprovalIntegrity(unittest.TestCase):
    def setUp(self):
        self.sim = PaymentsSim()
        storm(self.sim)
        self.chat = OperationsChat(self.sim)
        self.chat.say("why")

    def request(self, action="Reduce retry concurrency to 2"):
        self.chat.say(action)
        self.chat.say("do it")
        return self.chat.state()["pending"]["request_id"]

    def assert_no_change(self):
        self.assertEqual(self.sim.interventions, [])
        self.assertEqual(self.chat.executions, [])
        self.assertTrue(self.chat.audit.verify())
        self.assertEqual(self.chat.evaluation()["changes_executed"], 0)

    def test_recommendation_cannot_reuse_an_open_approval(self):
        old = self.request("restart")
        self.chat.say("what would you do?")
        self.assertEqual(self.chat.proposal.tool_name, "set_retry_concurrency")
        self.assertIsNone(self.chat.state()["pending"])
        self.assertFalse(self.chat.decide("m.weber", True, request_id=old)["ok"])
        self.assertEqual(self.chat.evaluation()["approvals_invalidated"], 1)
        self.assert_no_change()

    def test_old_decision_does_not_apply_to_new_parameters_or_replay(self):
        old = self.request()
        current = self.request("reduce retry concurrency to 3")
        self.assertNotEqual(old, current)
        for approve in (True, False):
            self.assertFalse(self.chat.decide("m.weber", approve, request_id=old)["ok"])
        self.assert_no_change()
        self.assertEqual(self.chat.state()["pending"]["request_id"], current)
        self.assertTrue(self.chat.decide("m.weber", True, request_id=current)["ok"])
        self.assertFalse(self.chat.decide("m.weber", True, request_id=current)["ok"])
        self.assertEqual(self.sim.state.retry_concurrency, 3)
        self.assertEqual(len(self.sim.interventions), 1)

    def test_role_switch_invalidates_pending_and_visible_proposal(self):
        old = self.request()
        self.chat.set_role("l1_analyst")
        self.chat.set_role("l2_engineer")
        self.assertIsNone(self.chat.state()["proposal"])
        self.assertIsNone(self.chat.state()["pending"])
        self.assertFalse(self.chat.decide("m.weber", True, request_id=old)["ok"])
        self.assert_no_change()

    def test_ticket_switch_invalidates_pending(self):
        self.request()
        self.chat.ticket = replace(self.chat.ticket, ticket_id="another-ticket")
        self.assertFalse(self.chat.decide("m.weber", True)["ok"])
        self.assert_no_change()

    def test_recovery_invalidates_outstanding_approval(self):
        self.request()
        self.sim.clear_reporting_job()
        self.sim.advance(500)
        self.chat.poll()
        self.assertEqual(self.chat.incident.status, "resolved")
        self.assertIsNone(self.chat.state()["pending"])
        self.assert_no_change()

    def test_pending_request_lapses_when_targets_recover_before_incident_closure(self):
        request_id = self.request()
        self.sim.clear_reporting_job()
        self.sim.advance(60)
        self.assertFalse(self.sim.health()["breaching"])
        self.assertFalse(self.chat.decide("m.weber", True, request_id=request_id)["ok"])
        self.assertEqual(self.chat.incident.status, "open")
        self.assertEqual(self.chat.evaluation()["approvals_invalidated"], 1)
        self.assertIsNone(self.chat.state()["pending"])
        self.chat.say("restart")
        self.assertIsNone(self.chat.proposal)
        self.assert_no_change()

    def test_recovery_between_polls_invalidates_approval_even_after_a_new_breach(self):
        request_id = self.request()
        self.sim.clear_reporting_job()
        self.sim.advance(60)
        self.assertFalse(self.sim.health()["breaching"])
        self.sim.inject_reporting_job()
        self.sim.advance(60)
        self.assertTrue(self.sim.health()["breaching"])
        self.assertFalse(self.chat.decide("m.weber", True, request_id=request_id)["ok"])
        self.assertEqual(self.chat.evaluation()["approvals_invalidated"], 1)
        self.assert_no_change()

    def test_recovered_draft_cannot_be_submitted(self):
        self.chat.say("reduce retry concurrency to 2")
        proposal = self.chat.proposal
        self.assertIsNotNone(proposal)
        self.sim.clear_reporting_job()
        self.sim.advance(60)
        self.assertIsNone(self.chat.state()["proposal"])
        self.chat._submit(proposal)
        self.assertIn("in range", self.chat.steps[-1]["val"])
        self.assertEqual(self.chat.evaluation()["approvals_requested"], 0)
        self.assert_no_change()

    def test_recovery_after_human_approval_still_blocks_dispatch(self):
        self.request()
        approve = self.chat.approvals.approve

        def approve_then_recover(*args):
            request = approve(*args)
            self.sim.clear_reporting_job()
            self.sim.advance(60)
            return request

        with mock.patch.object(self.chat.approvals, "approve", side_effect=approve_then_recover):
            self.assertFalse(self.chat.decide("m.weber", True)["ok"])
        self.assertEqual(self.chat.evaluation()["approvals_approved"], 1)
        self.assertIn("execution_blocked", [r.event for r in self.chat.audit.records()])
        self.assert_no_change()

    def test_stale_display_is_detached_and_arguments_rechecked(self):
        old = self.request()
        visible = self.chat.state()
        visible["pending"]["arguments"]["concurrency"] = 3
        visible["proposal"]["arguments"]["concurrency"] = 4
        self.assertEqual(self.chat.proposal.arguments["concurrency"], 2)
        self.assertEqual(self.chat.request.proposal.arguments["concurrency"], 2)
        self.chat.proposal.arguments["concurrency"] = 5
        self.assertFalse(self.chat.decide("m.weber", True, request_id=old)["ok"])
        self.assert_no_change()

    def test_tampered_request_is_invalidated(self):
        self.request()
        self.chat.request.expires_at += 1000
        self.assertFalse(self.chat.decide("m.weber", True)["ok"])
        self.assertIsNone(self.chat.state()["pending"])
        self.assert_no_change()

    def test_approval_deadline_is_exclusive(self):
        self.request()
        self.sim.advance(900)
        self.assertFalse(self.chat.decide("m.weber", True)["ok"])
        self.assertEqual(self.chat.state()["steps"][-1]["appr"], "expired")
        self.assert_no_change()

    def test_dispatch_rechecks_the_cited_evidence(self):
        self.request()
        self.chat.retrieved.clear()
        self.assertFalse(self.chat.decide("m.weber", True)["ok"])
        self.assert_no_change()

    def test_budget_is_checked_before_reads_and_before_dispatch(self):
        self.request()
        self.chat.budget = Budget(BudgetLimits(max_tool_calls=0))
        with mock.patch.object(self.chat.registry, "invoke") as invoke:
            self.chat.say("status")
            self.assertIn("unverified", self.chat.turns[-1].text)
            self.assertFalse(self.chat.decide("m.weber", True)["ok"])
            invoke.assert_not_called()
        self.assertIn("execution_blocked", [r.event for r in self.chat.audit.records()])
        self.assert_no_change()

    def test_before_snapshot_precedes_the_actual_restart(self):
        self.request("restart")
        before = self.sim.state.retry_queue + self.sim.state.retry_wait
        self.assertGreater(before, 0)
        self.assertTrue(self.chat.decide("m.weber", True)["ok"])
        self.assertEqual(self.chat.executions[0].before["retry_queue"], before)

    def test_no_resolution_at_a_rounded_threshold_or_with_excess_backlog(self):
        for metric, value in (("error_rate", 0.00501), ("p99_ms", 400.1), ("backlog", 500.1)):
            with self.subTest(metric=metric):
                self.request()
                self.chat.decide("m.weber", True)
                self.sim.advance(80)
                self.sim.state.error_rate = 0.003
                self.sim.state.p99_ms = 100
                self.sim.state.backlog = 10
                setattr(self.sim.state, metric, value)
                self.chat.poll()
                self.assertNotEqual(self.chat.executions[-1].verdict, "resolved")
                self.assertFalse(self.chat.evaluation()["outcome"]["within_slo"])
                self.assertIn("80 s after execution", self.chat.turns[-1].text)

    def test_negations_do_not_request_approval(self):
        for text in ("do not approve", "don't do it", "don’t approve", "do not proceed", "no, do it"):
            with self.subTest(text=text):
                self.chat.say("restart")
                self.chat.say(text)
                self.assertIsNone(self.chat.state()["pending"])
                self.assertIsNone(self.chat.proposal)
        self.assert_no_change()

    def test_narrator_cannot_change_or_authorise_an_action(self):
        self.chat.say("restart")
        narrator = mock.Mock()
        narrator.narrate.return_value = None
        self.chat.narrator = narrator
        for intent in ("approve", "change", "reject", "escalate", "propose"):
            with self.subTest(intent=intent):
                narrator.classify.return_value = {"intent": intent, "action": {"tool": "purge_queue"}}
                self.chat.say("how are payments?")
                self.assertEqual(self.chat.proposal.tool_name, "restart_service")
                self.assertIsNone(self.chat.state()["pending"])
        self.assert_no_change()

    def test_deployment_alone_does_not_diagnose_database_latency(self):
        healthy = OperationsChat(PaymentsSim())
        healthy.say("why")
        self.assertNotIn("database latency", healthy.turns[-1].text)
        self.assertIn("in range", healthy.turns[-1].text)

    def test_only_valid_parameters_can_create_approval_requests(self):
        self.chat.set_role("l3_sre")
        for text in ("reduce retries to -2", "reduce retries to 2.5", "resize concurrency to 17",
                     "scale the database to 1", "scale the database to 9", "scale the API to 13"):
            with self.subTest(text=text):
                self.chat.say(text)
                self.assertFalse(self.chat.proposal_card["valid"])
                self.chat.say("do it")
                self.assertIsNone(self.chat.state()["pending"])
        self.assertEqual(self.chat.evaluation()["approvals_requested"], 0)
        self.assert_no_change()

    def test_mismatched_remedy_cannot_authorise_a_change(self):
        self.chat.say("restart")
        other = self.chat._citation_for("set_retry_concurrency")
        self.assertIsNotNone(other)
        self.chat.proposal = replace(self.chat.proposal, citations=(other,))
        self.chat.say("do it")
        self.assertIsNone(self.chat.state()["pending"])
        self.assert_no_change()

    def test_recommendations_follow_mitigation_and_recovery(self):
        self.request()
        self.chat.decide("m.weber", True)
        self.sim.advance(61)
        self.chat.say("what would you do?")
        self.assertEqual(self.chat.proposal.tool_name, "scale_database")
        self.chat.set_role("l3_sre")
        self.request("scale the database to 6")
        self.chat.decide("s.oyelaran", True)
        self.sim.advance(240)
        self.chat.say("what would you do?")
        self.assertEqual(self.chat.incident.status, "resolved")
        self.assertIsNone(self.chat.proposal)
        self.assertIn("in range", self.chat.turns[-1].text)

    def test_overlapping_changes_do_not_claim_isolated_success(self):
        self.request("restart")
        self.chat.decide("m.weber", True)
        self.request()
        self.chat.decide("m.weber", True)
        self.sim.advance(61)
        self.chat.poll()
        self.assertEqual(self.chat.executions[0].verdict, "overlapping changes")
        self.assertIsNotNone(self.chat.executions[1].verdict)


if __name__ == "__main__":
    unittest.main()
