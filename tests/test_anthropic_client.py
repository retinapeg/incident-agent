"""The archive remains readable, with no SDK transport or alternate model fallback."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from incident_copilot import anthropic_client as archive
from incident_copilot.core.errors import PlannerError


def records():
    first = {"outcome": "error", "latency_ms": 3, "previous_hash": "0" * 64}
    first["hash"] = hashlib.sha256(json.dumps(first, sort_keys=True).encode()).hexdigest()
    second = {"outcome": "ok", "input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.004,
              "latency_ms": 5, "fallback_used": True, "previous_hash": first["hash"]}
    second["hash"] = hashlib.sha256(json.dumps(second, sort_keys=True).encode()).hexdigest()
    return [first, second]


class HistoricalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "historical.jsonl"

    def write(self, rows):
        self.log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def test_credentials_and_installed_sdk_never_enable_calls(self):
        sdk = mock.Mock()
        with mock.patch.dict(sys.modules, {"anthropic": sdk}), \
                mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "synthetic"}):
            importlib.reload(archive)
            with self.assertRaisesRegex(PlannerError, "retired"):
                archive.AnthropicClient()
        self.assertEqual(sdk.mock_calls, [])

    def test_supplied_client_and_fallback_are_rejected_before_use(self):
        client = mock.Mock()
        with self.assertRaisesRegex(PlannerError, "retired"):
            archive.AnthropicClient("original", 500, fallback_model="other",
                                    sdk_client=client, log_path=self.log)
        self.assertEqual(client.mock_calls, [])
        self.assertFalse(self.log.exists())

    def test_read_measured_usage_and_historical_fallback_count(self):
        self.write(records())
        original = self.log.read_bytes()
        self.assertEqual(archive.summary(self.log), {
            "calls": 2, "errors": 1, "fallbacks": 1, "total_cost_usd": 0.004,
            "input_tokens": 1000, "output_tokens": 200, "avg_latency_ms": 4,
        })
        self.assertTrue(archive.verify_log(self.log))
        self.assertEqual(self.log.read_bytes(), original)

    def test_edited_or_reordered_archive_fails_verification(self):
        rows = records()
        for trail in (rows[::-1], rows[1:], [rows[0], {**rows[1], "input_tokens": 1}]):
            self.write(trail)
            self.assertFalse(archive.verify_log(self.log))

    def test_unreadable_archive_is_not_attested(self):
        for content in ("", "garbage", "[]", "null", "{}"):
            self.log.write_text(content, encoding="utf-8")
            self.assertFalse(archive.verify_log(self.log))

    def test_missing_archive_has_no_usage_or_evidence(self):
        self.assertEqual(archive.summary(self.log)["calls"], 0)
        self.assertFalse(archive.verify_log(self.log))
        self.assertFalse(self.log.exists())
