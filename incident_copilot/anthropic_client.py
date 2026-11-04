"""Claude as the planner's completion client (the ``LLMClient`` in ``core/planner.py``).

Design decisions (Leo, 4 Nov):

* Option D fallback. Try the main model; on an Anthropic API error try a cheaper, faster
  fallback; if that fails too, raise ``PlannerError`` so the loop stops as
  ``planner_failed``. It never guesses an action.
* Every call is logged to ``calls.jsonl``: model, tokens, cost, latency, the full prompt
  and the full reply. Each line carries the hash of the line before it, so a deleted or
  edited line shows up. The chain continues across runs.

Cost is priced live from the token counts in each reply. The Console's usage page is the
source of truth; reconcile the two totals once a day.
"""
import hashlib
import json
import os
import re
import time
import uuid

try:
    import anthropic
except ImportError:  # the rules and scripted planners, and the log readers, don't need it
    anthropic = None

from incident_copilot.core.errors import PlannerError

# $ per million tokens, from platform.claude.com/docs/en/about-claude/pricing (checked 4 Nov 2026)
PRICES = {
    "claude-fable-5-1":  {"in": 10.00, "out": 50.00},
    "claude-opus-5-5":   {"in": 4.00,  "out": 20.00},
    "claude-sonnet-5-5": {"in": 2.00,  "out": 10.00},
    "claude-haiku-5-5":  {"in": 0.10,  "out": 0.50},  # prompts under 100k tokens
}
DEFAULT_MODEL = os.environ.get("IA_MODEL", "claude-sonnet-5-5")
FALLBACK_MODEL = "claude-haiku-5-5"
# Room for the model's thinking as well as its JSON reply; thinking tokens are billed.
DEFAULT_MAX_TOKENS = 4000
LOG_PATH = os.environ.get("IA_CALL_LOG", "calls.jsonl")
GENESIS_HASH = "0" * 64
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def _last_hash(path):
    """The hash on the log's last line, so a new run continues the same chain."""
    try:
        with open(path) as f:
            lines = [line for line in f if line.strip()]
        return json.loads(lines[-1])["hash"] if lines else GENESIS_HASH
    except (OSError, ValueError, KeyError, IndexError):
        return GENESIS_HASH


def _json_object(text):
    """The planner wants one JSON object; Claude sometimes wraps it in a ```json fence."""
    text = FENCE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else text


class AnthropicClient:
    def __init__(self, model=DEFAULT_MODEL, max_tokens=DEFAULT_MAX_TOKENS,
                 fallback_model=FALLBACK_MODEL, log_path=None, sdk_client=None):
        self.model = model
        self.max_tokens = max_tokens
        self.fallback_model = fallback_model
        self.log_path = log_path or LOG_PATH
        if sdk_client is None and anthropic is None:
            raise RuntimeError("pip install anthropic to use Claude as the planner")
        self.client = sdk_client or anthropic.Anthropic()
        self.last_hash = _last_hash(self.log_path)
        self.calls = []  # every entry this client has logged, oldest first

    def _log(self, entry):
        entry["previous_hash"] = self.last_hash
        line = json.dumps(entry, sort_keys=True)
        self.last_hash = hashlib.sha256(line.encode()).hexdigest()
        with open(self.log_path, "a") as f:
            f.write(json.dumps({**entry, "hash": self.last_hash}) + "\n")
        self.calls.append(entry)

    def _ask(self, model, system, user, fallback_used):
        start = time.time()
        entry = {"call_id": str(uuid.uuid4()), "timestamp": start,
                 "model_requested": model, "fallback_used": fallback_used,
                 "system": system, "prompt": user}
        try:
            response = self.client.messages.create(
                model=model, max_tokens=self.max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.APIError as exc:
            entry.update(outcome="error", error=str(exc),
                         latency_ms=round((time.time() - start) * 1000))
            self._log(entry)
            raise
        usage, price = response.usage, PRICES.get(model, {"in": 0, "out": 0})
        cost = (usage.input_tokens * price["in"] + usage.output_tokens * price["out"]) / 1e6
        # Models that think send a thinking block first; keep only the text blocks.
        text = "".join(b.text for b in response.content if b.type == "text")
        entry.update(outcome="ok", request_id=response.id, model_used=response.model,
                     input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                     cost_usd=round(cost, 6), stop_reason=response.stop_reason,
                     latency_ms=round((time.time() - start) * 1000), reply=text)
        self._log(entry)
        return text

    def complete(self, system, user, json_only=True):
        # Option D: main model, then a cheaper fallback; if both fail, stop the run safely.
        try:
            text = self._ask(self.model, system, user, fallback_used=False)
        except anthropic.APIError:
            try:
                text = self._ask(self.fallback_model, system, user, fallback_used=True)
            except anthropic.APIError as exc:
                # The loop stops cleanly only on PlannerError; any other error would crash it.
                raise PlannerError(f"main and fallback model both failed: {exc}") from exc
        return _json_object(text) if json_only else text.strip()


def summary(path=LOG_PATH):
    """Read the call log back: totals for cost, tokens, latency, errors, fallbacks."""
    try:
        with open(path) as f:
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
        with open(path) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return True
    for row in rows:
        claimed = row.pop("hash", None)
        if row.get("previous_hash") != previous:
            return False
        if hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest() != claimed:
            return False
        previous = claimed
    return True
