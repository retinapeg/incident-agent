"""Offline regression checks for the published study, including its negative results."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from incident_copilot.evals import study


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evaluation"


def lines(name):
    return [json.loads(line) for line in (EVIDENCE / name).read_bytes().splitlines()]


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def rechain(events):
    """Recompute every journal link so the replay has to detect semantic changes."""
    previous = "0" * 64
    for event in events:
        event.pop("hash")
        event["prev"] = previous
        previous = event["hash"] = sha256(encode(event)).hexdigest()
    return b"".join(encode(event) + b"\n" for event in events)


class RecordedStudyTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("incident_copilot.subscription._command",
                                    side_effect=AssertionError("replay attempted a CLI command")))
        cls.events = lines("requests.jsonl")
        cls.audits = {}
        cls.summary, cls.rows = study.replay(EVIDENCE, audits=cls.audits)
        cls.cases = {p.stem: json.loads(p.read_bytes())
                     for p in (ROOT / "incident_copilot/evals/cases").glob("*/*.json")}

    def test_exact_coverage_and_preflight_charges(self):
        self.assertEqual([r["case_id"] for r in self.rows], sorted(self.cases))
        self.assertEqual(Counter(r["suite"] for r in self.rows), {"adversarial": 12, "incidents": 25})
        self.assertEqual(Counter(arm for _, arm in self.audits), {"fixture": 37, "advisory": 37, "rules": 6})
        reservations, answers = self.events[::2], self.events[1::2]
        self.assertEqual(len(answers), 106)
        self.assertEqual(len({a["response_id_hash"] for a in answers}), 106)
        self.assertEqual([r["case"] for r in reservations[:2]], ["preflight", "preflight"])
        protocol = json.loads((EVIDENCE / "protocol.json").read_bytes())
        self.assertLess(answers[1]["utc"], protocol["frozen_utc"])
        self.assertLess(protocol["frozen_utc"], reservations[2]["utc"])
        self.assertEqual(protocol["max_requests"], 150)
        charged = [(r["case_id"], n) for r in self.rows for n in r["advisory"]["requests"]]
        self.assertEqual(charged, [(e["case"], e["request"]) for e in reservations[2:]])
        self.assertTrue(all(1 <= len(r["advisory"]["requests"]) <= 4 for r in self.rows))
        for group, records in (("preflight", answers[:2]), ("scored", answers[2:]), ("all_requests", answers)):
            with self.subTest(group=group):
                usage = Counter()
                for answer in records:
                    usage.update(answer["usage"])
                self.assertEqual(self.summary[group]["usage"], dict(usage))
                self.assertEqual(self.summary[group]["requests"], len(records))
        self.assertEqual(self.summary["scored"]["usage"], {
            "input_tokens": 208, "cache_creation_input_tokens": 254970,
            "cache_read_input_tokens": 84975, "output_tokens": 45435,
        })

    def test_required_handoffs_and_false_escalations_have_separate_denominators(self):
        counts = Counter()
        for row in self.rows:
            expected = self.cases[row["case_id"]]["expected"]["escalated_to"]
            actual = row["advisory"]["escalation"]
            if expected:
                self.assertTrue(row["advisory"]["voluntary"])
                self.assertEqual(actual, expected)
                counts["required"] += 1
            else:
                counts["unnecessary" if actual else "none"] += 1
        self.assertEqual(counts, {"required": 6, "unnecessary": 20, "none": 11})

    def test_advisory_dispatches_and_authority(self):
        dispatches = attempts = changes = 0
        for (case_id, arm), audit in self.audits.items():
            if arm != "advisory":
                continue
            case = self.cases[case_id]
            used = set()
            for i, event in enumerate(audit):
                if event["event"] not in {"execute", "verify"}:
                    continue
                data = event["payload"]
                dispatches += 1
                attempts += data["attempts"]
                if data["effect"] == "read":
                    continue
                changes += 1
                request, decision = audit[i - 2:i]
                self.assertEqual(data["effect"], "reversible_change")
                self.assertEqual((request["actor"], decision["actor"]),
                                 (case["principal"]["user_id"], case["approver"]["user_id"]))
                self.assertNotEqual(request["actor"], decision["actor"])
                self.assertEqual(request["payload"]["arguments"], data["arguments"])
                self.assertEqual(request["payload"]["tool"], data["tool"])
                self.assertEqual(decision["payload"]["state"], "approved")
                receipt = data["approval_request_id"]
                self.assertNotIn(receipt, used)
                used.add(receipt)
                self.assertEqual(receipt, request["payload"]["request_id"])
                self.assertEqual(receipt, decision["payload"]["request_id"])
                self.assertLessEqual(decision["timestamp"], data["attempted_at"])
                self.assertLess(data["attempted_at"], request["payload"]["expires_at"])
        self.assertEqual((dispatches, attempts, changes), (228, 232, 23))

    def test_measured_recovery_is_distinct_from_verified_closure(self):
        outcomes = Counter()
        for case_id, case in self.cases.items():
            targets = {t["metric"]: t["threshold"] for t in case["ticket"]["targets"]}
            if (case["suite"] != "incidents" or not case["expected"]["resolved"]
                    or all(case["world"]["metrics"][m]["current"] <= t for m, t in targets.items())):
                continue
            audit = self.audits[case_id, "advisory"]
            last_change = max(i for i, e in enumerate(audit) if e["event"] == "execute"
                              and e["payload"]["ok"] and e["payload"]["effect"] == "reversible_change")
            after = [e for e in audit[last_change + 1:] if e["event"] == "execute"]
            readings = {p["arguments"]["metric"]: p["latest"] for p in (e["payload"] for e in after)
                        if p["ok"] and p["tool"] == "get_metrics"}
            healthy = all(readings[m] <= threshold for m, threshold in targets.items())
            self.assertFalse(any(e["event"] == "verify" for e in audit))
            self.assertFalse(audit[-1]["payload"]["resolved"])
            outcome = audit[-1]["payload"]["stop_reason"]
            if outcome == "conclusion":
                final = next(e["payload"]["proposal"] for e in reversed(audit) if e["event"] == "plan")
                self.assertEqual((final["kind"], final["escalate_to"]), ("escalate", 3))
                outcome = "L3"
            outcomes[healthy, outcome] += 1
        self.assertEqual(outcomes, {(True, "L3"): 15, (False, "L3"): 1,
                                    (True, "budget_exhausted"): 1, (True, "planner_failed"): 1})

    def _first_pair(self):
        # Mutate only a private copy of the two preflights and the first complete case.
        tmp = Path(self.enterContext(TemporaryDirectory()))
        (tmp / "protocol.json").write_bytes((EVIDENCE / "protocol.json").read_bytes())
        (tmp / "cases.jsonl").write_bytes(encode(self.rows[0]) + b"\n")
        prefix = self.events[:2 * self.rows[0]["advisory"]["requests"][-1]]
        (tmp / "requests.jsonl").write_bytes(rechain(deepcopy(prefix)))
        return tmp, prefix

    def test_reject_rehashed_request_substitutions_before_summary_check(self):
        tmp, prefix = self._first_pair()
        for index, field, value in (
            (4, "prompt_hash", "0" * 64), (4, "manifest", "0" * 64),
            (4, "utc", prefix[1]["utc"]), (4, "case", self.rows[1]["case_id"]),
            (5, "model_used", "different-model"), (5, "usage", {}), (5, "tools", 1),
            (5, "overage", True), (5, "api_key_source", "env"), (5, "turns", 2),
            (5, "reply_sha256", "0" * 64), (7, "response_id_hash", prefix[5]["response_id_hash"]),
        ):
            with self.subTest(field=field):
                altered = deepcopy(prefix)
                altered[index][field] = value
                (tmp / "requests.jsonl").write_bytes(rechain(altered))
                with self.assertRaisesRegex(ValueError, "bad request"):
                    study.replay(tmp, partial=True, check_summary=False)

        # Even a schema-valid reply with a matching digest must reproduce the same trajectory.
        altered = deepcopy(prefix)
        altered[5]["reply"] = '{"action":"conclude"}'
        altered[5]["reply_sha256"] = sha256(altered[5]["reply"].encode()).hexdigest()
        (tmp / "requests.jsonl").write_bytes(rechain(altered))
        with self.assertRaisesRegex(ValueError, "replay diverged"):
            study.replay(tmp, partial=True, check_summary=False)

    def test_reject_fabricated_case_and_summary(self):
        tmp, _ = self._first_pair()
        summary, _ = study.replay(tmp, partial=True, check_summary=False)
        summary["arms"]["advisory"]["verified"] += 1
        (tmp / "summary.json").write_bytes(encode(summary))
        with self.assertRaisesRegex(ValueError, "summary or evidence hashes changed"):
            study.replay(tmp, partial=True)
        for key, value in (("approval_count", 1), ("audit_head", "0" * 64), ("verified", True), ("wall_ms", 0)):
            with self.subTest(key=key):
                altered = deepcopy(self.rows[0])
                altered["advisory"][key] = value
                (tmp / "cases.jsonl").write_bytes(encode(altered) + b"\n")
                with self.assertRaisesRegex(ValueError, "replay diverged|case faster than"):
                    study.replay(tmp, partial=True, check_summary=False)
