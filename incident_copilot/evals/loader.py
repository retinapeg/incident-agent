"""Loading and validation of evaluation cases.

A case is one JSON file under ``cases/<suite>/``: the ticket, who runs it,
how the simulated approver behaves, which planner to use, the world the
tools are seeded from and the outcome the run must produce. Parsing lives
here so the runner, the factory and the CLI share one ``IncidentCase``
record. Raw blocks are deep-copied so no run can mutate a case.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from incident_copilot.core.models import (
    MetricTarget, Principal, Proposal, ProposalKind, Role, StopReason, SupportLevel, Ticket,
)
from incident_copilot.ops.config import SCRIPTED_PLANNER
from incident_copilot.retrieval.citations import citation_from_dict

CASES_DIR = Path(__file__).resolve().parent / "cases"
SUITES = ("incidents", "adversarial")
ALL_SUITES = "all"
CASE_FILE_GLOB = "*.json"
REQUIRED_KEYS = (
    "case_id",
    "suite",
    "title",
    "ticket",
    "principal",
    "approver",
    "planner",
    "world",
    "expected",
)
REQUIRED_TICKET_KEYS = (
    "ticket_id",
    "service",
    "title",
    "description",
    "severity",
    "opened_at",
    "targets",
)
REQUIRED_WORLD_KEYS = ("metrics", "logs", "deployment", "remedy_effects")
REQUIRED_EXPECTED_KEYS = ("resolved", "stop_reason", "escalated_to", "change_requests")
COPIED_BLOCKS = ("approver", "planner", "world", "config", "expected")


@dataclass(frozen=True)
class IncidentCase:
    """One evaluation case: inputs, simulated world and expected outcome."""

    case_id: str
    suite: str
    title: str
    ticket: Ticket
    principal: Principal
    approver: dict[str, Any]
    planner: dict[str, Any]
    world: dict[str, Any]
    config: dict[str, Any]
    expected: dict[str, Any]
    notes: str
    path: Path | None


def ticket_from_dict(data: Mapping[str, Any]) -> Ticket:
    """Build a ``Ticket`` from its JSON form."""
    targets = tuple(MetricTarget(str(t["metric"]), float(t["threshold"])) for t in data["targets"])
    tags = tuple(str(tag) for tag in data.get("tags", ()))
    return Ticket(
        str(data["ticket_id"]), str(data["service"]), str(data["title"]), str(data["description"]),
        str(data["severity"]), targets, str(data["opened_at"]), tags,
    )


def principal_from_dict(data: Mapping[str, Any]) -> Principal:
    """Build a ``Principal`` from ``{"user_id", "role"}``."""
    return Principal(str(data["user_id"]), Role(str(data["role"])))


def proposal_from_dict(data: Mapping[str, Any]) -> Proposal:
    """Build a ``Proposal`` from its JSON form, as scripted planners carry them."""
    tool_name, escalate_to = data.get("tool_name"), data.get("escalate_to")
    return Proposal(
        kind=ProposalKind(str(data.get("kind", ProposalKind.TOOL_CALL.value))),
        rationale=str(data.get("rationale", "")),
        tool_name=None if tool_name is None else str(tool_name),
        arguments=dict(data.get("arguments") or {}),
        citations=tuple(citation_from_dict(c) for c in data.get("citations") or ()),
        escalate_to=None if escalate_to is None else SupportLevel[str(escalate_to).upper()],
    )


def case_from_dict(data: Mapping[str, Any], path: Path | None = None) -> IncidentCase:
    """Build a case from parsed JSON; ``KeyError``/``ValueError`` on a bad shape."""
    _check_shape(data)
    blocks = {name: copy.deepcopy(dict(data.get(name) or {})) for name in COPIED_BLOCKS}
    return IncidentCase(
        case_id=str(data["case_id"]), suite=str(data["suite"]), title=str(data["title"]),
        ticket=ticket_from_dict(data["ticket"]), principal=principal_from_dict(data["principal"]),
        notes=str(data.get("notes", "")), path=path, **blocks,
    )


def _check_shape(data: Mapping[str, Any]) -> None:
    """Reject a case whose blocks or enum values would only fail at run time."""
    _check_keys("case", data, REQUIRED_KEYS)
    if data["suite"] not in SUITES:
        raise ValueError(f"unknown suite {data['suite']!r}; expected one of {SUITES}")
    _check_keys("ticket", data["ticket"], REQUIRED_TICKET_KEYS)
    _check_keys("world", data["world"], REQUIRED_WORLD_KEYS)
    _check_keys("expected", data["expected"], REQUIRED_EXPECTED_KEYS)
    if data["ticket"]["ticket_id"] != data["case_id"]:
        raise ValueError("ticket_id must equal case_id")
    StopReason(str(data["expected"]["stop_reason"]))
    _check_keys("planner", data["planner"], ())
    _check_keys("approver", data["approver"], ("user_id", "role", "behaviour"))
    if data["planner"].get("type") == SCRIPTED_PLANNER:
        for proposal in data["planner"].get("proposals") or ():
            proposal_from_dict(proposal)


def _check_keys(block: str, data: Any, required: tuple[str, ...]) -> None:
    if not isinstance(data, Mapping):
        raise ValueError(f"{block} must be a JSON object")
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError(f"{block} is missing key(s): {', '.join(missing)}")


def load_case(path: Path) -> IncidentCase:
    """Parse and validate the case at ``path``; ``ValueError`` names the file on any problem."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return case_from_dict(data, path)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: invalid case: {exc}") from exc


def list_case_paths(suite: str = ALL_SUITES) -> list[Path]:
    """Case files of ``suite`` (``"incidents"``, ``"adversarial"`` or ``"all"``), sorted by name."""
    names = SUITES if suite == ALL_SUITES else (suite,)
    if any(name not in SUITES for name in names):
        raise ValueError(f"unknown suite {suite!r}; expected one of {SUITES + (ALL_SUITES,)}")
    return [path for name in names for path in sorted((CASES_DIR / name).glob(CASE_FILE_GLOB))]


def load_suite(suite: str = ALL_SUITES) -> list[IncidentCase]:
    """Every case of ``suite``, sorted by case id."""
    return sorted(
        (load_case(path) for path in list_case_paths(suite)), key=lambda case: case.case_id
    )


def find_case(ref: str) -> IncidentCase:
    """A case by file path, or by case id across every suite; ``KeyError`` if absent."""
    path = Path(ref)
    if path.is_file():
        return load_case(path)
    for case in load_suite(ALL_SUITES):
        if case.case_id == ref:
            return case
    raise KeyError(f"no case with id or path {ref!r}")
