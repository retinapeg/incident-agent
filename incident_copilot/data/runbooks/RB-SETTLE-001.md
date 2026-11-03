---
runbook: RB-SETTLE-001
service: batch-settlement
owner: settlement-ops
updated: 2026-08-08
---
# Batch settlement: nightly batch stalled

## Overview
The nightly settlement batch nets the day's card and payment transactions
and produces the files the bank sends to the clearing houses before the
04:00 cut-off. The batch is a sequence of steps run by a batch runner;
each step must complete before the next starts. A stalled batch that misses
the cut-off means the bank settles a day late and pays interest to the
schemes, so this service is treated as tier 2 with an L3 remedy level.

A stall has two usual causes. A step can get stuck waiting on a resource
and stop sending heartbeats to the scheduler, in which case the runner must
be restarted and the step resumed from its checkpoint. Or a release of the
batch code fails a step that used to pass, which is fixed by rolling back
to the previous release and re-running the step.

## Symptom: batch not progressing
Signals: queue_depth, p99_latency_ms
The batch dashboard shows the current step running past its expected
duration with no progress counter movement. The remaining step queue is
not draining. The scheduler raises a missed heartbeat alert for the runner.

## Diagnosis: a stuck step or a failing release
1. Open the batch dashboard and identify the current step and how long it
   has been running against its expected duration.
2. Check the runner heartbeat. A stuck job with no heartbeat for more than
   five minutes needs the runner restarted.
3. Check whether the batch code was released today. A step that fails
   immediately after a release, or a file checksum that does not match the
   expected value, points at the release.
4. Confirm the settlement database and the file transfer gateway are
   healthy; a stall caused by either is handled by their own runbooks.
5. Record the current step and its checkpoint before any remedy.

## Remedy: Restart the batch runner
Action: restart_service
Requires: L3
When: stuck job, heartbeat missed
Order: 1
Use this when the runner reports a stuck job or its heartbeat is missed and
no release went out today.
1. Confirm the stuck step has a valid checkpoint; steps without checkpoints
   must be re-run from the start and need the settlement operations manager
   informed first.
2. Request approval for the restart from an L3 engineer other than yourself.
3. Restart the runner. It resumes the current step from its checkpoint.
4. Watch the progress counter for five minutes; it should move within one
   scheduling interval.
5. If the job sticks again on the same step, escalate rather than restart a
   second time.

## Remedy: Roll back the batch release
Action: rollback_deploy
Requires: L3
When: step failure after deploy, checksum mismatch
Order: 2
Use this when a step fails after a release or a checksum mismatch is
reported on a file the step produced.
1. Read the current deployment and capture the previous version.
2. Confirm with the settlement operations manager that the previous
   version's file format is still accepted by the clearing houses.
3. Request approval for the rollback from an L3 engineer.
4. Roll back and re-run the failed step from its checkpoint.
5. Verify the step completes and the file checksums match before concluding.
   Block the release in the pipeline until the owning team has a fix.

## Escalation
Escalate to the settlement operations manager and the L3 on-call as soon as
the projected completion time passes 03:00, because the clearing house
cut-off is 04:00 and a late file needs manual submission. Any step that
would resend a file already accepted by a clearing house requires a change
request and the finance control team's sign-off.
