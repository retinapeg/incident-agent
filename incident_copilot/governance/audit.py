"""Hash-chained, append-only audit trail for one incident run.

Each record carries a SHA-256 over canonical JSON of its own fields plus the
previous record's hash, so an edit, insertion or deletion anywhere in the
trail is detectable with ``verify()``. Payloads are normalised to plain JSON
data and redacted before they are hashed, so the trail never holds a secret.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from incident_copilot.core.models import AuditRecord
from incident_copilot.governance.redaction import Redactor

if TYPE_CHECKING:
    from incident_copilot.ops.clock import Clock

GENESIS_HASH = "0" * 64


def compute_hash(
    previous_hash: str, sequence: int, timestamp: float, ticket_id: str,
    event: str, actor: str, payload: Mapping[str, Any],
) -> str:
    """SHA-256 hex digest of the record fields serialised as canonical JSON."""
    material = {
        "previous_hash": previous_hash,
        "sequence": sequence,
        "timestamp": timestamp,
        "ticket_id": ticket_id,
        "event": event,
        "actor": actor,
        "payload": payload,
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _jsonable(value: Any) -> Any:
    """``json.dumps`` fallback: dataclasses become dicts, anything else becomes text."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return str(value)


def _json_safe(value: Any) -> Any:
    """Round-trip ``value`` through JSON so only dict/list/str/number/bool/None remain."""
    return json.loads(json.dumps(value, default=_jsonable))


def _hash_of(record: AuditRecord) -> str:
    """Recompute the hash a record should carry from its own fields."""
    return compute_hash(
        record.previous_hash, record.sequence, record.timestamp, record.ticket_id,
        record.event, record.actor, record.payload,
    )


def verify_chain(records: Sequence[AuditRecord], ticket_id: str | None = None) -> bool:
    """True when ``records`` form an unbroken chain from ``GENESIS_HASH``.

    Checks sequence numbers from 0, each link to the previous hash, every
    record hash, and (when given) that every record belongs to ``ticket_id``.
    """
    previous_hash = GENESIS_HASH
    for expected_sequence, record in enumerate(records):
        if record.sequence != expected_sequence:
            return False
        if ticket_id is not None and record.ticket_id != ticket_id:
            return False
        if record.previous_hash != previous_hash or record.record_hash != _hash_of(record):
            return False
        previous_hash = record.record_hash
    return True


class AuditTrail:
    """Append-only, hash-chained ``AuditRecord`` list for a single ticket."""

    GENESIS = GENESIS_HASH

    def __init__(self, clock: Clock, redactor: Redactor, ticket_id: str) -> None:
        self._clock = clock
        self._redactor = redactor
        self._ticket_id = ticket_id
        self._records: list[AuditRecord] = []

    def append(self, event: str, actor: str, payload: Mapping[str, Any]) -> AuditRecord:
        """Normalise and redact ``payload``, chain it to the last record and store it."""
        safe_payload = self._redactor.redact(_json_safe(payload))
        actor = self._redactor.redact_text(actor)
        sequence, timestamp = len(self._records) + 1, self._clock.now()
        previous_hash = self.last_hash()
        record_hash = compute_hash(
            previous_hash, sequence, timestamp, self._ticket_id, event, actor, safe_payload
        )
        record = AuditRecord(
            sequence, timestamp, self._ticket_id, event, actor,
            safe_payload, previous_hash, record_hash,
        )
        self._records.append(record)
        return record

    def records(self) -> tuple[AuditRecord, ...]:
        """Every record appended so far, oldest first."""
        return tuple(self._records)

    def verify(self) -> bool:
        """True when every sequence number, chain link and record hash still holds."""
        return verify_chain(self._records, self._ticket_id)

    def last_hash(self) -> str:
        """Hash of the newest record, or ``GENESIS`` for an empty trail."""
        return self._records[-1].record_hash if self._records else self.GENESIS

    def __len__(self) -> int:
        return len(self._records)

    def to_dicts(self) -> list[dict[str, Any]]:
        """Records as plain dicts, ready for JSON output or the report."""
        return [dataclasses.asdict(record) for record in self._records]
