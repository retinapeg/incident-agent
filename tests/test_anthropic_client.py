"""The Claude client, against a fake SDK: fallback, logging, the hash chain, cost."""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from incident_copilot.core.errors import PlannerError


class FakeAPIError(Exception):
    pass


def fake_sdk_module():
    module = types.ModuleType("anthropic")
    module.APIError = FakeAPIError
    module.Anthropic = lambda: None
    return module


class Block:
    def __init__(self, kind, text=""):
        self.type, self.text = kind, text


class FakeMessages:
    """Answers per model: a string reply, or an exception to raise."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.models = []

    def create(self, model, max_tokens, system, messages):
        self.models.append(model)
        outcome = self.behaviour[model]
        if isinstance(outcome, Exception):
            raise outcome
        return types.SimpleNamespace(
            id="msg_1", model=model, stop_reason="end_turn",
            usage=types.SimpleNamespace(input_tokens=1000, output_tokens=200),
            content=[Block("thinking"), Block("text", outcome)],
        )


class AnthropicClientTests(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.dict(sys.modules, {"anthropic": fake_sdk_module()})
        self.patch.start()
        import incident_copilot.anthropic_client as client_module
        self.mod = importlib.reload(client_module)
        self.dir = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.dir.name, "calls.jsonl")

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()
        import incident_copilot.anthropic_client as client_module
        importlib.reload(client_module)

    def client(self, behaviour):
        sdk = types.SimpleNamespace(messages=FakeMessages(behaviour))
        return self.mod.AnthropicClient("claude-sonnet-5-5", 500, log_path=self.log, sdk_client=sdk), sdk

    def test_text_blocks_only_and_json_fence_stripped(self):
        client, _ = self.client({"claude-sonnet-5-5": '```json\n{"kind": "conclude"}\n```'})
        self.assertEqual(client.complete("s", "u"), '{"kind": "conclude"}')

    def test_cost_is_priced_from_tokens(self):
        client, _ = self.client({"claude-sonnet-5-5": "{}"})
        client.complete("s", "u")
        # 1000 in at $2/M + 200 out at $10/M = $0.004
        self.assertAlmostEqual(client.calls[-1]["cost_usd"], 0.004)

    def test_option_d_falls_back_to_the_cheaper_model(self):
        client, sdk = self.client({"claude-sonnet-5-5": FakeAPIError("overloaded"), "claude-haiku-5-5": "{}"})
        self.assertEqual(client.complete("s", "u"), "{}")
        self.assertEqual(sdk.messages.models, ["claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertEqual([c["outcome"] for c in client.calls], ["error", "ok"])
        self.assertTrue(client.calls[-1]["fallback_used"])

    def test_both_failing_raises_planner_error_so_the_loop_stops_safely(self):
        client, _ = self.client({"claude-sonnet-5-5": FakeAPIError("down"), "claude-haiku-5-5": FakeAPIError("down")})
        with self.assertRaises(PlannerError):
            client.complete("s", "u")
        self.assertEqual(len(client.calls), 2)

    def test_log_is_hash_chained_across_clients_and_detects_tampering(self):
        first, _ = self.client({"claude-sonnet-5-5": "{}"})
        first.complete("s", "u")
        second, _ = self.client({"claude-sonnet-5-5": "{}"})
        second.complete("s", "u2")
        self.assertTrue(self.mod.verify_log(self.log))
        self.assertEqual(self.mod.summary(self.log)["calls"], 2)
        with open(self.log) as f:
            rows = [json.loads(line) for line in f]
        rows[0]["reply"] = "edited"
        with open(self.log, "w") as f:
            f.write("".join(json.dumps(row) + "\n" for row in rows))
        self.assertFalse(self.mod.verify_log(self.log))

    def test_summary_of_a_missing_log_is_empty(self):
        self.assertEqual(self.mod.summary(os.path.join(self.dir.name, "none.jsonl"))["calls"], 0)


if __name__ == "__main__":
    unittest.main()
