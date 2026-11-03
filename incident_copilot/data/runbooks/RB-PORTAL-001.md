---
runbook: RB-PORTAL-001
service: customer-portal
owner: digital-channels
updated: 2026-09-19
---
# Customer portal: session errors

## Overview
The customer portal is the web banking front end. It keeps each customer's
session in a shared session store so any portal pod can serve any request.
When the session store is unreachable or the session cache in each pod is
stampeding on misses, customers are logged out mid-journey or see error
pages after logging in. This runbook covers session errors; page rendering
faults are covered by RB-PORTAL-002.

Session incidents come from the pods losing their connection to the
session store (a restart re-establishes it) or from more concurrent
sessions than the current replica count can hold in cache (scaling out
spreads the load).

## Symptom: customers logged out or shown session errors
Signals: error_rate, p99_latency_ms
The portal dashboard shows session errors above 1% of requests. Customers
report being returned to the login page. The contact centre sees a rise in
"cannot log in" calls that are not authentication failures.

## Diagnosis: session store connectivity or cache pressure
1. Check the session store health panel. A healthy store with pods logging
   that it is unreachable means the pods hold dead connections.
2. Check the per-pod cache hit rate. A hit rate collapsing while the store
   is healthy is a miss storm caused by too many sessions per pod.
3. Check CPU utilisation and the concurrent session gauge. Sessions above
   the per-pod design limit confirm a capacity cause.
4. Confirm the auth service is healthy; login failures with a healthy
   session store are an auth incident, covered by RB-AUTH-001.

## Remedy: Restart the portal pods
Action: restart_service
Requires: L2
When: session store unreachable, cache miss storm
Order: 1
Use this when the pods log that the session store is unreachable while
the store is healthy, or when a cache miss storm is in progress.
1. Confirm the session store is healthy and accepting connections.
2. Request approval for a rolling restart of the portal.
3. Restart one pod at a time; sessions survive because they live in the
   shared store, so customers are not logged out by the restart.
4. Watch the session error rate for ten minutes after the last pod is
   ready.
5. If the connection drops again, raise the connection pool configuration
   with the digital channels team through a problem record.

## Remedy: Scale out the portal
Action: scale_service
Requires: L2
When: concurrent sessions, cpu saturated
Order: 2
Use this when concurrent sessions exceed the per-pod design limit or the
pods are cpu saturated with the session store healthy.
1. Read the current deployment to get the replica count.
2. Propose doubling the replicas, capped at the service catalog maximum.
3. Request approval; the approver should confirm the campaign calendar, as
   marketing campaigns are the usual cause of session peaks.
4. Scale out and confirm the per-pod session count has fallen below the
   limit.
5. Verify the session error rate is back under 1% before concluding.

## Escalation
Escalate to the digital channels L3 on-call when the session store itself
is unhealthy, when errors persist after both remedies, or when the peak
coincides with a campaign that cannot be paused. Inform the contact centre
whenever customers are being logged out so they can brief their agents.
