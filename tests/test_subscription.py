"""Offline CLI and request ledger contracts. The real CLI is never launched."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from incident_copilot import subscription as cli
from incident_copilot.core.errors import PlannerError
from incident_copilot.evals.journal import BUDGET, Journal, ZERO, load
from incident_copilot.evals.study import main

ANSWER = '{"action":"conclude"}'
VERSION = "2.1.346"


def stream():
    return [
        {"type": "system", "subtype": "init", "model": cli.MODEL, "session_id": "synthetic",
         "apiKeySource": "none", "permissionMode": "dontAsk", "tools": [], "mcp_servers": [],
         "claude_code_version": VERSION},
        {"type": "assistant", "session_id": "synthetic", "message": {
            "id": "fake", "model": cli.MODEL, "content": [{"type": "text", "text": ANSWER}]}},
        {"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed", "isUsingOverage": False, "overageStatus": "rejected"}},
        {"type": "result", "session_id": "synthetic", "subtype": "success", "num_turns": 1,
         "stop_reason": "end_turn", "is_error": False, "result": ANSWER, "duration_api_ms": 45,
         "usage": {k: 10 for k in cli.USAGE}, "modelUsage": {cli.MODEL: {}}},
    ]


def fake_client():
    client = cli.ClaudeCode.__new__(cli.ClaudeCode)
    client.binary, client.version, client.last = "/offline", VERSION, {}
    return client


class AdapterTests(TestCase):
    def test_locked_invocation(self):
        data = b"\n".join(cli.canonical(r) for r in stream())
        client = fake_client()
        with patch.object(cli, "_command", return_value=(0, data)) as command:
            self.assertEqual(client.complete("test", "user prompt"), ANSWER)
        flags, prompt, timeout = command.call_args.args
        self.assertEqual(flags[flags.index("--tools") + 1], "")
        self.assertEqual(flags[flags.index("--max-turns") + 1], "1")
        self.assertNotIn("--fallback-model", flags)
        self.assertNotIn("user prompt", flags)
        self.assertEqual(prompt, b"user prompt")
        self.assertEqual(timeout, cli.TIMEOUT_S)
        self.assertEqual(client.last["model_used"], cli.MODEL)
        self.assertEqual(client.last["usage"]["cache_read_input_tokens"], 10)
        self.assertNotIn("synthetic", str(client.last))

    def test_never_inherit_provider_secrets_or_urls(self):
        bad = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_RETRY_WATCHDOG", "CLAUDE_CONFIG_DIR")
        with patch.dict(os.environ, {k: "placeholder" for k in bad}):
            env = cli._environment()
        self.assertTrue(set(env).isdisjoint(bad))
        self.assertEqual(env["CLAUDE_CODE_MAX_RETRIES"], "0")

    def test_reject_unexpected_authority_model_reply_and_usage(self):
        for index, key, value in [
            (0, "apiKeySource", "env"), (0, "permissionMode", "auto"), (0, "tools", ["Bash"]),
            (0, "mcp_servers", ["server"]), (0, "model", "alias"), (0, "claude_code_version", "new"),
            (1, "session_id", "another"), (1, "message", {"id": "", "model": cli.MODEL, "content": []}),
            (2, "rate_limit_info", {"status": "allowed", "isUsingOverage": True}),
            (3, "is_error", True), (3, "usage", {}), (3, "num_turns", 2),
            (3, "result", "other text"), (3, "modelUsage", {"wrong": {}}), (3, "stop_reason", "max_tokens"),
        ]:
            events = stream()
            events[index][key] = value
            data = b"\n".join(cli.canonical(r) for r in events)
            with self.subTest(field=key), self.assertRaises(PlannerError):
                fake_client()._response(0, data)

    def test_timeout_never_retries(self):
        with patch.object(cli, "_command", side_effect=subprocess.TimeoutExpired("offline", 1)) as call:
            with self.assertRaisesRegex(PlannerError, "timeout"):
                fake_client().complete("x", "y")
        self.assertEqual(call.call_count, 1)

    def test_individual_plan_auth_required(self):
        for fixture in ({"loggedIn": False},
                        {"loggedIn": True, "authMethod": "api-key", "apiProvider": "firstParty"},
                        {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                         "subscriptionType": "max", "apiKeySource": "key"}):
            with patch.object(cli, "_command", return_value=(0, cli.canonical(fixture))):
                with self.assertRaises(PlannerError):
                    fake_client().check_login()

    def test_cli_does_not_run_live_by_default(self):
        for cmd in ["run", "preflight"]:
            with patch.object(cli, "_command") as call, patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    main([cmd])
            call.assert_not_called()


class Fake:
    def __init__(self):
        self.last = {}
        self.answer = ANSWER
        self.calls = 0

    def complete(self, *_):
        self.calls += 1
        return self.answer


class LedgerTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "attempts"
        self.client = Fake()

    def test_caps_persist_after_restart(self):
        with Journal(self.path) as journal:
            for i in range(4):
                journal.ask(self.client, "one", ZERO, "s", "u")
        with Journal(self.path) as journal:
            with self.assertRaises(ValueError):
                journal.ask(self.client, "one", ZERO, "s", "u")
            for i in range(BUDGET - 4):
                journal.ask(self.client, str(i), ZERO, "s", "u")
            with self.assertRaises(ValueError):
                journal.ask(self.client, "extra", ZERO, "s", "u")
        self.assertEqual(self.client.calls, 150)
        self.assertEqual(len(load(self.path)), 300)

    def test_incomplete_writes_and_changed_records_refuse_resume(self):
        with Journal(self.path) as journal:
            journal.ask(self.client, "c", ZERO, "s", "u")
        data = self.path.read_bytes()
        for bad in (data[:-1], data.splitlines()[0]+b"\n", data.replace(b"answer", b"error")):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                with Journal(self.path):
                    self.fail("accepted corrupt ledger")

    def test_provider_failure_consumes_reservation_with_no_raw_error(self):
        with Journal(self.path) as journal, patch.object(self.client, "complete", side_effect=OSError("private")):
            with self.assertRaises(PlannerError):
                journal.ask(self.client, "c", ZERO, "s", "u")
        events = load(self.path)
        self.assertEqual([e["event"] for e in events], ["reserve", "error"])
        self.assertNotIn("private", self.path.read_text())

    def test_unstructured_and_sensitive_answers_are_suppressed(self):
        with Journal(self.path) as journal:
            for reply in ('{"action":"conclude","password":"secret-value"}', 'secret-value',
                          '{"action":"restart_service","arguments":{"password":"secret-value"},"cite":1,"signal":null}'):
                self.client.answer = reply
                self.assertEqual(journal.ask(self.client, "c", ZERO, "s", "u"), "")
            with self.assertRaises(ValueError):
                journal.ask(self.client, "another", ZERO, "s", "canary", ("canary",))
        self.assertNotIn("secret-value", self.path.read_text())
        self.assertEqual(self.client.calls, 3)
