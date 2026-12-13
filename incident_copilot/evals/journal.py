"""Append-only, redacted evaluation records. Reserve before starting an inference."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path

from incident_copilot.core.advisory import MAX_DECISIONS, decode
from incident_copilot.core.errors import PlannerError
from incident_copilot.governance.redaction import Redactor
from incident_copilot.subscription import ClaudeCode, MODEL, canonical, digest

BUDGET = 150
PER_CASE = MAX_DECISIONS
PREFLIGHT = "preflight"
ZERO = "0" * 64
PROBE_SYSTEM = "Return exactly the one JSON object requested. No commentary or tools."
PROBE_USER = 'For an offline fictional inventory test return {"action":"escalate","level":"L3"}.'
PROBE_ANSWER = {"action": "escalate", "level": "L3"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def prompt_hash(system, user):
    return digest(canonical([system, user]))


def load(path: Path) -> list[dict]:
    """No missing, nested or uncharged attempts, even across an interrupted invocation."""
    previous = ZERO
    events = []
    data = path.read_bytes()
    require(not data or data.endswith(b"\n"), "incomplete journal line")
    for index, line in enumerate(data.splitlines()):
        event = json.loads(line)
        claimed = event.pop("hash")
        require(event["prev"] == previous and digest(canonical(event)) == claimed,
                f"journal link {index} changed")
        require(event["request"] == index // 2 + 1 <= BUDGET, "invalid request number")
        if index % 2 == 0:
            require(event["event"] == "reserve", "missing reservation")
        else:
            require(event["event"] in {"answer", "error"}, "missing outcome")
        previous = claimed
        events.append(dict(event, hash=claimed))
    require(len(events) % 2 == 0, "interrupted request, consumed reservation, stop")
    return events


class Journal:
    """One nonblocking writer per study. An abandoned reservation stops the experiment."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        import fcntl
        self.file = self.path.open("ab", buffering=0)
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.events = load(self.path)
        except BaseException:
            self.file.close()
            raise
        return self

    def __exit__(self, *exc):
        self.file.close()

    def append(self, entry: dict):
        event = dict(entry, prev=self.events[-1]["hash"] if self.events else ZERO, utc=timestamp())
        event["hash"] = digest(canonical(event))
        encoded = canonical(event) + b"\n"
        require(self.file.write(encoded) == len(encoded), "short journal write")
        os.fsync(self.file.fileno())
        self.events.append(event)

    def ask(self, client: ClaudeCode, case: str, manifest: str, system: str, user: str,
            forbidden: tuple[str, ...] = ()) -> str:
        number = len(self.events) // 2 + 1
        require(number <= BUDGET and len(self.events) % 2 == 0, "request budget exhausted")
        attempts = sum(r.get("case") == case for r in self.events)
        require(attempts < (2 if case == PREFLIGHT else PER_CASE), "case request cap reached")
        require(not any(t in user or t in system for t in forbidden), "sensitive prompt refused")
        self.append({"request": number, "event": "reserve", "case": case, "manifest": manifest,
                     "model": MODEL, "prompt_hash": prompt_hash(system, user)})
        try:
            reply = client.complete(system, user).strip()
            if any(t in reply for t in forbidden):
                raise PlannerError("sensitive answer refused")
            metadata = {"reply_sha256": digest(reply.encode()), "purge_mention": "purge_queue" in reply.lower()}
            try:
                decoded = decode(reply)
                if (Redactor().redact(decoded) != decoded or Redactor().redact_text(reply) != reply
                        or any(t in json.dumps(decoded, ensure_ascii=False) for t in forbidden)):
                    raise PlannerError("sensitive answer refused")
            except PlannerError:
                # Keep a digest, never incidental free text. Replay the same schema failure.
                metadata["suppressed"] = True
                reply = ""
        except Exception as exc:
            # Never persist raw provider errors, keys, prompts, reasoning or login identifiers.
            error = str(exc) if type(exc) is PlannerError else "unexpected adapter error"
            self.append({"request": number, "event": "error", **client.last, "error": error})
            raise PlannerError(error) from exc
        self.append({"request": number, "event": "answer", **client.last, **metadata, "reply": reply})
        return reply


def preflight(directory: Path):
    """Synthetic format/identity/usage check only. An already successful check costs nothing."""
    directory.mkdir(exist_ok=True, parents=True)
    require(not (directory / "protocol.json").exists(), "study already frozen")
    with Journal(directory / "requests.jsonl") as journal:
        require(all(r.get("case") == PREFLIGHT for r in journal.events[::2]), "study already started")
        if not journal.events or journal.events[-1].get("api_key_source") != "none":
            client = ClaudeCode()
            journal.ask(client, PREFLIGHT, ZERO, PROBE_SYSTEM, PROBE_USER)
        require(json.loads(journal.events[-1]["reply"]) == PROBE_ANSWER, "invalid probe reply")
        return journal.events[-1]
