---
runbook: RB-LEDGER-001
service: ledger-db
owner: ledger-dba
updated: 2026-06-18
---
# Ledger database: replication lag and lock waits

## Overview
The ledger database is the system of record for account balances. It runs
as a primary with two read replicas; the primary takes every posting and
the replicas serve balance enquiries from the channels and the nightly
reporting jobs. Any change to this service is owned by the database
administration team and requires an L3 engineer: the primary is never
restarted by the copilot and a rollback is not permitted on this service.

Incidents here show up as either replication lag (replicas falling behind
the primary so balances look stale) or lock waits on the primary (postings
queueing behind a long transaction). Both degrade every channel at once.

## Symptom: replication lag
Signals: queue_depth, p99_latency_ms
The replication panel shows the replica apply queue growing and the lag
between primary and replica above the five second target. Balance
enquiries return values that do not match recent postings. Reporting jobs
complain about inconsistent snapshots.

## Symptom: lock waits on the primary
Signals: p99_latency_ms, cpu_utilisation
Posting latency climbs and the primary reports sessions waiting on locks.
The payments and card services see slow writes and eventually timeouts.

## Diagnosis: a stuck replica or an exhausted read tier
1. Check the replication status for each replica. One replica lagging while
   the other keeps up means that replica is stuck, usually on a lock wait
   of its own.
2. Check CPU utilisation on the replicas. Both replicas saturated with a
   growing apply queue means the read tier has run out of capacity.
3. Look at the primary lock panel for a long-running transaction. If one
   exists, identify the owning application before touching the database.
4. Confirm backups are not running; a backup on a replica is expected to
   cause short lag and should not be remedied.

## Remedy: Restart the replica
Action: restart_service
Requires: L3
When: lock wait timeout, replication lag
Order: 1
Use this when one replica reports a lock wait timeout or replication lag
that is not clearing on its own. Only the lagging replica is restarted; the
primary is never restarted through this runbook.
1. Identify the lagging replica and confirm the other replica is healthy and
   able to serve the read load alone.
2. Drain the lagging replica from the read load balancer.
3. Request approval for the restart from an L3 engineer other than yourself.
4. Restart the replica and wait for it to rejoin replication.
5. Verify the lag drops below five seconds and the apply queue drains, then
   return the replica to the load balancer.

## Remedy: Add a read replica
Action: scale_service
Requires: L3
When: cpu saturated, read replica exhausted
Order: 2
Use this when the replicas are cpu saturated and the read tier is
exhausted; the apply queue grows on every replica at the same time.
1. Confirm the storage tier has capacity for another replica; the catalog
   maximum for this service is deliberately low.
2. Request approval from an L3 engineer; adding a replica takes the primary
   snapshot and can take over an hour.
3. Add one replica at a time and wait for it to catch up before adding it
   to the load balancer.
4. Verify replica CPU utilisation falls and the apply queue drains.
5. Record the new topology in the configuration management database.

## Escalation
The ledger database is always an L3 matter. If the primary itself is
unhealthy, invoke the database disaster recovery runbook and notify the
head of operations. Any action that could lose postings, such as promoting
a replica, requires a change request and the finance control team's
sign-off; it is never performed by the copilot.
