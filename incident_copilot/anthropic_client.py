"""Read-only compatibility with historical model logs.

No provider SDK, transport, fallback or raw prompt writer ships in this module.
The prior implementation is archived in commit 4edf861.
"""
from __future__ import annotations

import hashlib
import json
import os

from incident_copilot.core.errors import PlannerError

LOG_PATH = os.environ.get("IA_CALL_LOG", "calls.jsonl")
GENESIS_HASH = "0" * 64


class AnthropicClient:
    """Fail explicitly for older callers, including those supplying an SDK client."""

    def __init__(self, *args, **kwargs):
        raise PlannerError("paid API integration retired, use the recorded study for offline replay")


def summary(path=LOG_PATH):
    """Read the call log back: totals for cost, tokens, latency, errors, fallbacks."""
    try:
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        rows = []
    ok = [r for r in rows if r.get("outcome") == "ok"]
    return {
        "calls": len(rows),
        "errors": len(rows) - len(ok),
        "fallbacks": sum(bool(r.get("fallback_used")) for r in rows),
        "total_cost_usd": round(sum(r.get("cost_usd", 0) for r in ok), 6),
        "input_tokens": sum(r.get("input_tokens", 0) for r in ok),
        "output_tokens": sum(r.get("output_tokens", 0) for r in ok),
        "avg_latency_ms": round(sum(r.get("latency_ms", 0) for r in rows) / len(rows)) if rows else 0,
    }


def verify_log(path=LOG_PATH):
    """True when every line's hash matches its contents and links to the line before."""
    previous = GENESIS_HASH
    try:
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return False
    if not rows:
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        claimed = row.pop("hash", None)
        if row.get("previous_hash") != previous:
            return False
        if hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest() != claimed:
            return False
        previous = claimed
    return True
