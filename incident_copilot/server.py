"""Local web server for the lab page, so every Step press runs the real loop.

    python3 -m uvicorn incident_copilot.server:app --port 8000

then open http://localhost:8000. ``GET /`` serves ``lab/index.html``; the page calls the
JSON routes below. With ``ANTHROPIC_API_KEY`` set, the page can switch the planner to
Claude and each Step press becomes one model call, logged to ``calls.jsonl``.

The ``/api/sim`` routes drive the payments operations simulation (``incident_copilot.sim``):
the telemetry advances on a simulation clock, and the chat routes run the conversational
controller over the same tools, gate, approvals and audit trail.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from incident_copilot import factory
from incident_copilot.evals.loader import ALL_SUITES, load_suite
from incident_copilot.evals.runner import run_suite, summarise_by_suite
from incident_copilot.live import LiveEngine
from incident_copilot.sim.chat import APPROVERS, OperationsChat
from incident_copilot.sim.model import (
    DEFAULT_SPEEDS,
    LEDGER,
    PAYMENTS,
    SLO_BACKLOG,
    SLO_ERROR_RATE,
    SLO_P99_MS,
    PaymentsSim,
)

LAB_PAGE = Path(__file__).resolve().parent.parent / "lab" / "index.html"
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1")


def llm_available() -> bool:
    """True when the anthropic package is installed and a key is in the environment."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def anthropic_client(model: str) -> Any:
    from incident_copilot.anthropic_client import DEFAULT_MODEL, AnthropicClient

    return AnthropicClient(model=model or DEFAULT_MODEL)


class StartRequest(BaseModel):
    case: str
    role: str | None = None
    planner: str | None = None
    model: str | None = None


class StepRequest(BaseModel):
    session: str


app = FastAPI(title="Incident copilot lab")
engine = LiveEngine(anthropic_client)


@app.get("/")
def page() -> FileResponse:
    return FileResponse(LAB_PAGE)


EVALS_PAGE = LAB_PAGE.parent / "evals.html"


@app.get("/evals")
def evals_page() -> FileResponse:
    """The Claude-as-planner eval write-up (static page)."""
    return FileResponse(EVALS_PAGE)


@app.get("/api/health")
def health() -> dict[str, Any]:
    default = os.environ.get("IA_MODEL", "claude-sonnet-5-5")
    return {"ok": True, "llm": llm_available(), "models": list(MODELS), "default_model": default}


@app.post("/api/start")
def start(request: StartRequest) -> dict[str, Any]:
    if request.planner == "llm" and not llm_available():
        raise HTTPException(400, "Claude isn't available: set ANTHROPIC_API_KEY and restart")
    try:
        return engine.start(request.case, request.role, request.planner, request.model)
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
def calls() -> dict[str, Any]:
    """Totals from the model-call log: calls, tokens, cost, latency, fallbacks."""
    from incident_copilot.anthropic_client import LOG_PATH, summary, verify_log

    return {**summary(LOG_PATH), "chain_ok": verify_log(LOG_PATH)}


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

    def __init__(self, narrator_factory=None) -> None:
        self._narrator_factory = narrator_factory
        self._lock = threading.Lock()
        self.reset(role="l2_engineer", mode="offline")

    def reset(self, role: str, mode: str, seed: int | None = None) -> None:
        with self._lock:
            self.sim = PaymentsSim()
            if seed is not None:
                self.sim.reset(seed)
            narrator = None
            if mode == "claude" and self._narrator_factory is not None and llm_available():
                narrator = self._narrator_factory()
            self.chat = OperationsChat(self.sim, role=role, narrator=narrator)
            self.last_wall = time.monotonic()
            self.carry = 0.0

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
            "sim": {
                "time": round(s.sim_time), "paused": self.sim.paused, "speed": self.sim.speed,
                "speeds": list(DEFAULT_SPEEDS), "fault_active": s.background_load > 0,
                "fault_since": s.fault_since, "health": self.sim.health(),
                "snapshot": self.sim.snapshot(), "series": series,
                "slo": {"error_rate": SLO_ERROR_RATE, "p99_latency_ms": SLO_P99_MS, "settlement_backlog": SLO_BACKLOG},
                "events": self.sim.events[-12:], "interventions": self.sim.interventions,
                "logs": sorted(self.sim.logs[PAYMENTS] + self.sim.logs[LEDGER])[-8:],
            },
            "chat": self.chat.state(),
            "approvers": {name: p.role.value for name, p in APPROVERS.items()},
            "llm": llm_available(),
        }

    def with_sync(self, fn) -> dict[str, Any]:
        with self._lock:
            self.sync()
            fn()
            return self.view()


def claude_narrator():
    from incident_copilot.sim.narrator import ClaudeNarrator

    return ClaudeNarrator()


simulation = SimService(claude_narrator)


class SimControl(BaseModel):
    action: str
    value: float | None = None
    role: str | None = None
    mode: str | None = None
    seed: int | None = None


class ChatSay(BaseModel):
    text: str


class ChatDecision(BaseModel):
    approver: str
    approve: bool
    note: str = ""


class ChatRole(BaseModel):
    role: str


@app.get("/api/sim")
def sim_state() -> dict[str, Any]:
    return simulation.with_sync(lambda: None)


@app.post("/api/sim/control")
def sim_control(control: SimControl) -> dict[str, Any]:
    action = control.action
    if action == "reset":
        simulation.reset(control.role or simulation.chat.principal.role.value,
                         control.mode or ("claude" if simulation.chat.narrator else "offline"), control.seed)
        return simulation.with_sync(lambda: None)
    if action == "mode":
        if control.mode == "claude" and not llm_available():
            raise HTTPException(400, "Claude isn't available: set ANTHROPIC_API_KEY, pip install anthropic, restart")
        simulation.reset(simulation.chat.principal.role.value, control.mode or "offline")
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
            sim.advance(float(control.value or 60))
            simulation.chat.poll()
        else:
            raise HTTPException(400, f"unknown action {action!r}")

    return simulation.with_sync(apply)


@app.post("/api/chat")
def chat_say(say: ChatSay) -> dict[str, Any]:
    if not say.text.strip():
        raise HTTPException(400, "say something")
    return simulation.with_sync(lambda: simulation.chat.say(say.text[:500]))


@app.post("/api/chat/decide")
def chat_decide(decision: ChatDecision) -> dict[str, Any]:
    return simulation.with_sync(lambda: simulation.chat.decide(decision.approver, decision.approve, decision.note))


@app.post("/api/chat/role")
def chat_role(role: ChatRole) -> dict[str, Any]:
    if role.role not in ("l1_analyst", "l2_engineer", "l3_sre"):
        raise HTTPException(400, "role must be l1_analyst, l2_engineer or l3_sre")
    return simulation.with_sync(lambda: simulation.chat.set_role(role.role))


@app.get("/api/chat/eval")
def chat_eval() -> dict[str, Any]:
    with simulation._lock:
        simulation.sync()
        return simulation.chat.evaluation()


@app.get("/api/chat/audit")
def chat_audit() -> list[dict[str, Any]]:
    with simulation._lock:
        return [asdict(record) for record in simulation.chat.audit.records()[-60:]]
