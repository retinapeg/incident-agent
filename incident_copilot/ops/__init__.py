"""Operational plumbing shared by every run: clock, budget, retries, config.

Nothing in this package touches the wall clock, the network or global
state. Each run builds its own ``SimulatedClock`` and ``Budget`` from a
``CopilotConfig``, and ``retry_call`` models backoff by advancing that
clock, so latency and cost are reproducible from one run to the next.
"""
