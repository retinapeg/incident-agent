"""Unit tests for ``incident_copilot.tools.logs``: LogStore and the get_logs tool."""
from __future__ import annotations

import unittest

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel
from incident_copilot.tools.logs import DEFAULT_LIMIT, GET_LOGS_SPEC, LogStore, make_get_logs_tool
from incident_copilot.tools.registry import ToolRegistry

SERVICE = "payments-api"
LINES = [
    "2026-11-03T21:10:01Z INFO request served",
    "2026-11-03T21:10:02Z ERROR java.lang.OutOfMemoryError: Java heap space",
    "2026-11-03T21:10:03Z WARN GC overhead limit approaching",
    "2026-11-03T21:10:04Z ERROR connection pool exhausted",
    "2026-11-03T21:10:05Z INFO request served",
]


def _store():
    store = LogStore()
    store.seed(SERVICE, LINES)
    return store


class LogStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = _store()

    def test_tail_returns_last_limit_lines_and_flags_truncation(self):
        out = self.store.tail(SERVICE, limit=2)
        self.assertEqual(out, {"service": SERVICE, "lines": LINES[-2:], "truncated": True})

    def test_tail_is_not_truncated_when_limit_covers_every_line(self):
        self.assertEqual(self.store.tail(SERVICE, limit=5), {"service": SERVICE, "lines": LINES, "truncated": False})
        self.assertEqual(self.store.tail(SERVICE, limit=50)["truncated"], False)

    def test_default_limit_is_fifty(self):
        self.assertEqual(DEFAULT_LIMIT, 50)
        self.store.seed(SERVICE, [f"line {i}" for i in range(60)])
        out = self.store.tail(SERVICE)
        self.assertEqual(len(out["lines"]), 50)
        self.assertEqual(out["lines"][0], "line 10")
        self.assertTrue(out["truncated"])

    def test_pattern_filter_is_a_case_insensitive_substring(self):
        out = self.store.tail(SERVICE, pattern="outofmemory")
        self.assertEqual(out["lines"], [LINES[1]])
        self.assertFalse(out["truncated"])
        self.assertEqual(self.store.tail(SERVICE, pattern="ERROR")["lines"], [LINES[1], LINES[3]])
        self.assertEqual(self.store.tail(SERVICE, pattern="error")["lines"], [LINES[1], LINES[3]])
        self.assertEqual(self.store.tail(SERVICE, pattern="nothing here"), {"service": SERVICE, "lines": [], "truncated": False})

    def test_pattern_filters_before_the_limit_applies(self):
        out = self.store.tail(SERVICE, limit=1, pattern="error")
        self.assertEqual(out["lines"], [LINES[3]])
        self.assertTrue(out["truncated"])
        self.assertEqual(self.store.tail(SERVICE, limit=2, pattern="error")["truncated"], False)

    def test_empty_pattern_matches_everything(self):
        self.assertEqual(self.store.tail(SERVICE, pattern="")["lines"], LINES)
        self.assertEqual(self.store.tail(SERVICE, pattern=None)["lines"], LINES)

    def test_unknown_service_returns_no_lines_untruncated(self):
        self.assertEqual(self.store.tail("ghost"), {"service": "ghost", "lines": [], "truncated": False})
        self.assertEqual(LogStore().tail(SERVICE, limit=1), {"service": SERVICE, "lines": [], "truncated": False})

    def test_returned_lines_are_a_copy(self):
        first = self.store.tail(SERVICE)
        first["lines"].append("injected")
        first["lines"][0] = "mutated"
        second = self.store.tail(SERVICE)
        self.assertEqual(second["lines"], LINES)
        self.assertIsNot(first["lines"], second["lines"])

    def test_seeding_again_replaces_the_lines(self):
        self.store.seed(SERVICE, ["only line"])
        self.assertEqual(self.store.tail(SERVICE), {"service": SERVICE, "lines": ["only line"], "truncated": False})
        self.store.seed(SERVICE, [])
        self.assertEqual(self.store.tail(SERVICE)["lines"], [])

    def test_seed_stores_lines_as_strings_and_copies_the_input(self):
        source = ["a", 2]
        self.store.seed("svc", source)
        source.append("late")
        self.assertEqual(self.store.tail("svc")["lines"], ["a", "2"])

    def test_invalid_limit_raises_tool_error(self):
        for limit in (0, -1, 1.5, "10", True, None):
            with self.assertRaises(ToolError):
                self.store.tail(SERVICE, limit=limit)

    def test_get_logs_spec_matches_the_catalogue(self):
        spec = GET_LOGS_SPEC
        self.assertEqual(spec.name, "get_logs")
        self.assertIs(spec.effect, ActionEffect.READ)
        self.assertIs(spec.min_level, SupportLevel.L1)
        self.assertEqual(spec.required_args, ("service",))
        self.assertEqual(spec.optional_args, ("pattern", "limit"))
        self.assertEqual(spec.cost, 0.002)
        self.assertEqual(spec.latency_ms, 200)
        self.assertFalse(spec.is_remedy)

    def test_make_get_logs_tool_registers_and_invokes(self):
        spec, handler = make_get_logs_tool(self.store)
        self.assertIs(spec, GET_LOGS_SPEC)
        self.assertEqual(handler(service=SERVICE, limit=2), self.store.tail(SERVICE, limit=2))
        registry = ToolRegistry()
        registry.register(spec, handler)
        result = registry.invoke("get_logs", {"service": SERVICE, "pattern": "error", "limit": 1})
        self.assertTrue(result.ok)
        self.assertEqual(result.output, {"service": SERVICE, "lines": [LINES[3]], "truncated": True})
        self.assertEqual((result.cost, result.latency_ms), (0.002, 200))
        failed = registry.invoke("get_logs", {"service": SERVICE, "limit": 0})
        self.assertFalse(failed.ok)
        self.assertEqual(failed.error, "limit must be an integer >= 1")


if __name__ == "__main__":
    unittest.main()
