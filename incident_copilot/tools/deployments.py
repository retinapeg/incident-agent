"""Simulated deployment store and the ``get_deployment`` read tool.

One record per service: the running version, the version before it, the
replica count and when it was deployed. ``rollback`` swaps the two versions
so a second rollback returns to where the service started.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from incident_copilot.core.errors import ToolError
from incident_copilot.core.models import ActionEffect, SupportLevel, ToolSpec
from incident_copilot.tools.registry import ToolHandler

GET_DEPLOYMENT_SPEC = ToolSpec(
    name="get_deployment",
    description="Read the running version, previous version and replica count of a service",
    effect=ActionEffect.READ, min_level=SupportLevel.L1,
    required_args=("service",),
    cost=0.001, latency_ms=90,
)


@dataclass
class Deployment:
    """What is currently running for one service."""

    service: str
    version: str
    previous_version: str
    replicas: int
    deployed_at: str


class DeploymentStore:
    """In-memory deployment records keyed by service."""

    def __init__(self) -> None:
        self._deployments: dict[str, Deployment] = {}

    def seed(
        self,
        service: str,
        version: str,
        previous_version: str | None,
        replicas: int,
        deployed_at: str,
    ) -> None:
        """Create or replace the record of ``service``."""
        self._deployments[service] = Deployment(
            service, str(version), str(previous_version or ""), int(replicas), str(deployed_at)
        )

    def get(self, service: str) -> dict[str, Any]:
        """A copy of the record of ``service`` as a plain dict."""
        return asdict(self._find(service))

    def rollback(self, service: str) -> str:
        """Swap the running and previous versions; return the new running version."""
        deployment = self._find(service)
        if not deployment.previous_version:
            raise ToolError(f"no previous version to roll back to for {service}")
        deployment.version, deployment.previous_version = (
            deployment.previous_version,
            deployment.version,
        )
        return deployment.version

    def set_replicas(self, service: str, replicas: int) -> None:
        """Change the replica count of ``service``."""
        if isinstance(replicas, bool) or not isinstance(replicas, int) or replicas < 1:
            raise ToolError("replicas must be an integer >= 1")
        self._find(service).replicas = replicas

    def _find(self, service: str) -> Deployment:
        try:
            return self._deployments[service]
        except KeyError:
            raise ToolError(f"no deployment for {service}") from None


def make_get_deployment_tool(store: DeploymentStore) -> tuple[ToolSpec, ToolHandler]:
    """Pair ``GET_DEPLOYMENT_SPEC`` with a handler bound to ``store``."""
    return GET_DEPLOYMENT_SPEC, store.get
