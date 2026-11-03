---
runbook: RB-PAY-002
service: payments-api
owner: payments-sre
updated: 2026-08-21
---
# Payments API: p99 latency regression

## Overview
The payments API has a p99 latency target of 400 ms measured at the edge.
Above that figure the mobile app shows its spinner for long enough that
customers retry, which doubles load at exactly the wrong moment. This runbook
covers a latency regression where the error rate is still within target; if
errors are also rising, start with RB-PAY-001 instead.

Latency regressions on this service come from two places. Either the pods
are running out of headroom (the worker thread pool is saturated and requests
wait in the accept queue) or a release has changed how the service talks to
the payments database and a query that used to be served from an index is
now scanning. The first is fixed by capacity, the second by rollback.

## Symptom: p99 latency above target
Signals: p99_latency_ms, cpu_utilisation
The latency panel shows p99 above 400 ms for ten minutes or more while the
error rate stays under 0.5%. CPU utilisation on the pods is often above 80%
when the cause is capacity and close to normal when the cause is a slow
query. Synthetic checks still pass but report elevated duration.

## Symptom: timeouts from downstream channels
Signals: p99_latency_ms, error_rate
The customer portal and the branch teller system both time out calls to
the payments API at three seconds. When p99 climbs past that figure the
channels start reporting their own errors even though the payments API
itself is returning 200s slowly. Treat channel timeouts as the same
incident; do not open a second ticket.

## Diagnosis: capacity or a slow release
1. Check CPU utilisation and the worker thread pool gauge for every pod.
   A pool at its maximum with requests waiting in the queue means the
   service needs more replicas.
2. Look for throttling events on the pod resource panel; a pod being
   throttled by its CPU limit is a capacity problem, not a code problem.
3. Compare the start of the regression with the deployment timeline. If a
   release went out shortly before, pull the slow query log from the
   payments database and look for a plan that changed.
4. Record which cause you found before choosing a remedy.

## Remedy: Scale out the deployment
Action: scale_service
Requires: L2
When: thread pool saturated, queue wait, cpu throttling
Order: 1
Use this when the thread pool is saturated, requests are reporting queue
wait, or the pods are being throttled, and no release went out recently.
1. Read the current deployment to get the replica count.
2. Propose doubling the replicas, capped at the maximum in the service
   catalog. Never exceed the catalog maximum without a change request.
3. Request approval; the approver should confirm the cluster has capacity.
4. Scale out and wait until every new pod is ready and receiving traffic.
5. Watch p99 for ten minutes. If it does not fall, the cause is not
   capacity: scale back to the previous count and reconsider.

## Remedy: Roll back the slow release
Action: rollback_deploy
Requires: L2
When: slow query plan, latency regression after deploy
Order: 2
Use this when the slow query log shows a changed plan or the regression
lines up with a release and CPU is not the constraint.
1. Read the current deployment and note the previous version.
2. Confirm the previous version is compatible with the current database
   schema; releases that shipped a migration are listed in the release
   notes.
3. Request approval for the rollback, citing the slow query or the timing.
4. Roll back to the previous version and wait for readiness.
5. Verify p99 is back under 400 ms before concluding. Hand the slow query
   to the owning team through a problem record.

## Escalation
Escalate to the payments L3 on-call if latency does not recover within
thirty minutes of the remedy, if the payments database itself is slow for
every client, or if the regression coincides with a core banking change
window. Keep the channels teams informed because their own alerts will be
firing.
