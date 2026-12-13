"""Local web server for the lab page, so every Step press runs the real loop.

    python3 -m uvicorn incident_copilot.server:app --port 8000

then open http://localhost:8000. The lab uses only packaged simulation fixtures
and deterministic planners. HTTP clients cannot initiate model inference.

The ``/api/sim`` routes drive the payments operations simulation (``incident_copilot.sim``):
the telemetry advances on a simulation clock, and the chat routes run the conversational
controller over the same tools, gate, approvals and audit trail.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictBool

from incident_copilot import factory
from incident_copilot.evals.loader import ALL_SUITES, list_case_paths, load_suite
from incident_copilot.evals.runner import run_suite, summarise_by_suite
from incident_copilot.live import LiveEngine
from incident_copilot.ops.config import RULES_PLANNER, SCRIPTED_PLANNER
from incident_copilot.sim.chat import APPROVERS, OperationsChat
from incident_copilot.sim.model import (
    DEFAULT_SPEEDS,
    LEDGER,
    MAX_TICKS_PER_ADVANCE,
    PAYMENTS,
    SLO_BACKLOG,
    SLO_ERROR_RATE,
    SLO_P99_MS,
    PaymentsSim,
)

LAB_PAGE = Path(__file__).resolve().parent.parent / "lab" / "index.html"
CASE_IDS = frozenset(path.stem for path in list_case_paths())
SIM_ROLES = ("l1_analyst", "l2_engineer", "l3_sre")


class LabRequest(BaseModel, extra="forbid"):
    """Reject unexpected fields, including client-supplied policy overrides."""


class StartRequest(LabRequest):
    case: str
    role: str | None = None
    planner: str | None = None
    model: str | None = None


class StepRequest(LabRequest):
    session: str = Field(max_length=64)


app = FastAPI(title="Incident copilot lab")
engine = LiveEngine()


@app.get("/")
def page() -> FileResponse:
    return FileResponse(LAB_PAGE)


EVALS_PAGE = LAB_PAGE.parent / "evals.html"


@app.get("/evals")
def evals_page() -> FileResponse:
    """Static evaluation report, with no live inference."""
    return FileResponse(EVALS_PAGE)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "llm": False, "models": [], "default_model": None}


@app.get("/api/cases")
def cases() -> list[dict[str, str]]:
    """Expose safe fixture labels for the lab, without tickets or expected outcomes."""
    return [
        {
            "id": case.case_id, "title": case.title, "suite": case.suite,
            "who": f"{case.principal.user_id} ({case.principal.role.value})",
            "planner": case.planner.get("type", RULES_PLANNER),
        }
        for case in load_suite()
    ]


@app.post("/api/start")
def start(request: StartRequest) -> dict[str, Any]:
    if request.case not in CASE_IDS:
        raise HTTPException(404, "Unknown simulation case")
    if request.planner not in (None, RULES_PLANNER, SCRIPTED_PLANNER) or request.model is not None:
        raise HTTPException(400, "The lab only supports deterministic simulation planners")
    try:
        return engine.start(request.case, request.role, request.planner)
    except KeyError as exc:
        raise HTTPException(404, f"unknown case: {request.case}") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/step")
def step(request: StepRequest) -> dict[str, Any]:
    try:
        return engine.step(request.session)
    except KeyError as exc:
        raise HTTPException(404, "session expired: press Reset") from exc


@app.get("/api/calls")
def calls() -> FileResponse:
    """Serve the released study totals. Never open a private historical log here."""
    return FileResponse(LAB_PAGE.parent.parent / "evaluation" / "summary.json")


@app.get("/api/evals")
def evals() -> list[dict[str, Any]]:
    """The scoreboard over every case with each case's own planner (no model calls)."""
    outcomes = run_suite(load_suite(ALL_SUITES), factory.run_case)
    return [asdict(summary) for summary in summarise_by_suite(outcomes)]


# ---------------------------------------------------------------- payments simulation

SIM_SERIES = (
    (PAYMENTS, "error_rate"), (PAYMENTS, "p99_latency_ms"), (PAYMENTS, "settlement_backlog"),
    (LEDGER, "cpu_utilisation"), (PAYMENTS, "retry_queue"), (PAYMENTS, "tps"),
    (PAYMENTS, "retry_concurrency"), (LEDGER, "replicas"),
)


class SimService:
    """One simulation and one conversation, advanced from the wall clock on every request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset(role="l2_engineer")

    def reset(self, role: str | None = None, seed: int | None = None) -> dict[str, Any]:
        with self._lock:
            if role is None:
                role = self.chat.principal.role.value
            if role not in SIM_ROLES:
                raise HTTPException(400, "Expected an L1, L2 or L3 simulation role")
            self.sim = PaymentsSim()
            if seed is not None:
                self.sim.reset(seed)
            self.chat = OperationsChat(self.sim, role=role)
            self.last_wall = time.monotonic()
            self.carry = 0.0
            return self.view()

    def sync(self) -> None:
        now = time.monotonic()
        elapsed = (now - self.last_wall) * self.sim.speed + self.carry
        self.last_wall = now
        ticks = int(elapsed)
        self.carry = elapsed - ticks
        if ticks and not self.sim.paused:
            self.sim.advance(ticks)
        self.chat.poll()

    def view(self) -> dict[str, Any]:
        s = self.sim.state
        series = {f"{service}/{metric}": [[round(t), v] for t, v in self.sim.series(service, metric, 240)]
                  for service, metric in SIM_SERIES}
        return {
            "session_id": self.chat.session_id,
            "sim": {
                "time": round(s.sim_time), "paused": self.sim.paused, "speed": self.sim.speed,
                "speeds": list(DEFAULT_SPEEDS), "fault_active": s.background_load > 0,
                "fault_since": s.fault_since, "health": self.sim.health(),
                "snapshot": self.sim.snapshot(), "series": series,
                "slo": {"error_rate": SLO_ERROR_RATE, "p99_latency_ms": SLO_P99_MS, "settlement_backlog": SLO_BACKLOG},
                "events": self.sim.events[-12:], "interventions": list(self.sim.interventions),
                "logs": sorted(self.sim.logs[PAYMENTS] + self.sim.logs[LEDGER])[-8:],
            },
            "chat": self.chat.state(),
            "approvers": {name: p.role.value for name, p in APPROVERS.items()},
            "llm": False,
        }

    def with_sync(self, fn) -> dict[str, Any]:
        with self._lock:
            self.sync()
            fn()
            return self.view()


simulation = SimService()


class SimControl(LabRequest):
    action: str
    value: float | None = None
    role: str | None = None
    mode: str | None = None
    seed: int | None = None


class ChatSay(LabRequest):
    text: str = Field(max_length=500)


class ChatDecision(LabRequest):
    request_id: str = Field(min_length=1, max_length=64)
    approver: str = Field(min_length=1, max_length=64)
    approve: StrictBool
    note: str = Field(default="", max_length=500)


class ChatRole(LabRequest):
    role: str


@app.get("/api/sim")
def sim_state() -> dict[str, Any]:
    return simulation.with_sync(lambda: None)


@app.post("/api/sim/control")
def sim_control(control: SimControl) -> dict[str, Any]:
    action = control.action
    if control.mode not in (None, "offline"):
        raise HTTPException(400, "The simulation only supports offline mode")
    if action == "reset":
        return simulation.reset(control.role, control.seed)
    if action == "mode":
        return simulation.with_sync(lambda: None)

    def apply() -> None:
        sim = simulation.sim
        if action == "pause":
            sim.paused = True
        elif action == "resume":
            sim.paused = False
            simulation.last_wall = time.monotonic()
        elif action == "speed":
            if control.value not in DEFAULT_SPEEDS:
                raise HTTPException(400, f"speed must be one of {DEFAULT_SPEEDS}")
            sim.speed = float(control.value)
        elif action == "inject":
            sim.inject_reporting_job()
        elif action == "clear":
            sim.clear_reporting_job()
        elif action == "advance":
            seconds = 60 if control.value is None else control.value
            if not math.isfinite(seconds) or not 1 <= seconds <= MAX_TICKS_PER_ADVANCE or int(seconds) != seconds:
                raise HTTPException(400, f"Use 1 to {MAX_TICKS_PER_ADVANCE} whole simulated seconds")
            sim.advance(seconds)
            simulation.chat.poll()
        else:
            raise HTTPException(400, f"unknown action {action!r}")

    return simulation.with_sync(apply)


@app.post("/api/chat")
def chat_say(say: ChatSay) -> dict[str, Any]:
    if not say.text.strip():
        raise HTTPException(400, "say something")
    return simulation.with_sync(lambda: simulation.chat.say(say.text))


@app.post("/api/chat/decide")
def chat_decide(decision: ChatDecision) -> dict[str, Any]:
    def apply() -> None:
        result = simulation.chat.decide(
            decision.approver, decision.approve, decision.note, request_id=decision.request_id
        )
        if not result["ok"]:
            raise HTTPException(409, result["reason"])

    return simulation.with_sync(apply)


@app.post("/api/chat/role")
def chat_role(role: ChatRole) -> dict[str, Any]:
    if role.role not in SIM_ROLES:
        raise HTTPException(400, "role must be l1_analyst, l2_engineer or l3_sre")
    return simulation.with_sync(lambda: simulation.chat.set_role(role.role))


@app.get("/api/chat/eval")
def chat_eval() -> dict[str, Any]:
    with simulation._lock:
        simulation.sync()
        return simulation.chat.evaluation()


@app.get("/api/chat/audit")
def chat_audit(session_id: str | None = None) -> list[dict[str, Any]]:
    """Return the full redacted session so a reader can verify from the genesis hash."""
    with simulation._lock:
        if session_id is not None and session_id != simulation.chat.session_id:
            raise HTTPException(409, "The simulation was reset. Refresh before saving its audit.")
        return simulation.chat.audit.to_dicts()
