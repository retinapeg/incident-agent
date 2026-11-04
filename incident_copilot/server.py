"""Local web server for the lab page, so every Step press runs the real loop.

    python3 -m uvicorn incident_copilot.server:app --port 8000

then open http://localhost:8000. ``GET /`` serves ``lab/index.html``; the page calls the
JSON routes below. With ``ANTHROPIC_API_KEY`` set, the page can switch the planner to
Claude and each Step press becomes one model call, logged to ``calls.jsonl``.
"""
from __future__ import annotations

import os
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
