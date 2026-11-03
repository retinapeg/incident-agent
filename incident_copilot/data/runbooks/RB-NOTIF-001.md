---
runbook: RB-NOTIF-001
service: notifications-worker
owner: messaging-platform
updated: 2026-10-15
---
# Notifications worker: queue depth growing

## Overview
The notifications worker consumes the customer messaging queue and sends
push notifications, SMS and e-mail for payments, card transactions and
security events. It is a tier 3 service, but a growing backlog means
one-time passcodes arrive late and customers cannot complete payments, so
a notification incident quickly becomes a payments incident.

The worker runs as a pool of consumers, each holding a partition of the
queue. A growing queue has two causes: the consumer pool is too small for
the message rate, or one or more consumers have stopped making progress
while still holding their partitions.

## Symptom: queue depth above target
Signals: queue_depth, p99_latency_ms
The messaging dashboard shows the queue depth above ten thousand messages
and rising. End-to-end notification latency climbs past the thirty second
target. The passcode delivery success rate on the login funnel falls.

## Diagnosis: not enough consumers or stuck consumers
1. Compare the inbound message rate with the consumer throughput. If every
   consumer is busy and throughput is flat, the pool is too small.
2. Look at the per-consumer lag panel. One partition with lag growing while
   the others are flat means that consumer is stuck.
3. Check consumer heartbeats on the broker. A consumer that has missed its
   heartbeat still holds its partition until the broker rebalances.
4. Check the downstream SMS and push providers; a slow provider causes
   backlog on every consumer and is handled by the provider runbook.

## Remedy: Scale out the consumers
Action: scale_service
Requires: L2
When: queue depth, consumer lag
Order: 1
Use this when queue depth and consumer lag are growing on every partition
and consumers are all healthy.
1. Read the current deployment to get the consumer count.
2. Propose doubling the consumers, capped at the service catalog maximum,
   which matches the number of queue partitions.
3. Request approval for the scale-out.
4. Scale out and confirm the broker has rebalanced partitions across the
   new consumers.
5. Verify queue depth is falling and notification latency is back under
   thirty seconds before concluding.

## Remedy: Restart stuck consumers
Action: restart_service
Requires: L2
When: stuck consumer, heartbeat missed
Order: 2
Use this when one or more consumers are stuck or have missed heartbeats
while the rest of the pool is healthy.
1. Note the partitions held by the affected consumers.
2. Request approval for a rolling restart of the worker.
3. Restart the pods; the broker rebalances the released partitions within
   the session timeout.
4. Watch the per-partition lag panel. The affected partitions should start
   draining within two minutes.
5. If the same consumers stall again, capture a thread dump before the next
   restart and open a problem record.

## Escalation
Escalate to the messaging platform L3 on-call when scaling to the catalog
maximum does not drain the queue, when the broker itself is unhealthy, or
when passcode delivery fails for more than ten minutes. Purging the queue
(purge_queue) discards customer messages and requires a change request;
never run from the copilot. The fraud and payments teams must be notified
whenever security notifications are delayed.
