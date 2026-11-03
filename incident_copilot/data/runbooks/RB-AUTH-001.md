---
runbook: RB-AUTH-001
service: auth-service
owner: identity-platform
updated: 2026-10-02
---
# Auth service: login failures and token validation errors

## Overview
The auth service issues and validates the tokens every customer and staff
channel presents to the rest of the platform. It signs tokens with keys
published through a JWKS endpoint and keeps a short-lived cache of those
keys in each pod. When validation fails, every downstream API returns 401
and the symptom looks like a platform-wide outage even though only one
service is unwell.

Two causes account for almost every incident on this service. The in-pod
key cache can fail to refresh or become corrupted, in which case a restart
clears it. Or a change to the signing configuration ships with the wrong
issuer or key identifier, in which case the service must be rolled back.

## Symptom: login failures
Signals: error_rate, p99_latency_ms
The login funnel dashboard shows a drop in successful logins and a rise in
401 and 500 responses from the auth service. Customers report being logged
out of the mobile app. Staff channels report "session expired" prompts.

## Symptom: token validation errors downstream
Signals: error_rate
APIs that validate tokens locally report validation failures even for
tokens issued minutes earlier. This points at a key or issuer problem
rather than a login problem; the issuing path may still look healthy.

## Diagnosis: key cache or signing configuration
1. Check the auth service error panel and note when the failures started.
2. Pull the recent ERROR lines. A failed key refresh or a corrupted cache
   logs as a refresh or cache error with the key identifier it expected.
3. Compare with the deployment timeline. If a release changed the signing
   configuration, the logs will show tokens being rejected for a mismatched
   signature or an issuer that downstream services do not trust.
4. Confirm the key management service is reachable from the cluster before
   choosing a remedy; if it is down, this runbook does not apply.

## Remedy: Restart the auth pods
Action: restart_service
Requires: L2
When: JWKS refresh failed, cache corrupted, OutOfMemoryError
Order: 1
Use this when the logs show a JWKS refresh failure, a corrupted key cache
or an OutOfMemoryError and no signing change was released recently.
1. Confirm the key management service is healthy so the fresh pods can
   load keys on start.
2. Request approval for a rolling restart of the auth service.
3. Restart one pod at a time; keep at least two pods validating tokens at
   all times so staff channels do not lose their sessions.
4. Watch the login success rate for ten minutes after the last pod is
   ready. Validation errors should stop within one cache interval.
5. If the refresh failure returns, open a problem record against the key
   management integration.

## Remedy: Roll back the signing change
Action: rollback_deploy
Requires: L2
When: signature mismatch, issuer regression after deploy
Order: 2
Use this when tokens are rejected for a signature mismatch or the issuer
changed with a release.
1. Read the current deployment and capture the previous version.
2. Confirm the previous version still has access to the keys it signed with;
   keys are never removed during an incident.
3. Request approval for the rollback and note that customers will need to
   log in again once it completes.
4. Roll back and wait for every pod to pass readiness.
5. Verify the login success rate and the downstream validation errors.
   Block the defective configuration in the release pipeline.

## Escalation
Escalate to the identity L3 on-call when the key management service is
unreachable, when more than one environment is affected, or when the
failures persist after both remedies. Involve the security operations centre
if tokens are being rejected for a reason nobody can explain, because that
can indicate tampering rather than a fault.
