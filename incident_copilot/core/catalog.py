"""Trusted limits for the case simulator, independent of search results or ticket prose."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import cache
from math import isfinite
from typing import Any, Mapping

from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.ops.config import DEFAULT_RUNBOOK_DIR


@dataclass(frozen=True)
class ServicePolicy:
    min_level: SupportLevel
    scale_max_replicas: int
    rollback_allowed: bool


@cache
def _policies() -> dict[str, ServicePolicy]:
    policies: dict[str, ServicePolicy] = {}
    # Use the packaged CSV directly. A case's custom runbook directory,
    # extra documents and search scores never set permissions.
    with (DEFAULT_RUNBOOK_DIR / "service_catalog.csv").open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            service = row["service"]
            if not service or service in policies:
                raise ValueError(f"invalid or duplicate service in catalog: {service}")
            policies[service] = ServicePolicy(
                min_level=SupportLevel[row["restart_min_level"]],
                scale_max_replicas=int(row["scale_max_replicas"]),
                rollback_allowed=row["rollback_allowed"] == "true",
            )
    return policies


def service_policy(service: str) -> ServicePolicy | None:
    """The catalog restart level is the floor for all changes, including L3 services."""
    return _policies().get(service)


def finite_number(value: Any) -> bool:
    """Only real, finite JSON numbers are measurements or valid time windows."""
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def argument_problem(service: str, spec: ToolSpec, arguments: Mapping[str, Any]) -> str | None:
    """Check the scalar types and hard limits of the nine benchmark tools."""
    if arguments.get("service") != service:
        return "tool arguments do not match the case service"
    for key, value in arguments.items():
        if key in ("replicas", "limit", "top_k"):
            if type(value) is not int or value < 1:
                return f"{key} must be a positive integer"
        elif key == "window_s":
            if not finite_number(value) or value <= 0:
                return "window_s must be a finite positive number"
        elif not isinstance(value, str) or (key in spec.required_args and not value.strip()):
            return f"{key} must be text and required values cannot be empty"
    if spec.effect is ActionEffect.REVERSIBLE_CHANGE:
        policy = service_policy(service)
        if policy is None:
            return f"no trusted service policy for {service}"
        if spec.name == "rollback_deploy" and not policy.rollback_allowed:
            return f"rollback forbidden for {service}"
        if spec.name == "scale_service" and arguments.get("replicas", 0) > policy.scale_max_replicas:
            return f"{service} catalog maximum is {policy.scale_max_replicas} replicas"
    return None
