"""Tool registry: where tool contracts meet their handlers.

The registry pairs every ``ToolSpec`` with a keyword-only handler, checks at
registration time that the handler can receive exactly the arguments the spec
declares, and turns handler outcomes into ``ToolResult`` values. Only
``TransientToolError`` escapes ``invoke`` so that ``ops.retry`` can retry it;
every other ``ToolError`` becomes a failed result.
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping

from incident_copilot.core.catalog import argument_problem
from incident_copilot.core.errors import ToolError, TransientToolError, UnknownToolError
from incident_copilot.core.models import ToolResult, ToolSpec

ToolHandler = Callable[..., Mapping[str, Any]]

KEYWORD_KINDS = (
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.KEYWORD_ONLY,
)
SIMULATED_OUTAGE = "simulated outage"


class ToolRegistry:
    """Holds ``ToolSpec`` + handler pairs and invokes handlers by name."""

    def __init__(self, *, case_service: str | None = None) -> None:
        self._case_service = case_service
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        """Add a tool. ``ValueError`` on a duplicate name or an incompatible handler."""
        if spec.name in self._specs:
            raise ValueError(f"tool already registered: {spec.name}")
        problem = _signature_problem(spec, handler)
        if problem is not None:
            raise ValueError(f"handler for {spec.name} {problem}")
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def get(self, name: str) -> ToolSpec:
        """Return the spec registered under ``name``; ``UnknownToolError`` otherwise."""
        try:
            return self._specs[name]
        except KeyError:
            raise UnknownToolError(f"unknown tool: {name}") from None

    def has(self, name: str) -> bool:
        """True when a tool called ``name`` is registered."""
        return name in self._specs

    def specs(self) -> tuple[ToolSpec, ...]:
        """Every registered spec, sorted by name."""
        return tuple(self._specs[name] for name in self.names())

    def names(self) -> tuple[str, ...]:
        """Every registered tool name, sorted."""
        return tuple(sorted(self._specs))

    def invoke(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
        """Call the handler for ``name`` with ``arguments`` as keywords.

        Missing required arguments, unknown arguments and non-transient
        ``ToolError`` failures become ``ok=False`` results. A
        ``TransientToolError`` propagates so the caller can retry.
        """
        spec = self.get(name)
        problem = _argument_problem(spec, arguments)
        if problem is None and self._case_service is not None:
            problem = argument_problem(self._case_service, spec, arguments)
        if problem is not None:
            return ToolResult(tool_name=name, ok=False, error=problem)
        try:
            output = self._handlers[name](**dict(arguments))
        except TransientToolError:
            raise
        except ToolError as exc:
            return ToolResult(tool_name=name, ok=False, error=str(exc))
        except Exception as exc:
            return ToolResult(tool_name=name, ok=False, error=f"{type(exc).__name__}: {exc}")
        return ToolResult(
            tool_name=name,
            ok=True,
            output=dict(output),
            cost=spec.cost,
            latency_ms=spec.latency_ms,
        )


class FlakyWrapper:
    """A handler that raises ``TransientToolError`` for its first ``failures`` calls.

    It exposes the wrapped handler's signature so the registry can validate
    it exactly as it would the real handler.
    """

    def __init__(self, handler: ToolHandler, failures: int) -> None:
        if failures < 0:
            raise ValueError("failures must be >= 0")
        self._handler = handler
        self.failures = failures
        self.calls = 0
        self.__signature__ = inspect.signature(handler)
        self.__name__ = getattr(handler, "__name__", type(handler).__name__)

    def __call__(self, **arguments: Any) -> Mapping[str, Any]:
        self.calls += 1
        if self.calls <= self.failures:
            raise TransientToolError(SIMULATED_OUTAGE)
        return self._handler(**arguments)


def _argument_problem(spec: ToolSpec, arguments: Mapping[str, Any]) -> str | None:
    """Describe why ``arguments`` do not satisfy ``spec``, or ``None`` if they do."""
    missing = sorted(set(spec.required_args) - set(arguments))
    if missing:
        return f"missing required argument(s): {', '.join(missing)}"
    unknown = sorted(set(arguments) - spec.all_args)
    if unknown:
        return f"unknown argument(s): {', '.join(unknown)}"
    return None


def _signature_problem(spec: ToolSpec, handler: ToolHandler) -> str | None:
    """Describe why ``handler`` cannot serve ``spec``, or ``None`` if it can."""
    try:
        parameters = tuple(inspect.signature(handler).parameters.values())
    except (TypeError, ValueError):
        return "has no inspectable signature"
    keyword = [p for p in parameters if p.kind in KEYWORD_KINDS]
    takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
    accepted = spec.all_args if takes_any else {p.name for p in keyword}
    rejected = sorted(spec.all_args - accepted)
    if rejected:
        return f"cannot accept argument(s): {', '.join(rejected)}"
    demanded = sorted(
        p.name for p in keyword
        if p.default is inspect.Parameter.empty and p.name not in spec.required_args
    )
    if demanded:
        return f"requires argument(s) outside the spec: {', '.join(demanded)}"
    return None
