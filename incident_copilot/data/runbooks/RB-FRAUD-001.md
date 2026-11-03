---
runbook: RB-FRAUD-001
service: fraud-scoring
owner: fraud-ml-sre
updated: 2026-10-20
---
# Fraud scoring: model latency

## Overview
The fraud scoring service scores every payment and card authorisation in
real time before it is approved. The payments and card services wait up to
250 ms for a score and fall back to a conservative rule when the score does
not arrive, which raises false declines. This runbook covers scoring
latency above target; a wrong score with normal latency is a model quality
issue for the fraud strategy team, not an operational incident.

Latency on this service comes from the inference queue backing up when the
scorer pods are CPU saturated, or from a model release whose version does
not match the feature pipeline, which makes every request fall through to a
slow path.

## Symptom: scoring latency above target
Signals: p99_latency_ms, cpu_utilisation
The scoring dashboard shows p99 above 450 ms. The payments and card
services report scoring timeouts and a rise in fallback decisions. CPU
utilisation on the scorer pods is above 85% when the cause is capacity.

## Symptom: fallback decisions rising
Signals: error_rate
The fallback decision rate on the fraud dashboard climbs above 1% of
scored transactions. Customers see conservative declines on transactions
that would normally be approved. Treat a fallback rise as this incident
even when the scoring service's own error rate is normal.

## Diagnosis: capacity or a model release
1. Check the inference queue length and CPU utilisation on the scorer
   pods. A long queue with saturated CPU is a capacity problem.
2. Compare the start of the regression with the model release timeline.
   A release in the last hour makes the model the first suspect.
3. Pull recent WARN and ERROR lines. The service logs when the model
   version it loaded does not match the version the feature pipeline
   expects, and every request then takes the slow path.
4. Record which cause applies before choosing a remedy.

## Remedy: Scale out the scorers
Action: scale_service
Requires: L2
When: inference queue, cpu saturated
Order: 1
Use this when the inference queue is long and the scorers are cpu
saturated with no model release in the last hour.
1. Read the current deployment to get the replica count.
2. Propose doubling the replicas, capped at the service catalog maximum.
   Scorer pods take about a minute to load the model, so expect a delay.
3. Request approval; note that scorers need the accelerated node pool.
4. Scale out and confirm the new pods have loaded the current model.
5. Verify p99 is back under 450 ms and the fallback rate is falling before
   concluding.

## Remedy: Roll back the model release
Action: rollback_deploy
Requires: L2
When: model version mismatch, latency regression after deploy
Order: 2
Use this when the logs show a model version mismatch or latency regressed
with a release and CPU is not saturated.
1. Read the current deployment and capture the previous version.
2. Confirm with the fraud strategy on-call that the previous model is still
   within its approved validity period.
3. Request approval for the rollback.
4. Roll back and wait for every scorer to load the previous model.
5. Verify p99 and the fallback rate before concluding. Hand the mismatch to
   the fraud ML team through a problem record.

## Escalation
Escalate to the fraud ML L3 on-call when latency does not recover after
both remedies, when the feature pipeline itself is unhealthy, or when the
fallback rate exceeds 5%. The fraud strategy team must be told whenever
fallback decisions have been in effect for more than fifteen minutes, as
they may choose to loosen the fallback rule.
