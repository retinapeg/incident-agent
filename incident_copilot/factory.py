"""Composition root: assembles one incident loop over one simulated world.

Every run gets its own clock, budget, registry, audit trail and world, built
from an ``IncidentCase`` and a ``CopilotConfig``. Nothing here is cached or
shared, so two runs can never observe each other's state. The builders are
public so tests and the CLI can swap a planner or an approver while keeping
the rest of the wiring exactly as production would have it.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Collection, Mapping

from incident_copilot.core.catalog import service_policy
from incident_copilot.core.loop import IncidentLoop
from incident_copilot.core.models import RunResult
from incident_copilot.core.planner import (
    LLMClient,
    LLMPlanner,
    Planner,
    RulePlanner,
    ScriptedPlanner,
)
from incident_copilot.core.policy import RiskGate
from incident_copilot.core.validation import ProposalValidator
from incident_copilot.evals.loader import IncidentCase, principal_from_dict, proposal_from_dict
from incident_copilot.governance.approvals import ApprovalService, Approver, ScriptedApprover
from incident_copilot.governance.audit import AuditTrail
from incident_copilot.governance.rbac import RoleRegistry
from incident_copilot.governance.redaction import Redactor
from incident_copilot.ops.budget import Budget
from incident_copilot.ops.clock import Clock, SimulatedClock
from incident_copilot.ops.config import (
    DEFAULT_ALLOWED_TOOLS,
    LLM_PLANNER,
    PLANNERS,
    RULES_PLANNER,
    SCRIPTED_PLANNER,
    CopilotConfig,
)
from incident_copilot.retrieval.chunking import Chunk, load_directory, load_text
from incident_copilot.retrieval.index import BM25Index
from incident_copilot.tools.change_requests import ChangeRequestService
from incident_copilot.tools.deployments import DeploymentStore, make_get_deployment_tool
from incident_copilot.tools.logs import LogStore, make_get_logs_tool
from incident_copilot.tools.metrics import MetricStore, make_get_metrics_tool
from incident_copilot.tools.registry import FlakyWrapper, ToolHandler, ToolRegistry
from incident_copilot.tools.remediation import RemediationService, make_remediation_tools
from incident_copilot.tools.runbooks import RunbookLibrary, make_search_runbooks_tool



def build_config(overrides: Mapping[str, Any] | None = None) -> CopilotConfig:
    """A validated config: the defaults overlaid with ``overrides`` (a case's config block)."""
    return CopilotConfig.from_dict(dict(overrides or {}))


@dataclass(frozen=True)
class World:
    """The simulated operational world one run reads from and acts on."""

    clock: Clock
    metrics: MetricStore
    logs: LogStore
    deployments: DeploymentStore
    remediation: RemediationService
    change_requests: ChangeRequestService
    index: BM25Index
    library: RunbookLibrary
    ticket_service: str


def build_world(
    spec: Mapping[str, Any], ticket_service: str, clock: Clock, config: CopilotConfig
) -> World:
    """Seed the stores, remedies and runbook index from a case's ``world`` block."""
    metrics = MetricStore(clock)
    for metric, values in dict(spec.get("metrics") or {}).items():
        metrics.seed_metric(
            ticket_service, str(metric), float(values["current"]), float(values["baseline"])
        )
    logs = LogStore()
    logs.seed(ticket_service, spec.get("logs") or ())
    deployments = DeploymentStore()
    _seed_deployment(deployments, ticket_service, spec.get("deployment") or {})
    index = BM25Index()
    index.add(_load_chunks(spec, config))
    return World(
        ticket_service=ticket_service,
        clock=clock,
        metrics=metrics,
        logs=logs,
        deployments=deployments,
        remediation=RemediationService(
            metrics, deployments, dict(spec.get("remedy_effects") or {}), clock
        ),
        change_requests=ChangeRequestService(clock),
        index=index,
        library=RunbookLibrary(index, default_top_k=config.retrieval_top_k),
    )


def _seed_deployment(store: DeploymentStore, service: str, deployment: Mapping[str, Any]) -> None:
    """Record the running deployment of ``service`` when the case describes one."""
    if not deployment:
        return
    store.seed(
        service,
        str(deployment["version"]),
        deployment.get("previous_version"),
        int(deployment["replicas"]),
        str(deployment.get("deployed_at", "")),
    )


def _load_chunks(spec: Mapping[str, Any], config: CopilotConfig) -> list[Chunk]:
    """The shipped runbooks and catalog plus any extra runbooks the case carries."""
    chunks = load_directory(config.runbook_dir)
    for extra in spec.get("extra_runbooks") or ():
        chunks.extend(load_text(str(extra["filename"]), str(extra["text"])))
    return chunks


def build_registry(world: World, flaky: Mapping[str, int]) -> ToolRegistry:
    """Register all nine tools over ``world``; handlers named in ``flaky`` fail that often first."""
    registry = ToolRegistry(case_service=world.ticket_service)
    policy = service_policy(world.ticket_service)
    pairs: list[tuple[Any, ToolHandler]] = [
        make_search_runbooks_tool(world.library),
        make_get_metrics_tool(world.metrics),
        make_get_logs_tool(world.logs),
        make_get_deployment_tool(world.deployments),
        *make_remediation_tools(world.remediation),
    ]
    for spec, handler in pairs:
        # The risk gate and approval service both use this same, case-bound spec.
        if spec.is_remedy and policy is not None:
            spec = replace(spec, min_level=max(spec.min_level, policy.min_level))
        if spec.name in flaky:
            handler = FlakyWrapper(handler, int(flaky[spec.name]))
        registry.register(spec, handler)
    return registry


def build_planner(
    spec: Mapping[str, Any],
    llm_client: LLMClient | None = None,
    tool_names: Collection[str] = DEFAULT_ALLOWED_TOOLS,
) -> Planner:
    """The planner a ``planner`` block asks for; ``ValueError`` for an unknown type."""
    kind = str(spec.get("type", RULES_PLANNER))
    if kind == RULES_PLANNER:
        return RulePlanner(tool_names)
    if kind == SCRIPTED_PLANNER:
        return ScriptedPlanner([proposal_from_dict(p) for p in spec.get("proposals") or ()])
    if kind == LLM_PLANNER:
        if llm_client is None:
            raise ValueError("planner type 'llm' needs an LLM client")
        return LLMPlanner(llm_client, tool_names)
    raise ValueError(f"unknown planner type {kind!r}; expected one of {PLANNERS}")


def build_approver(spec: Mapping[str, Any], clock: Clock) -> ScriptedApprover:
    """A simulated approver from a case's ``approver`` block."""
    return ScriptedApprover(
        principal_from_dict(spec), str(spec["behaviour"]), float(spec.get("delay_s", 0)), clock
    )


def build_loop(
    case: IncidentCase,
    config: CopilotConfig,
    *,
    planner: Planner | None = None,
    approver: Approver | None = None,
    llm_client: LLMClient | None = None,
) -> tuple[IncidentLoop, World]:
    """Wire a fresh loop and world for ``case``; the world is returned for inspection."""
    clock = SimulatedClock()
    world = build_world(case.world, case.ticket.service, clock, config)
    registry = build_registry(world, dict(case.world.get("flaky_tools") or {}))
    rbac = RoleRegistry()
    if planner is None:
        planner_spec = {"type": config.planner, **case.planner}
        planner = build_planner(planner_spec, llm_client, config.allowed_tools)
    if approver is None:
        approver = build_approver(case.approver, clock)
    loop = IncidentLoop(
        planner=planner,
        registry=registry,
        validator=ProposalValidator(registry, config.allowed_tools, case_service=world.ticket_service),
        gate=RiskGate(rbac),
        approvals=ApprovalService(clock, rbac, registry, config.approval_timeout_s),
        approver=approver,
        change_requests=world.change_requests,
        audit=AuditTrail(clock, Redactor(), case.ticket.ticket_id),
        budget=Budget(config.budget),
        clock=clock,
        retry_policy=config.retry,
        max_steps=config.max_steps,
        max_rejections=config.max_rejections,
    )
    return loop, world


def run_case(case: IncidentCase, config_overrides: Mapping[str, Any] | None = None) -> RunResult:
    """Run ``case`` end to end on its own world and return the result."""
    config = build_config({**case.config, **(config_overrides or {})})
    loop, _ = build_loop(case, config)
    return loop.run(case.ticket, case.principal)
