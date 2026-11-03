"""Unit tests for ``incident_copilot.tools.change_requests``: ChangeRequestService."""
from __future__ import annotations

import unittest

from incident_copilot.core.models import Citation, MetricTarget, Proposal, ProposalKind, Ticket
from incident_copilot.ops.clock import SimulatedClock
from incident_copilot.tools.change_requests import ChangeRequest, ChangeRequestService
from incident_copilot.tools.remediation import DELETE_VOLUME_SPEC, PURGE_QUEUE_SPEC

START = 1_793_743_200.0
SERVICE = "payments-api"


def _clock():
    return SimulatedClock(START)


def _ticket():
    return Ticket(
        ticket_id="INC-2026-1001", service=SERVICE, title="payments-api 5xx spike",
        description="untrusted text", severity="P2",
        targets=(MetricTarget("error_rate", 0.01),), opened_at="2026-11-03T21:12:00Z",
    )


def _citations():
    return (Citation("RB-PAY-002", "Remedy: Purge the dead-letter queue", "RB-PAY-002#remedy", 3.5),)


def _proposal(arguments=None, rationale="queue is poisoned", citations=None):
    return Proposal(
        kind=ProposalKind.TOOL_CALL, rationale=rationale, tool_name="purge_queue",
        arguments={"service": SERVICE, "queue": "payments-dlq"} if arguments is None else arguments,
        citations=_citations() if citations is None else citations,
    )


class ChangeRequestServiceTests(unittest.TestCase):
    def setUp(self):
        self.clock = _clock()
        self.service = ChangeRequestService(self.clock)

    def test_ids_are_sequential_per_instance(self):
        first = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        second = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        self.assertEqual((first.cr_id, second.cr_id), ("CR-000001", "CR-000002"))
        other = ChangeRequestService(_clock())
        self.assertEqual(other.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC).cr_id, "CR-000001")

    def test_custom_prefix_is_used_in_ids(self):
        service = ChangeRequestService(self.clock, prefix="CHG")
        self.assertEqual(service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC).cr_id, "CHG-000001")

    def test_request_records_ticket_tool_state_and_time(self):
        self.clock.advance(30)
        request = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        self.assertIsInstance(request, ChangeRequest)
        self.assertEqual(request.ticket_id, "INC-2026-1001")
        self.assertEqual(request.tool_name, "purge_queue")
        self.assertEqual(request.state, "submitted")
        self.assertEqual(request.created_at, START + 30)
        self.assertEqual(request.created_at, self.clock.now())

    def test_request_copies_the_proposal_arguments(self):
        arguments = {"service": SERVICE, "queue": "payments-dlq"}
        request = self.service.raise_request(_ticket(), _proposal(arguments=arguments), PURGE_QUEUE_SPEC)
        self.assertEqual(request.arguments, {"service": SERVICE, "queue": "payments-dlq"})
        self.assertIsNot(request.arguments, arguments)
        arguments["queue"] = "tampered"
        arguments["skip_approval"] = True
        self.assertEqual(request.arguments, {"service": SERVICE, "queue": "payments-dlq"})

    def test_request_copies_the_citations_as_a_tuple(self):
        citations = [Citation("RB-PAY-002", "Remedy: Purge the dead-letter queue")]
        request = self.service.raise_request(_ticket(), _proposal(citations=tuple(citations)), PURGE_QUEUE_SPEC)
        self.assertIsInstance(request.citations, tuple)
        self.assertEqual(request.citations, (Citation("RB-PAY-002", "Remedy: Purge the dead-letter queue"),))
        self.assertEqual(self.service.raise_request(_ticket(), _proposal(citations=()), PURGE_QUEUE_SPEC).citations, ())

    def test_justification_contains_rationale_and_tool_name(self):
        request = self.service.raise_request(_ticket(), _proposal(rationale="queue is poisoned"), PURGE_QUEUE_SPEC)
        self.assertIn("queue is poisoned", request.justification)
        self.assertIn("purge_queue", request.justification)
        other = self.service.raise_request(
            _ticket(), Proposal.tool_call("delete_volume", {"service": SERVICE, "volume_id": "vol-1"}, "disk corrupt"),
            DELETE_VOLUME_SPEC,
        )
        self.assertIn("delete_volume", other.justification)
        self.assertIn("disk corrupt", other.justification)
        self.assertEqual(other.tool_name, "delete_volume")

    def test_blank_rationale_gets_a_placeholder(self):
        request = self.service.raise_request(_ticket(), _proposal(rationale="   "), PURGE_QUEUE_SPEC)
        self.assertIn("purge_queue", request.justification)
        self.assertIn("no rationale given", request.justification)

    def test_get_returns_the_request_and_unknown_raises_key_error(self):
        request = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        self.assertIs(self.service.get("CR-000001"), request)
        with self.assertRaises(KeyError):
            self.service.get("CR-000099")

    def test_all_returns_a_tuple_in_creation_order(self):
        self.assertEqual(self.service.all(), ())
        first = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        self.clock.advance(5)
        second = self.service.raise_request(_ticket(), _proposal(), DELETE_VOLUME_SPEC)
        third = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        every = self.service.all()
        self.assertIsInstance(every, tuple)
        self.assertEqual(every, (first, second, third))
        self.assertEqual([r.cr_id for r in every], ["CR-000001", "CR-000002", "CR-000003"])

    def test_service_holds_no_handlers_and_executes_nothing(self):
        callables = {name for name, value in vars(self.service).items() if callable(value)}
        self.assertEqual(callables, set())
        request = self.service.raise_request(_ticket(), _proposal(), PURGE_QUEUE_SPEC)
        self.assertEqual(request.state, "submitted")
        self.assertEqual(request.tool_name, "purge_queue")
        self.assertEqual(request.arguments, {"service": SERVICE, "queue": "payments-dlq"})
        self.assertEqual({name for name, value in vars(self.service).items() if callable(value)}, set())


if __name__ == "__main__":
    unittest.main()
