"""Dynamical model of a bank's payment path under database load and a retry storm.

Everything here is synthetic. No banking data, accounts or real transactions.
The model is small enough to write down (see docs/SIM_MODEL.md) and every
intervention changes the equations' inputs, so the telemetry responds for a reason.

State advanced once per simulated second (dt = 1 s):

  lambda(t)   offered payment load, TPS: an Ornstein-Uhlenbeck process around a
              15-minute cycle (a compressed "trading day")
  W, R        failed payments waiting out their 45 s backoff (W), then queued for a
              retry worker (R); both live in the API's memory
  Q           settlement backlog: payments that exhausted their retries and need
              manual settlement
  B           background database load from the nightly reporting job (the fault)
  k           retry concurrency, the L2 control knob (workers draining R, 5 attempts/s each)
  C           database capacity in query units per second (scaled by replicas, an L3 change)

Per tick:
  rho  = min(R, 5k)                               retry attempts this second
  U    = (lambda + 2*rho + B) / C                 database utilisation (a retry costs
                                                  two query units: lookup + re-execution)
  f    = f0 + (1 - f0) * sigmoid((U - 1.0)/0.06)  failure fraction (timeouts past the knee)
  p99  = 60 ms / (1 - min(U, 0.985))              queueing delay, capped at 4000 ms
  W   += lambda*f + rho*f/2 - W/45                failures wait out a 45 s backoff
  R   += W/45 - rho                               then queue for a retry worker
  Q   += rho*f/2 - min(Q, 15*max(0, 1 - U/0.9))   half of failed retries exhaust and fall
                                                  into the settlement backlog, which only
                                                  drains while the database has headroom
  error_rate = EMA over 10 s of (lambda*f + rho*f) / (lambda + rho)

The storm: more failures -> more retries -> higher U -> more failures. Reducing k caps
rho and breaks the loop (mitigation); adding database capacity lowers U (the fix);
restarting the API only empties R for a moment (no lasting effect).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

DT = 1.0
HISTORY_S = 300
LOG_LINES = 240
MAX_TICKS_PER_ADVANCE = 3600

SERVICES = ("payments-api", "ledger-db")
PAYMENTS = "payments-api"
LEDGER = "ledger-db"
REPORTING_JOB = "nightly-reporting"
DEFAULT_SPEEDS = (1.0, 2.0, 5.0, 10.0)

SLO_ERROR_RATE = 0.005
SLO_P99_MS = 400.0
SLO_BACKLOG = 500.0


@dataclass
class Params:
    """Model constants. Changing one changes the whole trajectory, by design."""

    seed: int = 7
    load_tps: float = 120.0
    load_cycle_s: float = 900.0
    load_cycle_amplitude: float = 0.05
    load_noise_rel: float = 0.05
    load_theta: float = 1 / 20
    db_capacity_per_replica: float = 100.0
    db_replicas: int = 4
    reporting_job_load: float = 210.0
    retry_backoff_s: float = 45.0
    retry_concurrency: int = 8
    retry_rate_per_worker: float = 5.0
    base_failure: float = 0.002
    knee: float = 1.0
    knee_width: float = 0.06
    base_latency_ms: float = 60.0
    max_latency_ms: float = 4000.0
    settlement_drain: float = 15.0
    retry_cost: float = 2.0
    restart_outage_s: float = 12.0


@dataclass
class SimState:
    sim_time: float = 0.0
    tick: int = 0
    load: float = 120.0
    retry_wait: float = 0.0
    retry_queue: float = 0.0
    backlog: float = 0.0
    background_load: float = 0.0
    retry_concurrency: int = 8
    db_replicas: int = 4
    api_replicas: int = 6
    error_rate: float = 0.002
    failure_fraction: float = 0.002
    utilisation: float = 0.3
    p99_ms: float = 86.0
    retry_rate: float = 0.0
    failed_tps: float = 0.0
    restart_until: float = -1.0
    fault_since: float | None = None
    breach_since: float | None = None
    healthy_since: float | None = None
    deployed_at_sim: float = -3 * 86400.0


METRICS: dict[str, tuple[str, ...]] = {
    PAYMENTS: ("tps", "error_rate", "p99_latency_ms", "failed_tps", "retry_queue",
               "retry_concurrency", "settlement_backlog", "cpu_utilisation", "memory_utilisation"),
    LEDGER: ("cpu_utilisation", "utilisation", "background_load", "replicas", "capacity"),
}

BASELINES: dict[tuple[str, str], float] = {
    (PAYMENTS, "tps"): 120.0, (PAYMENTS, "error_rate"): 0.002, (PAYMENTS, "p99_latency_ms"): 86.0,
    (PAYMENTS, "failed_tps"): 0.24, (PAYMENTS, "retry_queue"): 0.0,
    (PAYMENTS, "retry_concurrency"): 8.0, (PAYMENTS, "settlement_backlog"): 0.0,
    (PAYMENTS, "cpu_utilisation"): 0.42, (PAYMENTS, "memory_utilisation"): 0.45,
    (LEDGER, "cpu_utilisation"): 0.28, (LEDGER, "utilisation"): 0.31,
    (LEDGER, "background_load"): 0.0, (LEDGER, "replicas"): 4.0, (LEDGER, "capacity"): 400.0,
}


def sigmoid(x: float) -> float:
    if x < -60:
        return 0.0
    if x > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


class PaymentsSim:
    """The environment. ``advance(seconds)`` moves the simulation clock; the server
    calls it with wall-clock elapsed time times the chosen speed."""

    def __init__(self, params: Params | None = None) -> None:
        self.params = params or Params()
        self.reset()

    # ---- lifecycle ----
    def reset(self, seed: int | None = None) -> None:
        if seed is not None:
            self.params.seed = seed
        p = self.params
        self.state = SimState(load=p.load_tps, retry_concurrency=p.retry_concurrency,
                              db_replicas=p.db_replicas)
        self._rng = random.Random(p.seed)
        self.paused = False
        self.speed = 1.0
        self.history: dict[str, list[tuple[float, float]]] = {}
        self.logs: dict[str, list[str]] = {PAYMENTS: [], LEDGER: []}
        self.events: list[dict[str, Any]] = []
        self.interventions: list[dict[str, Any]] = []
        self._last_log_tick: dict[str, int] = {}
        self._record()
        self._log(PAYMENTS, "INFO", "payments-api 2026.10.30-r2 healthy; 6 replicas ready")
        self._log(LEDGER, "INFO", "ledger-db primary + 4 read replicas; replication lag 0.6 s")

    @property
    def capacity(self) -> float:
        return self.params.db_capacity_per_replica * self.state.db_replicas

    # ---- time ----
    def advance(self, seconds: float) -> int:
        """Advance by ``seconds`` of simulated time (whole ticks); returns ticks run."""
        if self.paused or seconds <= 0:
            return 0
        ticks = min(int(seconds), MAX_TICKS_PER_ADVANCE)
        for _ in range(ticks):
            self._tick()
        return ticks

    def _tick(self) -> None:
        p, s, rng = self.params, self.state, self._rng
        s.tick += 1
        s.sim_time += DT
        # offered load: OU around a slow cycle
        cycle = p.load_tps * (1 + p.load_cycle_amplitude * math.sin(2 * math.pi * s.sim_time / p.load_cycle_s))
        sigma = p.load_noise_rel * p.load_tps * math.sqrt(2 * p.load_theta)
        s.load += p.load_theta * (cycle - s.load) * DT + sigma * math.sqrt(DT) * rng.gauss(0, 1)
        s.load = max(1.0, s.load)
        # retries this second, bounded by the retry workers
        rho = min(s.retry_queue, p.retry_rate_per_worker * s.retry_concurrency)
        restarting = s.sim_time < s.restart_until
        # database utilisation and the failure fraction it implies
        u = (s.load + p.retry_cost * rho + s.background_load) / self.capacity
        f = p.base_failure + (1 - p.base_failure) * sigmoid((u - p.knee) / p.knee_width)
        if restarting:
            f = min(1.0, f + 0.25)  # pods cycling: a quarter of requests hit a pod that is not ready
        p99 = p.base_latency_ms / (1 - min(u, 0.985))
        p99 = min(p.max_latency_ms, p99 * (1 + 0.03 * rng.gauss(0, 1)))
        # queues
        new_failures = s.load * f
        exhausted = rho * f / 2
        released = s.retry_wait / p.retry_backoff_s
        s.retry_wait = max(0.0, s.retry_wait + (new_failures + rho * f - exhausted - released) * DT)
        s.retry_queue = max(0.0, s.retry_queue + (released - rho) * DT)
        drain = min(s.backlog, p.settlement_drain * max(0.0, 1 - u / 0.9))
        s.backlog = max(0.0, s.backlog + (exhausted - drain) * DT)
        # observed metrics
        attempts = s.load + rho
        instant = (new_failures + rho * f) / attempts if attempts > 0 else 0.0
        s.error_rate += (instant - s.error_rate) * (DT / 10)
        s.failure_fraction, s.utilisation, s.p99_ms, s.retry_rate = f, u, p99, rho
        s.failed_tps = new_failures + rho * f
        if s.error_rate > SLO_ERROR_RATE or s.p99_ms > SLO_P99_MS or s.backlog > SLO_BACKLOG:
            s.breach_since = s.sim_time if s.breach_since is None else s.breach_since
            s.healthy_since = None
        else:
            s.healthy_since = s.sim_time if s.healthy_since is None else s.healthy_since
            s.breach_since = None
        self._record()
        self._emit_logs()

    # ---- metrics ----
    def read(self, service: str, metric: str) -> float:
        s, rng = self.state, self._rng
        key = (service, metric)
        if key not in BASELINES:
            raise KeyError(f"unknown metric {metric} for {service}")
        if service == PAYMENTS:
            if metric == "tps":
                return s.load * (1 - s.failure_fraction)
            if metric == "error_rate":
                return s.error_rate
            if metric == "p99_latency_ms":
                return s.p99_ms
            if metric == "failed_tps":
                return s.failed_tps
            if metric == "retry_queue":
                return s.retry_queue + s.retry_wait
            if metric == "retry_concurrency":
                return float(s.retry_concurrency)
            if metric == "settlement_backlog":
                return s.backlog
            if metric == "cpu_utilisation":
                return min(1.0, 0.3 + 0.4 * min(1.0, (s.load + s.retry_rate) / 300) + 0.1 * (s.retry_rate / 40))
            if metric == "memory_utilisation":
                return min(0.98, 0.45 + 0.4 * min(1.0, (s.retry_queue + s.retry_wait) / 2000))
        if service == LEDGER:
            if metric == "cpu_utilisation":
                return min(1.0, 0.85 * min(1.0, s.utilisation) + 0.02)
            if metric == "utilisation":
                return s.utilisation
            if metric == "background_load":
                return s.background_load
            if metric == "replicas":
                return float(s.db_replicas)
            if metric == "capacity":
                return self.capacity
        raise KeyError(f"unknown metric {metric} for {service}")

    def _record(self) -> None:
        t = self.state.sim_time
        for service, names in METRICS.items():
            for metric in names:
                series = self.history.setdefault(f"{service}/{metric}", [])
                series.append((t, round(self.read(service, metric), 6)))
                if len(series) > HISTORY_S:
                    del series[: len(series) - HISTORY_S]

    def series(self, service: str, metric: str, window_s: float = HISTORY_S) -> list[tuple[float, float]]:
        points = self.history.get(f"{service}/{metric}", [])
        start = self.state.sim_time - window_s
        return [point for point in points if point[0] >= start]

    def value_at(self, service: str, metric: str, seconds_ago: float) -> float | None:
        target = self.state.sim_time - seconds_ago
        best = None
        for t, v in self.history.get(f"{service}/{metric}", []):
            if t <= target:
                best = v
            else:
                break
        return best

    # ---- faults and interventions ----
    def inject_reporting_job(self) -> None:
        s = self.state
        if s.background_load > 0:
            return
        s.background_load = self.params.reporting_job_load
        s.fault_since = s.sim_time
        self._event("fault", f"{REPORTING_JOB} started on {LEDGER}: +{s.background_load:.0f} query units/s")
        self._log(LEDGER, "INFO", f"job {REPORTING_JOB} started by scheduler (full table scans on ledger_entries)")

    def clear_reporting_job(self) -> None:
        s = self.state
        if s.background_load == 0:
            return
        s.background_load = 0.0
        self._event("fault_cleared", f"{REPORTING_JOB} finished on {LEDGER}")
        self._log(LEDGER, "INFO", f"job {REPORTING_JOB} finished")

    def set_retry_concurrency(self, concurrency: int) -> dict[str, Any]:
        s = self.state
        before = s.retry_concurrency
        s.retry_concurrency = int(concurrency)
        self._intervention("set_retry_concurrency", PAYMENTS, {"concurrency": int(concurrency)})
        self._log(PAYMENTS, "INFO", f"retry worker pool resized {before} -> {concurrency} (config reload)")
        return {"before": before, "after": s.retry_concurrency}

    def restart_service(self, service: str) -> dict[str, Any]:
        s = self.state
        if service == PAYMENTS:
            flushed = s.retry_queue + s.retry_wait
            s.retry_queue = s.retry_wait = 0.0
            s.restart_until = s.sim_time + self.params.restart_outage_s
            self._log(PAYMENTS, "WARN", f"rolling restart: {flushed:.0f} queued retries discarded with pod memory")
            self._intervention("restart_service", service, {})
            return {"retries_discarded": round(flushed), "rolling_restart_s": self.params.restart_outage_s}
        if service == LEDGER:
            s.restart_until = s.sim_time + 2 * self.params.restart_outage_s
            self._log(LEDGER, "WARN", "replica restart: connections dropped, clients reconnecting")
            self._intervention("restart_service", service, {})
            return {"rolling_restart_s": 2 * self.params.restart_outage_s}
        raise KeyError(service)

    def scale_service(self, service: str, replicas: int) -> dict[str, Any]:
        s = self.state
        if service == PAYMENTS:
            before, s.api_replicas = s.api_replicas, int(replicas)
            self._log(PAYMENTS, "INFO", f"scaled {before} -> {replicas} replicas (database-bound: no change in throughput)")
            self._intervention("scale_service", service, {"replicas": int(replicas)})
            return {"before": before, "after": int(replicas)}
        raise KeyError(service)

    def scale_database(self, replicas: int) -> dict[str, Any]:
        s = self.state
        before, s.db_replicas = s.db_replicas, int(replicas)
        self._log(LEDGER, "INFO", f"read tier scaled {before} -> {replicas} replicas; capacity {self.capacity:.0f} units/s")
        self._intervention("scale_database", LEDGER, {"replicas": int(replicas)})
        return {"before": before, "after": int(replicas), "capacity": self.capacity}

    # ---- logs and events ----
    def _emit_logs(self) -> None:
        s = self.state
        every = 5
        if s.tick % every:
            return
        if s.utilisation > 0.85:
            self._log(LEDGER, "WARN", f"slow query: lock wait {int(400 + 3000 * min(1, s.utilisation - 0.85)):d} ms on ledger_entries; cpu {self.read(LEDGER, 'cpu_utilisation') * 100:.0f}%")
        if s.background_load > 0 and s.tick % 30 == 0:
            self._log(LEDGER, "INFO", f"job {REPORTING_JOB} running: {s.background_load:.0f} query units/s")
        if s.failure_fraction > 0.05:
            self._log(PAYMENTS, "ERROR", f"POST /v1/payments -> 504 upstream timeout after 400 ms (ledger-db); failed {s.failed_tps:.0f}/s")
        if s.retry_rate >= 0.9 * self.params.retry_rate_per_worker * s.retry_concurrency and s.retry_queue > 50:
            self._log(PAYMENTS, "WARN", f"retry workers saturated: {s.retry_rate:.0f} retries/s, queue {s.retry_queue:.0f}, concurrency {s.retry_concurrency}")
        if s.backlog > 100 and s.tick % 20 == 0:
            self._log(PAYMENTS, "WARN", f"settlement backlog {s.backlog:.0f} payments awaiting manual settlement")

    def _log(self, service: str, level: str, message: str) -> None:
        stamp = f"T+{int(self.state.sim_time):05d}s"
        lines = self.logs[service]
        lines.append(f"{stamp} {level:<5} {service} {message}")
        if len(lines) > LOG_LINES:
            del lines[: len(lines) - LOG_LINES]

    def _event(self, kind: str, text: str) -> None:
        self.events.append({"t": self.state.sim_time, "kind": kind, "text": text})

    def _intervention(self, tool: str, service: str, arguments: dict[str, Any]) -> None:
        self.interventions.append({"t": self.state.sim_time, "tool": tool, "service": service, **arguments})
        self._event("intervention", f"{tool} on {service} {arguments or ''}".strip())

    # ---- views ----
    def snapshot(self) -> dict[str, float]:
        return {f"{service}/{metric}": round(self.read(service, metric), 6)
                for service, names in METRICS.items() for metric in names}

    def health(self) -> dict[str, Any]:
        s = self.state
        breaches = []
        if s.error_rate > SLO_ERROR_RATE:
            breaches.append("error_rate")
        if s.p99_ms > SLO_P99_MS:
            breaches.append("p99_latency_ms")
        if s.backlog > SLO_BACKLOG:
            breaches.append("settlement_backlog")
        return {"breaching": breaches, "fault_active": s.background_load > 0,
                "storm": s.retry_rate >= 0.9 * self.params.retry_rate_per_worker * s.retry_concurrency and s.retry_queue > 50}
