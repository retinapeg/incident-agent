---
runbook: RB-GW-001
service: api-gateway
owner: edge-platform
updated: 2026-09-05
---
# API gateway: 502 and 504 responses from upstreams

## Overview
The API gateway terminates TLS for every external channel and routes
requests to the internal services. It is the single entry point for the
mobile app, the customer portal and open banking partners, so a fault here
looks like a total outage from outside even when the upstream services are
healthy. This runbook covers 502 and 504 responses that the gateway itself
generates when it cannot reach or cannot wait for an upstream.

The gateway runs a fixed number of worker processes per pod. Workers can
crash or lose their listeners, in which case the pod keeps running but
serves errors. Separately, during peak traffic the per-worker connection
limit can be reached, and new requests are refused with 502 even though
every upstream is fine.

## Symptom: 502 and 504 responses
Signals: error_rate, p99_latency_ms
The edge dashboard shows 502 or 504 responses above 1% of requests. The
upstream service dashboards show normal error rates, which distinguishes
this incident from an upstream outage. Partners report connection resets.

## Symptom: open banking partner complaints
Signals: error_rate
Open banking partners raise tickets about failed calls before the internal
alerts fire, because their monitoring is stricter than ours. Treat partner
reports of 502s as this incident and confirm on the edge dashboard.

## Diagnosis: crashed workers or exhausted connections
1. Check the worker status panel for each gateway pod. A pod with fewer
   live workers than configured, or a worker reporting that its listener
   has crashed, needs a restart.
2. Pull the gateway ERROR lines. Upstream connect errors against healthy
   upstreams mean the gateway's own networking is the problem.
3. Check the connection count against the configured limit. Workers at the
   limit with queued connections mean the gateway needs more capacity.
4. Confirm the upstream services are healthy before applying any remedy.

## Remedy: Restart the gateway workers
Action: restart_service
Requires: L2
When: upstream connect error, listener crashed
Order: 1
Use this when the logs show an upstream connect error against a healthy
upstream or a listener has crashed in one or more workers.
1. Confirm the upstream services pass their own health checks.
2. Request approval for a rolling restart of the gateway.
3. Restart one pod at a time; the load balancer drains each pod before it
   restarts so partners see no connection resets.
4. Watch the 502 and 504 rate for ten minutes after the last pod is ready.
5. If workers crash again, capture the crash log before the next restart
   and open a problem record with the edge platform team.

## Remedy: Scale out the gateway
Action: scale_service
Requires: L2
When: connection limit reached, worker saturation
Order: 2
Use this when the connection limit is reached or worker saturation is
reported and every worker is healthy.
1. Read the current deployment to get the replica count.
2. Propose doubling the replicas, capped at the service catalog maximum.
3. Request approval; note that the external load balancer picks up new
   pods within a minute.
4. Scale out and confirm the connection count per worker drops below the
   limit.
5. Verify the error rate is back under 1% before concluding.

## Escalation
Escalate to the edge platform L3 on-call when the errors persist after both
remedies, when the external load balancer reports unhealthy targets, or
when the TLS certificates are close to expiry. Inform the open banking
partner manager whenever partners are affected for more than fifteen
minutes, because the regulator expects a notification.
