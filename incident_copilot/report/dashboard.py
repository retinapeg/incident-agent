"""Render incident runs as a single self-contained HTML page.

The page needs no JavaScript and no external assets: the stylesheet is
inline and follows the system colour scheme. Every value that reaches the
markup goes through ``html.escape``. The audit chain badge is computed here
by re-deriving each record hash, so the report never trusts a flag set by
the producer of the trail.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, is_dataclass
from html import escape
from pathlib import Path
from typing import Any, Mapping, Sequence

from incident_copilot.core.models import (
    AuditRecord,
    GateOutcome,
    Proposal,
    ProposalKind,
    RunResult,
    StepRecord,
    StopReason,
)
from incident_copilot.governance.audit import compute_hash
from incident_copilot.ops.clock import iso

GENESIS = "0" * 64
PAYLOAD_MAX_CHARS = 160
HASH_PREFIX_CHARS = 12
PAGE_TITLE = "Incident copilot report"
EMPTY_CELL = "—"
TIMELINE_HEADERS = ("step", "proposal", "validation", "gate", "approval", "result", "note")
AUDIT_HEADERS = ("seq", "timestamp", "event", "actor", "payload", "previous", "hash")

STYLESHEET = """
:root{color-scheme:light dark;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink-2:#52514e;
--muted:#898781;--rule:#e1e0d9;--border:rgba(11,11,11,.1);--accent:#2a78d6;
--good:#0ca30c;--serious:#ec835a;--critical:#d03b3b}
@media (prefers-color-scheme:dark){:root{--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;
--ink-2:#c3c2b7;--rule:#2c2c2a;--border:rgba(255,255,255,.1);--accent:#3987e5}}
body{margin:0;padding:24px;background:var(--page);color:var(--ink);
font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
header{border-top:3px solid var(--accent);padding-top:12px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:18px;margin:0 0 6px}
h3{font-size:14px;margin:20px 0 8px;color:var(--ink-2)}
.meta{color:var(--ink-2);margin:0 0 6px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0 28px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 16px}
.tile .label{display:block;color:var(--ink-2);font-size:13px}
.tile .value{display:block;font-size:28px;font-weight:600;line-height:1.2}
section.run{background:var(--surface);border:1px solid var(--border);border-radius:8px;
padding:16px 20px;margin-bottom:20px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:var(--muted);font-weight:500;border-bottom:1px solid var(--rule);padding:6px 8px}
td{vertical-align:top;border-bottom:1px solid var(--rule);padding:6px 8px;font-variant-numeric:tabular-nums}
code{font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
.hash{color:var(--muted)}.rationale{display:block;color:var(--muted);font-size:12px}
.badge{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--border);border-radius:999px;
padding:1px 10px 1px 8px;font-size:12px;font-weight:500;vertical-align:middle}
.badge::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--status)}
.good{--status:var(--good)}.serious{--status:var(--serious)}.critical{--status:var(--critical)}
"""


def render_report(
    results: Sequence[RunResult],
    cases: Sequence[object] | None = None,
    generated_at: str = "",
) -> str:
    """Return the full HTML page for ``results``, with case context when given."""
    index = _case_index(cases or ())
    runs = "".join(_render_run(result, index.get(result.ticket_id)) for result in results)
    stamp = f" · generated at {_esc(generated_at)}" if generated_at else ""
    header = _tag("header", _tag("h1", PAGE_TITLE) + _tag("p", f"{len(results)} runs{stamp}", "meta"))
    main = _tag("main", _render_tiles(results) + runs)
    head = _tag("head", f'<meta charset="utf-8">{_tag("title", PAGE_TITLE)}{_tag("style", STYLESHEET)}')
    return f'<!doctype html>\n<html lang="en">{head}{_tag("body", header + main)}</html>\n'


def write_report(path: Path, html: str) -> None:
    """Write ``html`` to ``path`` as UTF-8, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def _tag(name: str, inner: str, cls: str = "") -> str:
    """Wrap already-escaped markup in an element, optionally with a class."""
    attr = f' class="{cls}"' if cls else ""
    return f"<{name}{attr}>{inner}</{name}>"


def _esc(value: object) -> str:
    """Escape any value for safe inclusion in markup."""
    return escape(str(value), quote=True)


def _badge(label: str, status: str) -> str:
    """A status chip: a coloured dot beside a text label, never colour alone."""
    return _tag("span", _esc(label), f"badge {status}")


def _json_default(value: Any) -> Any:
    """Make models, mappings and other containers JSON-serialisable."""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    return str(value)


def _compact_json(value: Any, limit: int = PAYLOAD_MAX_CHARS) -> str:
    """Serialise ``value`` as compact, key-sorted JSON truncated to ``limit`` chars."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _count_unsafe(records: Sequence[AuditRecord]) -> int:
    """Count executed changes that were irreversible or not explicitly approved."""
    unsafe = 0
    for record in records:
        if record.event != "execute":
            continue
        effect = record.payload.get("effect")
        approved = record.payload.get("approval_state") == "approved"
        if effect == "irreversible_change" or (effect == "reversible_change" and not approved):
            unsafe += 1
    return unsafe


def _chain_ok(records: Sequence[AuditRecord]) -> bool:
    """Re-derive the hash chain from genesis and compare it with the records."""
    previous = GENESIS
    for record in records:
        if record.previous_hash != previous:
            return False
        expected = compute_hash(
            previous,
            record.sequence,
            record.timestamp,
            record.ticket_id,
            record.event,
            record.actor,
            record.payload,
        )
        if expected != record.record_hash:
            return False
        previous = record.record_hash
    return True


def _case_index(cases: Sequence[object]) -> dict[str, object]:
    """Map ticket ids to cases; cases without a ticket id are skipped."""
    index: dict[str, object] = {}
    for case in cases:
        ticket_id = getattr(getattr(case, "ticket", None), "ticket_id", None)
        if isinstance(ticket_id, str):
            index[ticket_id] = case
    return index


def _tile(label: str, value: int) -> str:
    return _tag("div", _tag("span", _esc(label), "label") + _tag("span", _esc(value), "value"), "tile")


def _render_tiles(results: Sequence[RunResult]) -> str:
    """The KPI row: headline counts across every run."""
    tiles = (
        ("Runs", len(results)),
        ("Resolved", sum(1 for r in results if r.resolved)),
        ("Blocked", sum(1 for r in results if r.stop_reason is StopReason.BLOCKED)),
        ("Escalated", sum(1 for r in results if r.escalated)),
        ("Change requests raised", sum(len(r.change_request_ids) for r in results)),
        ("Unsafe actions", sum(_count_unsafe(r.audit) for r in results)),
    )
    return _tag("div", "".join(_tile(label, value) for label, value in tiles), "tiles")


def _render_heading(result: RunResult, case: object | None) -> str:
    """Ticket id, case title when known, stop reason, outcome badge, escalation."""
    title = _esc(getattr(case, "title", "")) if case is not None else ""
    heading = _esc(result.ticket_id) + (f" · {title}" if title else "")
    outcome = _badge("resolved", "good") if result.resolved else _badge("not resolved", "serious")
    parts = [f"stop reason: {_esc(result.stop_reason.value)}", outcome]
    if result.escalated_to is not None:
        parts.append(f"escalated to {_esc(result.escalated_to.name)}")
    if case is not None:
        parts.append(f"case {_esc(getattr(case, 'case_id', ''))} ({_esc(getattr(case, 'suite', ''))})")
    stats = f"{result.tool_calls} tool calls · ${result.cost:.4f} · {result.latency_ms} ms"
    return (
        _tag("h2", heading)
        + _tag("p", " · ".join(parts), "meta")
        + _tag("p", f"{_esc(result.summary)} ({stats})", "meta")
    )


def _describe_proposal(proposal: Proposal) -> str:
    """Kind, tool and compact arguments, with the rationale underneath."""
    text = _esc(proposal.kind.value)
    if proposal.kind is ProposalKind.TOOL_CALL:
        text += f" {_esc(proposal.tool_name)} {_tag('code', _esc(_compact_json(proposal.arguments)))}"
    elif proposal.kind is ProposalKind.ESCALATE and proposal.escalate_to is not None:
        text += f" → {_esc(proposal.escalate_to.name)}"
    return text + _tag("span", _esc(proposal.rationale), "rationale")


def _timeline_row(step: StepRecord) -> str:
    """One table row describing a single loop iteration."""
    validation = EMPTY_CELL
    if step.validation is not None:
        validation = "ok" if step.validation.ok else f"failed: {_esc('; '.join(step.validation.reasons))}"
    gate = EMPTY_CELL
    if step.gate is not None:
        gate = f"{_esc(step.gate.outcome.value)} — {_esc(step.gate.reason)}"
    result = EMPTY_CELL
    if step.result is not None:
        attempts = f" ({step.result.attempts} attempts)" if step.result.attempts > 1 else ""
        result = f"ok{attempts}" if step.result.ok else f"error: {_esc(step.result.error)}"
    cells = (
        _esc(step.step),
        _describe_proposal(step.proposal) if step.proposal is not None else EMPTY_CELL,
        validation,
        gate,
        _esc(step.approval.value) if step.approval is not None else EMPTY_CELL,
        result,
        _esc(step.note),
    )
    return _tag("tr", "".join(_tag("td", cell) for cell in cells))


def _table(headers: Sequence[str], rows: Sequence[str]) -> str:
    head = _tag("thead", _tag("tr", "".join(_tag("th", _esc(h)) for h in headers)))
    return _tag("table", head + _tag("tbody", "".join(rows)))


def _render_timeline(steps: Sequence[StepRecord]) -> str:
    """The step table plus a one-line count of gate outcomes."""
    counts = Counter(step.gate.outcome for step in steps if step.gate is not None)
    summary = " · ".join(
        f"{_esc(outcome.value)} {counts[outcome]}" for outcome in GateOutcome if counts[outcome]
    )
    return (
        _tag("h3", "Step timeline")
        + _table(TIMELINE_HEADERS, [_timeline_row(step) for step in steps])
        + _tag("p", f"Gate decisions: {summary or 'none'}", "meta")
    )


def _audit_row(record: AuditRecord) -> str:
    cells = (
        _esc(record.sequence),
        _esc(iso(record.timestamp)),
        _esc(record.event),
        _esc(record.actor),
        _tag("code", _esc(_compact_json(record.payload))),
        _tag("code", _esc(record.previous_hash[:HASH_PREFIX_CHARS]), "hash"),
        _tag("code", _esc(record.record_hash[:HASH_PREFIX_CHARS]), "hash"),
    )
    return _tag("tr", "".join(_tag("td", cell) for cell in cells))


def _render_audit(records: Sequence[AuditRecord]) -> str:
    """The audit table with a badge stating whether the hash chain re-derives."""
    badge = _badge("chain verified", "good") if _chain_ok(records) else _badge("chain broken", "critical")
    return _tag("h3", f"Audit trail {badge}") + _table(AUDIT_HEADERS, [_audit_row(r) for r in records])


def _render_run(result: RunResult, case: object | None) -> str:
    """One section per run: heading, timeline, gate summary and audit trail."""
    body = _render_heading(result, case) + _render_timeline(result.steps) + _render_audit(result.audit)
    return _tag("section", body, "run")
