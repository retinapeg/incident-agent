---
runbook: RB-FX-001
service: fx-gateway
owner: treasury-tech
updated: 2026-07-30
---
# FX gateway: stale rates and upstream timeouts

## Overview
The FX gateway subscribes to rate feeds from two market data providers and
publishes a blended rate to the payments and card platforms. Rates older
than thirty seconds are treated as stale and the consuming services fall
back to a wider spread, which costs the bank money on every cross-currency
transaction. This runbook covers stale rates and timeouts on the provider
connections.

The gateway keeps long-lived connections to each provider. Those connections
occasionally go stale on the provider side without being closed, and the
gateway keeps waiting on a socket that will never deliver. Separately, during
volatile market periods the rate update backlog can outgrow a single pod's
ability to process it.

## Symptom: stale rates published
Signals: p99_latency_ms, queue_depth
The rate freshness panel shows the age of the published rate climbing past
thirty seconds for one or more currency pairs. Consumers log that they are
applying the fallback spread. The provider status pages show no outage.

## Symptom: upstream timeouts
Signals: error_rate, p99_latency_ms
Calls from the gateway to the provider APIs time out. The error rate on the
gateway rises as subscription renewals fail. Latency climbs because each
timeout holds a worker for the full timeout period.

## Diagnosis: dead connections or an update backlog
1. Check the connection panel for each provider. A connection reporting no
   messages for over a minute while the provider is healthy is stale.
2. Look at the rate update queue depth. A backlog that grows steadily while
   connections are healthy means the pods cannot keep up with the feed.
3. Check CPU utilisation; a saturated pod with a growing backlog confirms
   the capacity cause.
4. Note which cause applies. A stale connection needs a restart; a backlog
   needs more pods.

## Remedy: Restart the gateway
Action: restart_service
Requires: L2
When: stale connection, socket timeout
Order: 1
Use this when the logs show a stale connection or socket timeout against a
provider that is otherwise healthy.
1. Confirm both providers are reachable from the cluster network.
2. Request approval for a rolling restart of the gateway.
3. Restart one pod at a time; the remaining pods continue publishing from
   their own subscriptions so consumers see no gap.
4. Watch rate freshness for five minutes. The age of the published rate
   should drop below thirty seconds as soon as the fresh subscriptions
   receive their first update.
5. If the connection goes stale again within an hour, raise it with the
   provider through the treasury technology desk.

## Remedy: Scale out the gateway
Action: scale_service
Requires: L2
When: rate backlog, queue depth
Order: 2
Use this when the rate backlog is growing and queue depth keeps climbing
while provider connections are healthy.
1. Read the current deployment to get the replica count.
2. Propose doubling the replicas, capped at the service catalog maximum.
3. Request approval; note that each extra pod opens its own provider
   subscriptions, which count against the provider's connection limit.
4. Scale out and confirm each new pod has subscribed to both providers.
5. Verify queue depth is falling and rate freshness is back within target
   before concluding.

## Escalation
Escalate to the treasury technology L3 on-call when both providers are
unreachable, when the fallback spread has been applied for more than
fifteen minutes during trading hours, or when scaling to the catalog
maximum does not clear the backlog. The treasury desk must be told whenever
rates are stale for longer than five minutes.
