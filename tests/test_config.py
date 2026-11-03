"""Unit tests for ``incident_copilot.ops.config``: CopilotConfig, from_dict, from_env.

Contract: docs/ARCHITECTURE.md section 9. Defaults are asserted exactly;
flat eval-case keys land in the nested ``BudgetLimits`` / ``RetryPolicy``.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from incident_copilot.ops.budget import BudgetLimits
from incident_copilot.ops.config import DEFAULT_ALLOWED_TOOLS, CopilotConfig
from incident_copilot.ops.retry import RetryPolicy

READ_TOOLS = frozenset({"search_runbooks", "get_metrics", "get_logs", "get_deployment"})
REVERSIBLE_TOOLS = frozenset({"restart_service", "scale_service", "rollback_deploy"})
IRREVERSIBLE_TOOLS = frozenset({"purge_queue", "delete_volume"})
CUSTOM = {"max_steps": 4, "max_cost": 0.25, "retry_attempts": 2, "allowed_tools": ["get_logs"]}


class CopilotConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = CopilotConfig()

    def test_default_planner_is_rules(self) -> None:
        self.assertEqual(self.config.planner, "rules")

    def test_default_max_steps_is_twelve(self) -> None:
        self.assertEqual(self.config.max_steps, 12)

    def test_default_max_rejections_is_three(self) -> None:
        self.assertEqual(self.config.max_rejections, 3)

    def test_default_approval_timeout_is_fifteen_minutes(self) -> None:
        self.assertEqual(self.config.approval_timeout_s, 900.0)

    def test_default_retrieval_top_k_is_five(self) -> None:
        self.assertEqual(self.config.retrieval_top_k, 5)

    def test_default_budget_is_twenty_calls_and_one_unit_of_cost(self) -> None:
        self.assertEqual(self.config.budget, BudgetLimits(max_tool_calls=20, max_cost=1.0))

    def test_default_retry_matches_retry_policy_defaults(self) -> None:
        self.assertEqual(self.config.retry, RetryPolicy(3, 0.5, 2.0, 8.0))

    def test_default_allowed_tools_is_the_default_allowlist(self) -> None:
        self.assertEqual(self.config.allowed_tools, DEFAULT_ALLOWED_TOOLS)

    def test_default_allowlist_is_exactly_the_seven_safe_tools(self) -> None:
        self.assertEqual(DEFAULT_ALLOWED_TOOLS, READ_TOOLS | REVERSIBLE_TOOLS)

    def test_default_allowlist_excludes_irreversible_tools(self) -> None:
        self.assertEqual(DEFAULT_ALLOWED_TOOLS & IRREVERSIBLE_TOOLS, frozenset())

    def test_default_runbook_dir_exists_on_disk(self) -> None:
        self.assertTrue(self.config.runbook_dir.is_dir())

    def test_default_runbook_dir_ends_with_data_runbooks(self) -> None:
        self.assertEqual(self.config.runbook_dir.parts[-2:], ("data", "runbooks"))

    def test_default_config_passes_validation(self) -> None:
        self.assertIsNone(self.config.validate())

    def test_from_dict_flat_max_tool_calls_sets_budget(self) -> None:
        config = CopilotConfig.from_dict({"max_tool_calls": 5})
        self.assertEqual(config.budget, BudgetLimits(max_tool_calls=5, max_cost=1.0))

    def test_from_dict_flat_max_cost_sets_budget(self) -> None:
        config = CopilotConfig.from_dict({"max_cost": 0.25})
        self.assertEqual(config.budget, BudgetLimits(max_tool_calls=20, max_cost=0.25))

    def test_from_dict_flat_retry_attempts_sets_retry(self) -> None:
        config = CopilotConfig.from_dict({"retry_attempts": 2})
        self.assertEqual(config.retry, RetryPolicy(attempts=2))

    def test_from_dict_nested_budget_mapping_sets_budget(self) -> None:
        config = CopilotConfig.from_dict({"budget": {"max_tool_calls": 4, "max_cost": 0.2}})
        self.assertEqual(config.budget, BudgetLimits(max_tool_calls=4, max_cost=0.2))

    def test_from_dict_unknown_key_raises_value_error_naming_it(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            CopilotConfig.from_dict({"bogus": 1})
        self.assertIn("bogus", str(ctx.exception))

    def test_from_dict_allowed_tools_list_becomes_frozenset(self) -> None:
        config = CopilotConfig.from_dict({"allowed_tools": ["get_metrics", "get_logs"]})
        self.assertEqual(config.allowed_tools, frozenset({"get_metrics", "get_logs"}))

    def test_from_dict_runbook_dir_string_becomes_path(self) -> None:
        config = CopilotConfig.from_dict({"runbook_dir": "/srv/runbooks"})
        self.assertEqual(config.runbook_dir, Path("/srv/runbooks"))

    def test_from_dict_empty_mapping_equals_defaults(self) -> None:
        self.assertEqual(CopilotConfig.from_dict({}), CopilotConfig())

    def test_from_dict_validates_the_result(self) -> None:
        with self.assertRaises(ValueError):
            CopilotConfig.from_dict({"max_steps": 0})

    def test_validate_rejects_zero_max_steps(self) -> None:
        with self.assertRaises(ValueError):
            CopilotConfig(max_steps=0).validate()

    def test_validate_rejects_unknown_planner(self) -> None:
        with self.assertRaises(ValueError):
            CopilotConfig(planner="magic").validate()

    def test_validate_rejects_empty_allowed_tools(self) -> None:
        with self.assertRaises(ValueError):
            CopilotConfig(allowed_tools=frozenset()).validate()

    def test_validate_rejects_zero_max_tool_calls(self) -> None:
        with self.assertRaises(ValueError):
            CopilotConfig(budget=BudgetLimits(max_tool_calls=0)).validate()

    def test_with_overrides_applies_the_change(self) -> None:
        self.assertEqual(self.config.with_overrides(max_steps=4).max_steps, 4)

    def test_with_overrides_returns_a_new_object(self) -> None:
        self.assertIsNot(self.config.with_overrides(max_steps=4), self.config)

    def test_with_overrides_leaves_the_original_unchanged(self) -> None:
        self.config.with_overrides(max_steps=4)
        self.assertEqual(self.config.max_steps, 12)

    def test_with_overrides_validates_the_result(self) -> None:
        with self.assertRaises(ValueError):
            self.config.with_overrides(max_steps=0)

    def test_to_dict_is_json_serialisable(self) -> None:
        self.assertIsInstance(json.dumps(self.config.to_dict()), str)

    def test_to_dict_sorts_allowed_tools(self) -> None:
        self.assertEqual(self.config.to_dict()["allowed_tools"], sorted(DEFAULT_ALLOWED_TOOLS))

    def test_to_dict_nests_budget_as_a_mapping(self) -> None:
        self.assertEqual(self.config.to_dict()["budget"], {"max_tool_calls": 20, "max_cost": 1.0})

    def test_to_dict_round_trips_through_from_dict(self) -> None:
        self.assertEqual(CopilotConfig.from_dict(self.config.to_dict()), self.config)

    def test_to_dict_round_trips_a_customised_config(self) -> None:
        custom = CopilotConfig.from_dict(CUSTOM)
        self.assertEqual(CopilotConfig.from_dict(custom.to_dict()), custom)


class FromEnvTests(unittest.TestCase):
    def test_max_steps_is_parsed_as_an_int(self) -> None:
        self.assertEqual(CopilotConfig.from_env({"COPILOT_MAX_STEPS": "7"}).max_steps, 7)

    def test_max_cost_is_parsed_as_a_float_into_budget(self) -> None:
        config = CopilotConfig.from_env({"COPILOT_MAX_COST": "0.25"})
        self.assertEqual(config.budget, BudgetLimits(max_tool_calls=20, max_cost=0.25))

    def test_allowed_tools_comma_string_becomes_frozenset(self) -> None:
        config = CopilotConfig.from_env({"COPILOT_ALLOWED_TOOLS": "get_metrics,get_logs"})
        self.assertEqual(config.allowed_tools, frozenset({"get_metrics", "get_logs"}))

    def test_planner_string_is_kept_as_text(self) -> None:
        self.assertEqual(CopilotConfig.from_env({"COPILOT_PLANNER": "llm"}).planner, "llm")

    def test_unrelated_keys_are_ignored(self) -> None:
        environ = {"PATH": "/usr/bin", "HOME": "/home/ops", "MAX_STEPS": "3"}
        self.assertEqual(CopilotConfig.from_env(environ), CopilotConfig())

    def test_empty_environment_equals_defaults(self) -> None:
        self.assertEqual(CopilotConfig.from_env({}), CopilotConfig())

    def test_custom_prefix_is_honoured(self) -> None:
        self.assertEqual(CopilotConfig.from_env({"IC_MAX_STEPS": "4"}, prefix="IC_").max_steps, 4)

    def test_default_prefix_keys_are_ignored_under_a_custom_prefix(self) -> None:
        config = CopilotConfig.from_env({"COPILOT_MAX_STEPS": "4"}, prefix="IC_")
        self.assertEqual(config.max_steps, 12)

    def test_unknown_prefixed_key_raises_value_error_naming_it(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            CopilotConfig.from_env({"COPILOT_BOGUS": "1"})
        self.assertIn("bogus", str(ctx.exception))
