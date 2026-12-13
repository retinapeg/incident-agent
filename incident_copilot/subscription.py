"""One read-only Claude Code print turn over the user's existing subscription.

No SDK keys, inherited project settings, shell, tools, session reuse or fallback.
Caller owns a durable reservation before invoking complete(). Keep only allowlisted
metadata from the CLI. In particular, never archive its event stream.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

from incident_copilot.core.errors import PlannerError

MODEL = "claude-haiku-5-5"
EFFORT = "low"
OUTPUT_TOKENS = 4096
TIMEOUT_S = 240
MAX_INPUT_BYTES = 48000
MAX_STREAM_BYTES = 1_000_000
FLAGS = ("--safe-mode", "--restricted", "--strict-mcp-config", "--no-chrome")
PRINT_FLAGS = (
    "--print", "--output-format", "stream-json", "--verbose", "--max-turns", "1",
    "--tools", "", "--disable-slash-commands", "--no-session-persistence",
    "--permission-mode", "dontAsk", "--permission-prompts", "none",
    "--prompt-suggestions", "false", "--model", MODEL, "--effort", EFFORT,
)
ENV = {
    "CLAUDE_CODE_MAX_RETRIES": "0",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(OUTPUT_TOKENS),
    "CLAUDE_CODE_DISABLE_REPLAYED_THINKING_PROBE": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_NON_ESSENTIAL_MODEL_CALLS": "1",
    "MAX_STRUCTURED_OUTPUT_RETRIES": "1",
}
USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _environment() -> dict[str, str]:
    names = ("HOME", "USER", "LOGNAME", "PATH", "TMPDIR", "LANG", "SHELL", "TERM", "LC_ALL",
             "__CF_USER_TEXT_ENCODING", "XPC_FLAGS", "XPC_SERVICE_NAME")
    return {**{k: os.environ[k] for k in names if k in os.environ}, **ENV}


def _command(command: list[str], stdin: bytes = b"", timeout: float = 120) -> tuple[int, bytes]:
    """Time and output bounds apply to the CLI and its process group."""
    with tempfile.TemporaryDirectory(prefix="ia-") as directory, tempfile.TemporaryFile() as out:
        with subprocess.Popen(command, cwd=directory, env=_environment(), start_new_session=True,
                              stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL) as process:
            try:
                process.communicate(input=stdin, timeout=timeout)
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                raise
            out.seek(0)
            data = out.read(MAX_STREAM_BYTES + 1)
            if len(data) > MAX_STREAM_BYTES:
                raise PlannerError("oversized CLI output")
            return process.returncode, data


def _require(test: bool, error: str) -> None:
    if not test:
        raise PlannerError(error)


class ClaudeCode:
    """Single pinned model. Check subscription login in the same clean environment as print."""

    def __init__(self) -> None:
        binary = shutil.which("claude")
        if not binary:
            raise PlannerError("Claude Code not installed")
        self.binary = str(Path(binary).resolve())
        self.last: dict = {}
        try:
            code, version = _command([self.binary, "--version"])
            _require(code == 0 and b"Claude Code" in version, "unrecognised Claude Code CLI")
            self.version = version.decode().split()[0]
            _require(tuple(map(int, self.version.split("."))) >= (2, 1, 346), "CLI too old")
            self.check_login()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise PlannerError("cannot confirm CLI version and subscription") from exc

    def check_login(self) -> None:
        code, data = _command([self.binary, *FLAGS, "auth", "status", "--json"])
        auth = json.loads(data)
        _require(code == 0 and isinstance(auth, dict)
                 and auth.get("loggedIn") is True and auth.get("authMethod") == "claude.ai"
                 and auth.get("apiProvider") == "firstParty"
                 and auth.get("subscriptionType") in {"pro", "max", "ultra"}
                 and not auth.get("apiKeySource"), "individual subscription login required")

    def complete(self, system: str, user: str) -> str:
        self.last = {"model_requested": MODEL, "cli_version": self.version}
        started = time.monotonic_ns()
        try:
            _require(len(system.encode()) + len(user.encode()) <= MAX_INPUT_BYTES, "oversized input")
            code, stream = _command([self.binary, *FLAGS, *PRINT_FLAGS, "--system-prompt", system],
                                    user.encode(), TIMEOUT_S)
            return self._response(code, stream)
        except subprocess.TimeoutExpired as exc:
            raise PlannerError("CLI timeout") from exc
        except (KeyError, TypeError, ValueError, AttributeError, OSError, RecursionError) as exc:
            raise PlannerError("invalid CLI response") from exc
        finally:
            self.last["wall_ms"] = round((time.monotonic_ns() - started) / 1e6, 3)

    def _response(self, code: int, stream: bytes) -> str:
        events = [json.loads(line) for line in stream.splitlines() if line.strip()]
        init = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
        results = [e for e in events if e.get("type") == "result"]
        messages = [e["message"] for e in events if e.get("type") == "assistant"]
        limits = [e["rate_limit_info"] for e in events if e.get("type") == "rate_limit_event"]
        _require(len(init) == len(results) == 1, "missing or repeated CLI envelope")
        first, result = init[0], results[0]
        self.last.update(turns=result.get("num_turns"), api_ms=result.get("duration_api_ms"),
                         tools=len(first.get("tools", ())), mcp=len(first.get("mcp_servers", ())))
        usage = result.get("usage") or {}
        if all(type(usage.get(k)) is int and usage[k] >= 0 for k in USAGE):
            self.last["usage"] = {k: usage[k] for k in USAGE}
        _require(first.get("apiKeySource") == "none" and first.get("permissionMode") == "dontAsk"
                 and "tools" in first and "mcp_servers" in first, "unexpected CLI authority")
        _require(not self.last["tools"] and not self.last["mcp"] and not result.get("permission_denials"),
                 "CLI tools enabled or attempted")
        _require(not any(e.get("subtype") == "api_retry" for e in events), "CLI attempted retry")
        _require(limits and all(r.get("status") == "allowed" and r.get("isUsingOverage") is False
                                and r.get("overageStatus") == "rejected" for r in limits),
                 "subscription limit warning or overage")
        self.last.update(api_key_source="none", overage=False, limit_status="allowed")
        _require(code == 0 and result.get("subtype") == "success" and result.get("is_error") is False,
                 "CLI inference failed")
        session = first.get("session_id")
        _require(bool(session) and all(e.get("session_id") == session for e in events
                                      if e.get("type") in {"assistant", "result"}), "mixed CLI sessions")
        _require(result.get("num_turns") == 1 and all(isinstance(m["id"], str) and m["id"] for m in messages)
                 and len({m["id"] for m in messages}) == 1,
                 "expected one inference turn")
        _require(first.get("model") == MODEL and all(m.get("model") == MODEL for m in messages)
                 and set(result["modelUsage"]) == {MODEL}, "model identity mismatch")
        _require(first.get("claude_code_version") == self.version, "CLI version changed")
        _require(all(b["type"] in {"text", "thinking", "redacted_thinking"}
                     for m in messages for b in m["content"]), "non-text model action")
        self.last.update(model_used=MODEL, response_id_hash=digest(messages[0]["id"].encode()))
        _require("usage" in self.last and 0 < usage["output_tokens"] <= OUTPUT_TOKENS,
                 "incomplete usage accounting")
        _require(result.get("stop_reason") == "end_turn" and isinstance(result.get("result"), str),
                 "incomplete model answer")
        text = "".join(b["text"] for m in messages for b in m["content"] if b["type"] == "text")
        _require(text.strip() == result["result"].strip(), "inconsistent CLI answer")
        return result["result"]
