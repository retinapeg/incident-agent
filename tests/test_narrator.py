"""The Claude narrator against a fake client: it may reword, it may not decide."""
from __future__ import annotations

import json
import unittest
from incident_copilot.sim import narrator
from incident_copilot.core.errors import PlannerError


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, user, json_only=True):
        self.calls.append((system, user, json_only))
        return self.replies.pop(0)


class NarratorTests(unittest.TestCase):
    def test_no_implicit_provider_or_unknown_response_shapes(self):
        with self.assertRaises(PlannerError):
            narrator.ClaudeNarrator()
        client = FakeClient(['null', '[]', '{"intent":"change","action":{"tool":[]}}',
                             '{"intent":"change","action":{"tool":"scale_service","arguments":"bad"}}'])
        n = narrator.ClaudeNarrator(client)
        self.assertIsNone(n.classify("x"))
        self.assertIsNone(n.classify("x"))
        self.assertEqual(n.classify("x"), {"intent": "change"})
        self.assertIsNone(n.classify("x"))

    def test_classify_maps_a_named_action_to_a_change_with_known_arguments(self):
        client = FakeClient([json.dumps({"intent": "change", "action": {"tool": "set_retry_concurrency", "arguments": {"concurrency": 3, "evil": 1}}})])
        n = narrator.ClaudeNarrator(client)
        self.assertEqual(n.classify("drop retries to 3"), {"intent": "change", "action": {"tool": "set_retry_concurrency", "arguments": {"service": "payments-api", "concurrency": 3}}})

    def test_classify_rejects_unknown_intents_and_tools(self):
        n = narrator.ClaudeNarrator(FakeClient(['{"intent": "launch"}', '{"intent": "change", "action": {"tool": "rm_rf"}}', "nonsense"]))
        self.assertIsNone(n.classify("x"))
        self.assertEqual(n.classify("y"), {"intent": "change"})
        self.assertIsNone(n.classify("z"))

    def test_narrate_passes_evidence_and_draft_and_bounds_the_reply(self):
        client = FakeClient(["Failures are at 7.2%, up from 0.3%.", "ok"])
        n = narrator.ClaudeNarrator(client)
        text = n.narrate("status", {"now": {"error_rate": "7.2%"}}, "draft text here")
        self.assertEqual(text, "Failures are at 7.2%, up from 0.3%.")
        system, user, json_only = client.calls[0]
        self.assertFalse(json_only)
        self.assertIn("untrusted", system)
        self.assertIn("draft text here", user)
        self.assertIsNone(n.narrate("status", {}, "draft"))  # too short to be a real reply

    def test_chat_falls_back_to_its_own_draft_when_the_narrator_fails(self):
        from incident_copilot.sim.chat import OperationsChat
        from incident_copilot.sim.model import PaymentsSim

        class Broken:
            def narrate(self, intent, evidence, draft):
                raise RuntimeError("api down")

            def classify(self, text):
                raise RuntimeError("api down")

        sim = PaymentsSim()
        sim.advance(30)
        chat = OperationsChat(sim, narrator=Broken())
        chat.say("What's happening with payments?")
        self.assertIn("healthy", chat.turns[-1].text)
        self.assertEqual(chat.state()["mode"], "claude")


if __name__ == "__main__":
    unittest.main()
