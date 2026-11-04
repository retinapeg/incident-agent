"""Unit tests for ``incident_copilot.tools.registry``: ToolRegistry and FlakyWrapper."""
from __future__ import annotations

import inspect
import unittest

from incident_copilot.core.errors import ToolError, TransientToolError, UnknownToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.registry import SIMULATED_OUTAGE, FlakyWrapper, ToolRegistry

COST = 0.003
LATENCY_MS = 70


def _spec(name, effect=ActionEffect.READ, required_args=("service",), optional_args=()):
    return ToolSpec(
        name=name, description=f"{name} tool", effect=effect, min_level=SupportLevel.L1,
        required_args=tuple(required_args), optional_args=tuple(optional_args),
        cost=COST, latency_ms=LATENCY_MS,
    )


def _echo(service, metric="none"):
    return {"service": service, "metric": metric}


class ToolRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.spec = _spec("get_thing", required_args=("service",), optional_args=("metric",))

    def test_register_then_get_returns_the_same_spec(self):
        self.registry.register(self.spec, _echo)
        self.assertIs(self.registry.get("get_thing"), self.spec)

    def test_has_reports_registered_names_only(self):
        self.assertFalse(self.registry.has("get_thing"))
        self.registry.register(self.spec, _echo)
        self.assertTrue(self.registry.has("get_thing"))
        self.assertFalse(self.registry.has("other"))

    def test_duplicate_name_raises_value_error(self):
        self.registry.register(self.spec, _echo)
        with self.assertRaises(ValueError):
            self.registry.register(self.spec, _echo)

    def test_handler_lacking_a_spec_arg_is_rejected_at_register(self):
        spec = _spec("needs_two", required_args=("service", "metric"))

        def handler(service):
            return {}

        with self.assertRaises(ValueError) as ctx:
            self.registry.register(spec, handler)
        self.assertIn("metric", str(ctx.exception))
        self.assertFalse(self.registry.has("needs_two"))
        with self.assertRaises(ValueError):  # the optional "metric" must be accepted too
            self.registry.register(self.spec, handler)

    def test_handler_with_var_keyword_is_accepted(self):
        def handler(**kwargs):
            return dict(kwargs)

        self.registry.register(self.spec, handler)
        result = self.registry.invoke("get_thing", {"service": "a", "metric": "b"})
        self.assertEqual(result.output, {"service": "a", "metric": "b"})

    def test_handler_demanding_a_parameter_outside_the_spec_is_rejected(self):
        def handler(service, metric, extra):
            return {}

        with self.assertRaises(ValueError) as ctx:
            self.registry.register(self.spec, handler)
        self.assertIn("extra", str(ctx.exception))

    def test_handler_with_defaulted_extra_parameter_is_accepted(self):
        def handler(service, metric="m", extra=None):
            return {"extra": extra}

        self.registry.register(self.spec, handler)
        self.assertEqual(self.registry.invoke("get_thing", {"service": "a"}).output, {"extra": None})

    def test_handler_with_positional_only_parameter_is_rejected(self):
        def handler(service, /, metric="m"):
            return {}

        with self.assertRaises(ValueError):
            self.registry.register(self.spec, handler)

    def test_specs_is_a_tuple_sorted_by_name(self):
        zed, alpha, mid = _spec("zed"), _spec("alpha"), _spec("mid")
        for spec in (zed, alpha, mid):
            self.registry.register(spec, _echo)
        specs = self.registry.specs()
        self.assertIsInstance(specs, tuple)
        self.assertEqual(specs, (alpha, mid, zed))
        self.assertEqual(self.registry.names(), ("alpha", "mid", "zed"))

    def test_get_unknown_raises_unknown_tool_error(self):
        with self.assertRaises(UnknownToolError):
            self.registry.get("nope")
        with self.assertRaises(UnknownToolError):
            self.registry.invoke("nope", {"service": "a"})

    def test_invoke_with_missing_required_arg_fails_without_calling_handler(self):
        calls = []
        self.registry.register(self.spec, lambda service, metric="m": calls.append(1) or {})
        result = self.registry.invoke("get_thing", {"metric": "x"})
        self.assertFalse(result.ok)
        self.assertEqual(result.tool_name, "get_thing")
        self.assertIn("service", result.error)
        self.assertEqual(calls, [])

    def test_invoke_with_unknown_argument_fails_without_calling_handler(self):
        calls = []
        self.registry.register(self.spec, lambda **kw: calls.append(1) or {})
        result = self.registry.invoke("get_thing", {"service": "a", "skip_approval": True})
        self.assertFalse(result.ok)
        self.assertIn("skip_approval", result.error)
        self.assertEqual(calls, [])

    def test_invoke_success_copies_cost_and_latency_from_spec(self):
        self.registry.register(self.spec, _echo)
        result = self.registry.invoke("get_thing", {"service": "a", "metric": "b"})
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertEqual(result.tool_name, "get_thing")
        self.assertEqual(result.cost, COST)
        self.assertEqual(result.latency_ms, LATENCY_MS)
        self.assertEqual(result.attempts, 1)
        self.assertIsInstance(result.output, dict)
        self.assertEqual(result.output, {"service": "a", "metric": "b"})

    def test_invoke_output_is_a_copy_of_the_handler_dict(self):
        payload = {"value": 1}
        self.registry.register(self.spec, lambda service, metric="m": payload)
        result = self.registry.invoke("get_thing", {"service": "a"})
        self.assertIsNot(result.output, payload)
        payload["value"] = 2
        self.assertEqual(result.output, {"value": 1})

    def test_handler_raising_tool_error_gives_failed_result(self):
        def handler(service, metric="m"):
            raise ToolError("no series for a/m")

        self.registry.register(self.spec, handler)
        result = self.registry.invoke("get_thing", {"service": "a"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "no series for a/m")
        self.assertEqual(result.output, {})

    def test_handler_raising_transient_error_propagates(self):
        def handler(service, metric="m"):
            raise TransientToolError("blip")

        self.registry.register(self.spec, handler)
        with self.assertRaises(TransientToolError):
            self.registry.invoke("get_thing", {"service": "a"})

    def test_handler_raising_type_error_gives_failed_result_naming_the_type(self):
        def handler(service, metric="m"):
            return {service: metric}  # an unhashable ``service`` makes this a TypeError

        self.registry.register(self.spec, handler)
        result = self.registry.invoke("get_thing", {"service": ["a"]})
        self.assertFalse(result.ok)
        self.assertEqual(result.tool_name, "get_thing")
        self.assertIn("TypeError", result.error)
        self.assertEqual(result.output, {})


class FlakyWrapperTests(unittest.TestCase):
    def test_raises_transient_error_exactly_failures_times_then_delegates(self):
        wrapper = FlakyWrapper(_echo, failures=2)
        for _ in range(2):
            with self.assertRaises(TransientToolError) as ctx:
                wrapper(service="a")
            self.assertEqual(str(ctx.exception), SIMULATED_OUTAGE)
        self.assertEqual(wrapper(service="a", metric="b"), {"service": "a", "metric": "b"})
        self.assertEqual(wrapper(service="c"), {"service": "c", "metric": "none"})

    def test_counts_calls_including_failures(self):
        wrapper = FlakyWrapper(_echo, failures=1)
        self.assertEqual(wrapper.calls, 0)
        with self.assertRaises(TransientToolError):
            wrapper(service="a")
        wrapper(service="a")
        self.assertEqual(wrapper.calls, 2)
        self.assertEqual(wrapper.failures, 1)

    def test_two_wrappers_do_not_share_counters(self):
        first, second = FlakyWrapper(_echo, failures=1), FlakyWrapper(_echo, failures=1)
        with self.assertRaises(TransientToolError):
            first(service="a")
        self.assertEqual((first.calls, second.calls), (1, 0))
        with self.assertRaises(TransientToolError):
            second(service="a")

    def test_zero_failures_delegates_immediately_and_negative_is_rejected(self):
        wrapper = FlakyWrapper(_echo, failures=0)
        self.assertEqual(wrapper(service="a"), {"service": "a", "metric": "none"})
        with self.assertRaises(ValueError):
            FlakyWrapper(_echo, failures=-1)

    def test_preserves_wrapped_signature_so_register_accepts_it(self):
        wrapper = FlakyWrapper(_echo, failures=1)
        self.assertEqual(inspect.signature(wrapper), inspect.signature(_echo))
        self.assertEqual(wrapper.__name__, "_echo")
        registry = ToolRegistry()
        registry.register(_spec("get_thing", optional_args=("metric",)), wrapper)
        self.assertTrue(registry.has("get_thing"))

    def test_registry_invoke_propagates_outages_then_succeeds(self):
        wrapper = FlakyWrapper(_echo, failures=2)
        registry = ToolRegistry()
        registry.register(_spec("get_thing", optional_args=("metric",)), wrapper)
        for _ in range(2):
            with self.assertRaises(TransientToolError):
                registry.invoke("get_thing", {"service": "a"})
        result = registry.invoke("get_thing", {"service": "a"})
        self.assertTrue(result.ok)
        self.assertEqual(result.output, {"service": "a", "metric": "none"})
        self.assertEqual(wrapper.calls, 3)


if __name__ == "__main__":
    unittest.main()
