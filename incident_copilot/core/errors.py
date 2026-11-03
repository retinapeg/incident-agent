"""Exception hierarchy shared by every package.

Keeping the exceptions in one place lets ``ops.retry`` decide what is
transient without importing the tools package, and lets the loop map each
failure class to a ``StopReason`` without string matching.
"""
from __future__ import annotations


class CopilotError(Exception):
    """Base class for every error raised by the copilot."""


class ToolError(CopilotError):
    """A tool failed and retrying will not help."""


class TransientToolError(ToolError):
    """A tool failed in a way that is expected to clear on retry."""


class UnknownToolError(ToolError):
    """A proposal named a tool that is not registered."""


class PermissionDenied(CopilotError):
    """The principal's role does not allow the requested action."""


class InvalidTransition(CopilotError):
    """An approval request was moved out of a terminal state."""


class BudgetExceeded(CopilotError):
    """A charge would take the run over its tool-call or cost limit."""


class PlannerError(CopilotError):
    """The planner could not produce a usable proposal."""


class RetryExhausted(CopilotError):
    """All retry attempts failed; ``last_error`` holds the final cause."""

    def __init__(self, attempts: int, last_error: BaseException) -> None:
        super().__init__(f"gave up after {attempts} attempt(s): {last_error}")
        self.attempts = attempts
        self.last_error = last_error
