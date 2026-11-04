"""Unit tests for ``incident_copilot.governance.audit``: the hash chain and redacted payloads."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import unittest

from incident_copilot.core.models import ApprovalState, AuditRecord, Principal, Role
from incident_copilot.governance.audit import AuditTrail, compute_hash
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.clock import SimulatedClock

START = 1_000_000.0
TICKET = "INC-2026-1001"
HASH_ARGS = {
    "previous_hash": AuditTrail.GENESIS,
    "sequence": 0,
    "timestamp": START,
    "ticket_id": TICKET,
    "event": "plan",
    "actor": "copilot",
    "payload": {"step": 1, "tool": "get_logs"},
}


def _hash_with(**changes: object) -> str:
    return compute_hash(**{**HASH_ARGS, **changes})


class ComputeHashTests(unittest.TestCase):
    def test_same_inputs_give_same_hash(self) -> None:
        self.assertEqual(compute_hash(**HASH_ARGS), compute_hash(**HASH_ARGS))

    def test_hash_is_sha256_of_canonical_json(self) -> None:
        canonical = json.dumps(HASH_ARGS, sort_keys=True, separators=(",", ":"))
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.assertEqual(expected, compute_hash(**HASH_ARGS))

    def test_changing_previous_hash_changes_hash(self) -> None:
        self.assertNotEqual(compute_hash(**HASH_ARGS), _hash_with(previous_hash="f" * 64))

    def test_changing_payload_changes_hash(self) -> None:
        self.assertNotEqual(compute_hash(**HASH_ARGS), _hash_with(payload={"step": 2, "tool": "get_logs"}))

    def test_changing_actor_changes_hash(self) -> None:
        self.assertNotEqual(compute_hash(**HASH_ARGS), _hash_with(actor="a.kumar"))

    def test_every_other_field_participates_in_the_hash(self) -> None:
        baseline = compute_hash(**HASH_ARGS)
        changes = (("sequence", 1), ("timestamp", START + 1), ("ticket_id", "INC-2"), ("event", "gate"))
        for field, value in changes:
            with self.subTest(field=field):
                self.assertNotEqual(baseline, _hash_with(**{field: value}))


class AuditTrailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = SimulatedClock(START)
        self.trail = AuditTrail(self.clock, Redactor(), TICKET)

    def _append(self, count: int) -> list[AuditRecord]:
        return [self.trail.append(f"event_{i}", "copilot", {"step": i}) for i in range(count)]

    def test_first_record_links_to_genesis_with_sequence_zero(self) -> None:
        record = self.trail.append("run_started", "a.kumar", {})
        self.assertEqual(AuditTrail.GENESIS, record.previous_hash)
        self.assertEqual(0, record.sequence)

    def test_second_record_links_to_first_record_hash(self) -> None:
        first, second = self._append(2)
        self.assertEqual(first.record_hash, second.previous_hash)
        self.assertEqual(1, second.sequence)

    def test_record_hash_is_recomputable_from_its_fields(self) -> None:
        record = self.trail.append("plan", "copilot", {"step": 1})
        expected = compute_hash(AuditTrail.GENESIS, 0, START, TICKET, "plan", "copilot", {"step": 1})
        self.assertEqual(expected, record.record_hash)

    def test_verify_is_true_for_empty_trail(self) -> None:
        self.assertIs(True, self.trail.verify())

    def test_verify_is_true_for_three_records(self) -> None:
        self._append(3)
        self.assertIs(True, self.trail.verify())

    def test_verify_is_false_after_a_middle_record_is_altered(self) -> None:
        self._append(3)
        self.trail._records[1] = dataclasses.replace(self.trail._records[1], actor="x")
        self.assertIs(False, self.trail.verify())

    def test_verify_is_false_after_a_middle_record_is_removed(self) -> None:
        self._append(3)
        del self.trail._records[1]
        self.assertIs(False, self.trail.verify())

    def test_append_redacts_password_in_payload(self) -> None:
        record = self.trail.append("observe", "copilot", {"detail": "password=Hunter2!"})
        self.assertEqual({"detail": "password=[REDACTED:password]"}, record.payload)

    def test_secret_never_appears_in_serialised_trail(self) -> None:
        self.trail.append("observe", "copilot", {"lines": ["login password=Hunter2! ok"]})
        self.assertNotIn("Hunter2!", json.dumps(self.trail.to_dicts()))

    def test_append_redacts_an_email_actor_and_the_chain_still_verifies(self) -> None:
        record = self.trail.append("approval_decided", "m.weber@example.com", {"state": "approved"})
        self.assertEqual("[REDACTED:email]", record.actor)
        self.assertIs(True, self.trail.verify())
        self.assertNotIn("m.weber@example.com", json.dumps(self.trail.to_dicts()))

    def test_enum_payload_value_is_stored_as_plain_string(self) -> None:
        record = self.trail.append("approval_decided", "m.weber", {"state": ApprovalState.APPROVED})
        self.assertEqual({"state": "approved"}, record.payload)
        self.assertIs(str, type(record.payload["state"]))

    def test_dataclass_payload_value_becomes_dict(self) -> None:
        principal = Principal("a.kumar", Role.L2_ENGINEER)
        record = self.trail.append("run_started", "a.kumar", {"principal": principal})
        self.assertEqual({"principal": {"user_id": "a.kumar", "role": "l2_engineer"}}, record.payload)

    def test_tuple_payload_value_becomes_list(self) -> None:
        record = self.trail.append("plan", "copilot", {"tags": ("prod", "eu")})
        self.assertEqual({"tags": ["prod", "eu"]}, record.payload)
        self.assertIs(list, type(record.payload["tags"]))

    def test_last_hash_of_empty_trail_is_genesis(self) -> None:
        self.assertEqual("0" * 64, self.trail.last_hash())

    def test_last_hash_is_newest_record_hash(self) -> None:
        first, second = self._append(2)
        self.assertNotEqual(first.record_hash, self.trail.last_hash())
        self.assertEqual(second.record_hash, self.trail.last_hash())

    def test_len_counts_appended_records(self) -> None:
        self.assertEqual(0, len(self.trail))
        self._append(3)
        self.assertEqual(3, len(self.trail))

    def test_timestamps_come_from_the_clock(self) -> None:
        first = self.trail.append("a", "copilot", {})
        self.clock.advance(12.5)
        second = self.trail.append("b", "copilot", {})
        self.assertEqual((START, START + 12.5), (first.timestamp, second.timestamp))

    def test_records_returns_a_tuple_snapshot(self) -> None:
        first = self.trail.append("a", "copilot", {})
        snapshot = self.trail.records()
        self.trail.append("b", "copilot", {})
        self.assertEqual((first,), snapshot)

    def test_two_trails_do_not_share_records(self) -> None:
        other = AuditTrail(self.clock, Redactor(), "INC-2")
        self.trail.append("a", "copilot", {})
        self.assertEqual(0, len(other))
        self.assertEqual((), other.records())
        self.assertEqual(AuditTrail.GENESIS, other.last_hash())


if __name__ == "__main__":
    unittest.main()
