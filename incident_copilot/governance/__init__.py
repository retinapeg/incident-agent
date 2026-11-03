"""Governance: who may do what, who must approve it, and the proof it happened.

* ``rbac``        maps roles to support levels and decides invoke/approve authority
* ``approvals``   the approval-request state machine and a scripted human approver
* ``audit``       the hash-chained, append-only audit trail of one run
* ``redaction``   secret and PII scrubbing applied to everything that is audited

Each run builds its own ``RoleRegistry``, ``ApprovalService``, ``AuditTrail``
and ``Redactor``; nothing in this package keeps state at module level.
"""
