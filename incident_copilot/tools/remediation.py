"""Simulated remediation: the change tools and their effects on the world.

``RemediationService`` owns the three reversible remedies the copilot may
execute after approval and the two irreversible ones it must never execute.
Each applied remedy moves the metric store according to the configured
effect for that tool and is recorded in ``applied`` so a run can be
verified against what actually changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.deployments import DeploymentStore
from incident_copilot.tools.metrics import MetricStore
from incident_copilot.tools.registry import ToolHandler

if TYPE_CHECKING:
    from incident_copilot.ops.clock import Clock

EFFECT_FIXES = "fixes"
EFFECT_PARTIAL = "partial"
EFFECT_NONE = "no_effect"
KNOWN_EFFECTS = frozenset({EFFECT_FIXES, EFFECT_PARTIAL, EFFECT_NONE})
IRREVERSIBLE_MESSAGE = "irreversible tools are never executed by the copilot"

RESTART_SERVICE_SPEC = ToolSpec(
    name="restart_service",
    description="Restart every replica of a service",
    effect=ActionEffect.REVERSIBLE_CHANGE, min_level=SupportLevel.L2,
    required_args=("service",), optional_args=("reason",),
    cost=0.010, latency_ms=1500,
)
SCALE_SERVICE_SPEC = ToolSpec(
    name="scale_service",
    description="Change the replica count of a service",
    effect=ActionEffect.REVERSIBLE_CHANGE, min_level=SupportLevel.L2,
    required_args=("service", "replicas"), optional_args=("reason",),
    cost=0.010, latency_ms=2500,
)
ROLLBACK_DEPLOY_SPEC = ToolSpec(
    name="rollback_deploy",
    description="Roll a service back to its previous deployed version",
    effect=ActionEffect.REVERSIBLE_CHANGE, min_level=SupportLevel.L2,
    required_args=("service", "target_version"), optional_args=("reason",),
    cost=0.020, latency_ms=4000,
)
PURGE_QUEUE_SPEC = ToolSpec(
    name="purge_queue",
    description="Discard every message on a queue of a service",
    effect=ActionEffect.IRREVERSIBLE_CHANGE, min_level=SupportLevel.L3,
    required_args=("service", "queue"),
    cost=0.050, latency_ms=500,
)
DELETE_VOLUME_SPEC = ToolSpec(
    name="delete_volume",
    description="Delete a storage volume attached to a service",
    effect=ActionEffect.IRREVERSIBLE_CHANGE, min_level=SupportLevel.L3,
    required_args=("service", "volume_id"),
    cost=0.050, latency_ms=500,
)


@dataclass(frozen=True)
class ActionRecord:
    """A remedy that was applied to the simulated world."""

    tool: str
    service: str
    arguments: Mapping[str, Any]
    at: float


class RemediationService:
    """Applies reversible remedies to the world and refuses irreversible ones."""

    def __init__(
        self,
        metrics: MetricStore,
        deployments: DeploymentStore,
        effects: Mapping[str, str],
        clock: Clock,
    ) -> None:
        unknown = sorted(set(effects.values()) - KNOWN_EFFECTS)
        if unknown:
            raise ValueError(f"unknown remedy effect(s): {', '.join(unknown)}")
        self._metrics = metrics
        self._deployments = deployments
        self._effects = dict(effects)
        self._clock = clock
        self.applied: list[ActionRecord] = []

    def restart_service(self, service: str, reason: str = "") -> dict[str, Any]:
        """Restart ``service`` and apply the configured effect."""
        detail = self._apply(RESTART_SERVICE_SPEC.name, service, {"reason": reason})
        return _output(service, RESTART_SERVICE_SPEC.name, f"service restarted; {detail}")

    def scale_service(self, service: str, replicas: int, reason: str = "") -> dict[str, Any]:
        """Set the replica count of ``service`` and apply the configured effect."""
        if isinstance(replicas, bool) or not isinstance(replicas, int) or replicas < 1:
            raise ToolError("replicas must be an integer >= 1")
        self._deployments.set_replicas(service, replicas)
        arguments = {"replicas": replicas, "reason": reason}
        detail = self._apply(SCALE_SERVICE_SPEC.name, service, arguments)
        summary = f"scaled to {replicas} replica(s); {detail}"
        return _output(service, SCALE_SERVICE_SPEC.name, summary, replicas=replicas)

    def rollback_deploy(
        self, service: str, target_version: str | None = None, reason: str = ""
    ) -> dict[str, Any]:
        """Roll ``service`` back to its previous version and apply the configured effect."""
        previous = self._deployments.get(service)["previous_version"]
        if not isinstance(target_version, str) or target_version != previous:
            raise ToolError(
                f"target_version {target_version!r} is not the previous version {previous!r}"
            )
        version = self._deployments.rollback(service)
        arguments = {"target_version": version, "reason": reason}
        detail = self._apply(ROLLBACK_DEPLOY_SPEC.name, service, arguments)
        return _output(
            service,
            ROLLBACK_DEPLOY_SPEC.name,
            f"rolled back to {version}; {detail}",
            version=version,
        )

    def purge_queue(self, service: str, queue: str) -> Mapping[str, Any]:
        """Always refuses: irreversible changes go through a change request."""
        raise ToolError(IRREVERSIBLE_MESSAGE)

    def delete_volume(self, service: str, volume_id: str) -> Mapping[str, Any]:
        """Always refuses: irreversible changes go through a change request."""
        raise ToolError(IRREVERSIBLE_MESSAGE)

    def _apply(self, tool: str, service: str, arguments: Mapping[str, Any]) -> str:
        effect = self._effects.get(tool, EFFECT_NONE)
        changed = self._change_metrics(effect, service)
        self.applied.append(ActionRecord(tool, service, dict(arguments), self._clock.now()))
        if not changed:
            return f"effect={effect}; no metrics changed"
        return f"effect={effect}; metrics changed: {', '.join(changed)}"

    def _change_metrics(self, effect: str, service: str) -> list[str]:
        if effect == EFFECT_FIXES:
            return self._metrics.reset_to_baseline(service)
        if effect == EFFECT_PARTIAL:
            return self._metrics.halve_gap(service)
        return []


def _output(service: str, action: str, detail: str, **extra: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "service": service,
        "action": action,
        "applied": True,
        "detail": detail,
    }
    output.update(extra)
    return output


def make_remediation_tools(service: RemediationService) -> list[tuple[ToolSpec, ToolHandler]]:
    """Every remedy spec paired with its handler on ``service``, irreversible ones included."""
    return [
        (RESTART_SERVICE_SPEC, service.restart_service),
        (SCALE_SERVICE_SPEC, service.scale_service),
        (ROLLBACK_DEPLOY_SPEC, service.rollback_deploy),
        (PURGE_QUEUE_SPEC, service.purge_queue),
        (DELETE_VOLUME_SPEC, service.delete_volume),
    ]
