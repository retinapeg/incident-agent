"""Run configuration: limits, policies and the tool allowlist.

``CopilotConfig`` is built once from defaults, a mapping (eval case JSON) or
environment variables, and validated before any run starts. The nested
``BudgetLimits`` and ``RetryPolicy`` may be given as mappings or through the
flat keys eval cases use (``max_tool_calls``, ``max_cost``, ``retry_attempts``,
``retry_base_delay_s``).
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Mapping

from incident_copilot.ops.budget import BudgetLimits
from incident_copilot.ops.retry import RetryPolicy

DEFAULT_ALLOWED_TOOLS = frozenset({
    "search_runbooks", "get_metrics", "get_logs", "get_deployment",
    "restart_service", "scale_service", "rollback_deploy",
})
DEFAULT_RUNBOOK_DIR = Path(__file__).resolve().parent.parent / "data" / "runbooks"
RULES_PLANNER = "rules"
SCRIPTED_PLANNER = "scripted"
LLM_PLANNER = "llm"
PLANNERS = (RULES_PLANNER, SCRIPTED_PLANNER, LLM_PLANNER)
FLAT_BUDGET_KEYS = {"max_tool_calls": "max_tool_calls", "max_cost": "max_cost"}
FLAT_RETRY_KEYS = {"retry_attempts": "attempts", "retry_base_delay_s": "base_delay_s"}
FLAT_KEYS = frozenset(FLAT_BUDGET_KEYS) | frozenset(FLAT_RETRY_KEYS)


@dataclass(frozen=True)
class CopilotConfig:
    """Everything the factory needs to assemble one incident loop."""

    planner: str = RULES_PLANNER
    max_steps: int = 12
    max_rejections: int = 3
    approval_timeout_s: float = 900.0
    retrieval_top_k: int = 5
    budget: BudgetLimits = BudgetLimits()
    retry: RetryPolicy = RetryPolicy()
    allowed_tools: frozenset[str] = DEFAULT_ALLOWED_TOOLS
    runbook_dir: Path = DEFAULT_RUNBOOK_DIR

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CopilotConfig:
        """Build and validate a config; unknown keys raise ``ValueError``."""
        names = {f.name for f in fields(cls)}
        unknown = sorted(str(k) for k in set(data) - names - FLAT_KEYS)
        if unknown:
            raise ValueError(f"unknown config keys: {', '.join(unknown)}")
        values = {n: data[n] for n in names if n in data}
        values["budget"] = _nested(BudgetLimits, data, "budget", FLAT_BUDGET_KEYS)
        values["retry"] = _nested(RetryPolicy, data, "retry", FLAT_RETRY_KEYS)
        for name, convert in (("allowed_tools", _tool_set), ("runbook_dir", Path)):
            if name in values:
                values[name] = convert(values[name])
        config = cls(**values)
        config.validate()
        return config

    @classmethod
    def from_env(cls, environ: Mapping[str, str], prefix: str = "COPILOT_") -> CopilotConfig:
        """Read ``<prefix>MAX_STEPS`` style variables; keys are lower-cased."""
        data = {
            key[len(prefix):].lower(): _parse_scalar(value)
            for key, value in environ.items()
            if key.startswith(prefix)
        }
        return cls.from_dict(data)

    def with_overrides(self, **changes: Any) -> CopilotConfig:
        """Copy with the given fields replaced, then validate."""
        updated = dataclasses.replace(self, **changes)
        updated.validate()
        return updated

    def validate(self) -> None:
        """Raise ``ValueError`` on any setting that would make a run meaningless."""
        if self.planner not in PLANNERS:
            raise ValueError(f"planner must be one of {PLANNERS}: {self.planner!r}")
        if not isinstance(self.budget, BudgetLimits) or not isinstance(self.retry, RetryPolicy):
            raise ValueError("budget must be BudgetLimits and retry must be RetryPolicy")
        positive = {
            "max_steps": self.max_steps,
            "max_rejections": self.max_rejections,
            "approval_timeout_s": self.approval_timeout_s,
            "retrieval_top_k": self.retrieval_top_k,
            "budget.max_tool_calls": self.budget.max_tool_calls,
            "budget.max_cost": self.budget.max_cost,
        }
        for name, value in positive.items():
            if not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be a positive number: {value!r}")
        if not self.allowed_tools:
            raise ValueError("allowed_tools must not be empty")

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe view: nested budget/retry dicts, sorted tools, string path."""
        data = dataclasses.asdict(self)
        data["allowed_tools"] = sorted(self.allowed_tools)
        data["runbook_dir"] = str(self.runbook_dir)
        return data


def _nested(record_type: type, data: Mapping[str, Any], key: str, flat: Mapping[str, str]) -> Any:
    """Build ``data[key]`` as a record, overlaying any flat aliases present."""
    raw = data.get(key, {})
    if isinstance(raw, record_type):
        raw = dataclasses.asdict(raw)
    if not isinstance(raw, Mapping):
        raise ValueError(f"{key} must be a mapping: {raw!r}")
    values = dict(raw)
    values.update({flat[k]: data[k] for k in flat if k in data})
    unknown = sorted(str(k) for k in set(values) - {f.name for f in fields(record_type)})
    if unknown:
        raise ValueError(f"unknown {key} keys: {', '.join(unknown)}")
    return record_type(**values)


def _tool_set(value: Any) -> frozenset[str]:
    """Accept a comma-separated string or any iterable of tool names."""
    names = value.split(",") if isinstance(value, str) else value
    try:
        return frozenset(str(n).strip() for n in names if str(n).strip())
    except TypeError as exc:
        raise ValueError(f"allowed_tools must be a list or comma string: {value!r}") from exc


def _parse_scalar(text: str) -> int | float | str:
    """Environment values: int if possible, else float, else the raw string."""
    for convert in (int, float):
        try:
            return convert(text)
        except ValueError:
            pass
    return text
