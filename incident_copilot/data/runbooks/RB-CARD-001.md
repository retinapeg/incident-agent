---
runbook: RB-CARD-001
service: card-processor
owner: cards-sre
updated: 2026-09-28
---
# Card processor: authorisation declines spike

## Overview
The card processor answers authorisation requests from the card schemes
for every debit and credit card the bank issues. It runs a rule engine that
decides whether to approve, decline or refer each request. A spike in
declines means customers are turned away at the till, and the schemes fine
the bank when the decline rate stays abnormal for long. This runbook covers
a decline spike that is not caused by a scheme-side outage.

The rule engine is deployed as a versioned bundle alongside the service.
Most decline spikes trace back to a new bundle version. The remaining cases
are the processor itself running out of memory or deadlocking on its
authorisation ledger, which shows as timeouts that the schemes count as
declines.

## Symptom: decline rate above target
Signals: error_rate, p99_latency_ms
The authorisation dashboard shows the decline rate above 0.5% of requests
for five minutes or more. The contact centre receives calls from customers
whose cards were refused. Scheme reports show a rise in issuer-side
declines, not acquirer-side.

## Diagnosis: rule bundle or processor health
1. Note the time the decline rate began to rise.
2. Compare with the deployment timeline for both the processor and the rule
   bundle. A spike that starts with a bundle rollout is almost always the
   bundle.
3. Pull recent ERROR lines. Timeouts with memory warnings or a deadlock on
   the authorisation ledger point at the processor, not the rules.
4. Check whether declines are concentrated on one decision code. A single
   decision code dominating confirms a rule problem.
5. Record the cause before choosing a remedy.

## Remedy: Roll back the rule engine
Action: rollback_deploy
Requires: L2
When: rule engine version, decline regression after deploy
Order: 1
Use this when the declines started with a new rule engine version and are
dominated by one decision code.
1. Read the current deployment to capture the running and previous versions.
2. Confirm with the fraud strategy team that reverting the rules is
   acceptable; they own the risk of the previous version.
3. Request approval for the rollback, citing the decision code and timing.
4. Roll back to the previous version and wait for readiness.
5. Verify the decline rate is back to baseline within ten minutes before
   concluding. Block the bundle in the release pipeline.

## Remedy: Restart the processor
Action: restart_service
Requires: L2
When: OutOfMemoryError, deadlock detected
Order: 2
Use this when the logs show an OutOfMemoryError or a deadlock on the
authorisation ledger and no bundle changed recently.
1. Confirm the authorisation ledger database is healthy on its own panel.
2. Request approval for a rolling restart of the processor.
3. Restart one pod at a time, keeping enough capacity to answer scheme
   requests within their timeout.
4. Watch the decline rate and latency for ten minutes after the last pod is
   ready.
5. If the OutOfMemoryError or deadlock recurs, open a problem record and
   escalate.

## Escalation
Escalate to the cards L3 on-call when the decline rate stays above target
for more than fifteen minutes, when the scheme connection itself is
reporting errors, or when the authorisation ledger database is unhealthy.
Notify the card operations manager whenever declines exceed 2% because the
scheme reporting obligations start at that level.
