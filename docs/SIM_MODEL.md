# The payments simulation: model, controls, and what responds to what

Everything is synthetic. There are no accounts, no real transactions and no credentials.
The point of the model is that the telemetry moves for a reason you can write down, so an
intervention has a predictable, documented effect, and a wrong intervention has none.

## Scenario

A bank's payment API records each payment in `ledger-db` before confirming it. The
nightly reporting job starts on the database and takes most of its headroom. Payments
start timing out at 400 ms; the client library retries each failed payment with 8 retry
workers; the retries load the database further. Failures climb to over 50 %, p99 latency
pins at 4 s, and payments that exhaust their retries fall into the settlement backlog,
which the operations team must settle by hand.

The runbook's first remedy (L2) caps the retry workers at 2: the storm breaks within a
minute, failures fall to about 10 %, still above the 0.5 % target. The fix (L3) adds two
read replicas: failures return to 0.3 % within a minute and the backlog starts to drain.
Restarting the API discards the retry queue; failures dip for a minute and the storm comes
back, because nothing changed at the database.

## State and update, once per simulated second

| symbol | meaning | start |
|---|---|---|
| λ | offered payment load, TPS: Ornstein–Uhlenbeck noise (5 %) around a 15-minute cycle (±5 %) | 120 |
| W, R | failed payments waiting out a 45 s backoff (W), then queued for a retry worker (R) | 0 |
| Q | settlement backlog: payments that exhausted their retries | 0 |
| B | background database load from the reporting job (the fault) | 0 → 210 |
| k | retry concurrency, the L2 knob; each worker makes 5 attempts/s | 8 |
| C | database capacity, 100 query units/s per replica (the L3 knob) | 400 |

```
ρ   = min(R, 5k)                         retries attempted this second
U   = (λ + 2ρ + B) / C                   utilisation; a retry costs two units (lookup + re-execution)
f   = f₀ + (1 − f₀)·σ((U − 1) / 0.06)    failure fraction, f₀ = 0.002; σ is the logistic function
p99 = 60 ms / (1 − min(U, 0.985))        queueing delay, capped at 4000 ms
W  += λf + ρf/2 − W/45                   new failures and half the failed retries wait out the backoff
R  += W/45 − ρ                           then queue for a worker
Q  += ρf/2 − min(Q, 15·max(0, 1 − U/0.9))   the other half exhaust; settlement drains only with headroom
error_rate = 10 s EMA of (λf + ρf) / (λ + ρ)
```

The feedback loop is `f → W → R → ρ → U → f`. With k = 8, ρ can reach 40/s, which alone
is 20 % of C. With k = 2, ρ ≤ 10/s and the loop cannot sustain itself.

Interventions change inputs, never outputs:

| tool | level | effect in the model |
|---|---|---|
| `set_retry_concurrency(k)` | L2, reversible | caps ρ |
| `scale_database(replicas)` | L3, reversible | raises C |
| `restart_service(payments-api)` | L2, reversible | W, R ← 0; 12 s with f raised by 0.25 (pods cycling) |
| `scale_service(payments-api)` | L2, reversible | nothing: the service is database-bound |
| `rollback_deploy` | L2, reversible | nothing: no release in the last 72 h |
| `purge_queue` | L3, irreversible | never executed; becomes a change request |

## Controls

Pause, resume, reset, speed (1×, 2×, 5×, 10×) and "inject fault" are on the Payments sim
tab and at `POST /api/sim/control`. The clock is a simulation clock: `speed` multiplies
wall time, pause stops it, and the approval timeout (15 simulated minutes) runs on it.

## Reproducibility

The noise is seeded (`Params.seed`, default 7). The same seed with the same interventions
at the same simulated times gives the same trajectory, byte for byte in the logs
(`tests/test_sim.py::test_same_seed_and_interventions_reproduce_the_trajectory`).

## Monitoring and the incident

The simulation tracks how long the SLOs (0.5 % failures, 400 ms p99, 500 in the backlog)
have been breached. After 5 s of breach, "Alertmanager" opens a ticket `PAY-SIM-nnnn`
whose title is the alert rule's annotation; after 60 s of every SLO holding, the incident
is marked resolved. Severity is P1 above 10 % failures or 500 in the backlog, else P2.

## Logs

Log lines are generated from the state every few seconds: lock waits on `ledger-db` above
85 % utilisation, `504 upstream timeout` above 5 % failures, `retry workers saturated`
when ρ is at the pool's maximum, backlog warnings, and a line for every intervention.
They are what `get_logs` returns and what the runbook signatures match against.
