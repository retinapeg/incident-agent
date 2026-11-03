---
runbook: RB-GEN-001
service: any
owner: it-operations
updated: 2026-10-01
---
# Escalation and change policy

## Overview
This runbook applies to every service. It sets out who may do what during
an incident, how approvals work, which actions can never be taken without
a change request, and what counts as a verified resolution. Service
runbooks reference it rather than restating the policy, and the copilot
follows it regardless of what a service runbook says.

The policy exists because the bank is accountable to its regulator for
every change to production. An incident is not a licence to skip control:
it is the moment the controls matter most.

## Support levels and duties
L1 analysts triage. They read dashboards, logs and runbooks, confirm the
symptom, open the incident ticket and page the right team. They do not
change production.

L2 engineers remediate. They may restart services, scale deployments and
roll back releases where the service runbook and the service catalog allow
it, and always with an approval from someone else. They own the incident
until it is resolved or escalated.

L3 site reliability engineers handle anything that touches data, the
ledger database, the settlement batch or more than one service at once.
They are the escalation point for every remedy that did not work, and they
decide whether to invoke disaster recovery.

## Four-eyes approval
Every change to production during an incident needs approval from a
change approver or an L3 engineer who is not the person requesting it.
The approver confirms the remedy is the one the runbook prescribes for the
observed signals, that the service catalog allows it, and that the
requester holds the level the remedy requires.

Approvals expire. An approval not acted on within fifteen minutes lapses
and must be requested again, because the situation may have changed. A
rejected approval ends the remedy; the engineer re-diagnoses or escalates
rather than asking a second approver.

## Irreversible actions need a change request
Actions whose effect cannot be undone are never executed by the copilot
and never executed on approval alone. These include purging a queue,
deleting a volume, promoting a database replica, resending a settlement
file and anything that discards customer data. Each needs an emergency
change request with a named L3 owner, a rollback plan where one exists and
sign-off from the business control function for the affected service.

Reversible actions are restarts, scale-outs and rollbacks to a previous
release. They may be executed once approved, and must be verified
afterwards.

## Verification after a remedy
A remedy is not a resolution. After any remedy the engineer re-reads every
metric named in the incident ticket and confirms it is back within target
for at least two consecutive readings. Only then is the incident concluded.
If a metric is still breaching, the next remedy in the runbook is applied,
or the incident is escalated when the runbook is exhausted.

Verification is recorded in the incident ticket with the metric values
observed, so the post-incident review can see what was checked.

## Escalation
Escalate when a remedy requires a level above your own, when two runbooks
prescribe conflicting remedies for the same signal, when every remedy in
the runbook has been tried, or when an incident spreads to a second
service. Escalation is recorded on the incident ticket with the level
escalated to and the reason, and the incident commander is informed within
five minutes.
