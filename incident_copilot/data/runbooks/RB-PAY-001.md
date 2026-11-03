---
runbook: RB-PAY-001
service: payments-api
owner: payments-sre
updated: 2026-09-14
---
# Payments API: elevated 5xx error rate

## Overview
The payments API fronts every domestic and SEPA payment initiated from the
mobile app, the customer portal and the branch teller system. It is a tier 1
service: a sustained error rate above target means customers see failed
transfers and the contact centre is paged within minutes. This runbook covers
a rise in HTTP 5xx responses that is not explained by a dependency outage
already declared on the status page.

The service runs on the production Kubernetes platform with a fixed pool of
database connections per pod. The two failure modes seen most often in the
last twelve months are exhaustion of that pool after a memory leak and a
defect shipped in a release. Each has a distinct remedy below; do not apply
both at once, because a restart masks the evidence needed to justify a
rollback.

## Symptom: error rate above target
Signals: error_rate, p99_latency_ms
The payments error rate dashboard shows 5xx responses above the 0.5% target
for at least five consecutive minutes. Latency usually climbs alongside the
errors because requests wait on a connection before failing. Synthetic
checks from the edge start reporting intermittent failures on the
`/v1/payments` endpoint.

Confirm the symptom is server-side: 4xx responses are client errors and are
covered by RB-PAY-003. Check that the upstream core banking adaptor is
healthy on its own dashboard before continuing; if it is degraded, this
runbook does not apply.

## Diagnosis: heap exhaustion or a defective release
1. Open the payments-api error panel and note when the rise began.
2. Compare that time with the deployment timeline. A rise that starts within
   fifteen minutes of a rollout points at the release.
3. Pull the last two hundred ERROR lines from the service logs.
4. Heap exhaustion shows as repeated garbage collection warnings, a connection
   pool that cannot hand out connections, and pods restarting on their own.
5. A defective release shows as a new exception class that did not appear
   before the rollout, or a database error about a column or table that the
   new build expects and the schema does not provide.
6. Record which pattern you found in the incident ticket before choosing a
   remedy; the approver will ask for it.

## Remedy: Restart the service
Action: restart_service
Requires: L2
When: OutOfMemoryError, GC overhead limit, connection pool exhausted
Order: 1
Use this when the logs show OutOfMemoryError or the connection pool has
been exhausted and no deployment happened in the last hour.
1. Confirm the current replica count so the restart can be verified later.
2. Request approval for a rolling restart of payments-api; the approver must
   be a change approver other than yourself.
3. Perform the rolling restart one pod at a time so capacity never drops
   below three ready pods.
4. Watch the error rate for ten minutes after the last pod is ready. It should
   fall back to baseline within two scrape intervals.
5. If the OutOfMemoryError returns within an hour, the leak is in the current
   build: open a problem record and move to the rollback remedy.

## Remedy: Roll back the latest deployment
Action: rollback_deploy
Requires: L2
When: NullPointerException, schema mismatch, regression after deploy
Order: 2
Use this when the error rise started with a rollout and the logs show a new
NullPointerException or a schema mismatch against the payments database.
1. Read the current deployment to capture the running version and the
   previous version; the rollback target is always the previous version.
2. Confirm with the release notes that the previous version does not depend
   on a database migration that has since been applied.
3. Request approval for the rollback, citing the exception seen in the logs.
4. Roll back to the previous version and wait for every pod to pass its
   readiness probe.
5. Verify the error rate is back under target before concluding. Leave the
   defective version blocked in the release pipeline until the owning team
   has a fix.

## Escalation
Escalate to the payments L3 on-call when neither remedy brings the error rate
under target within thirty minutes, when the database itself reports errors,
or when the incident affects more than one payment channel. Raise the
severity to P1 if the contact centre reports customer complaints. Keep the
incident commander updated every fifteen minutes until the service is stable.
