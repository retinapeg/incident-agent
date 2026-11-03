"""Tool contracts and the simulated operational world.

``registry`` pairs ``ToolSpec`` contracts with keyword-only handlers and is
the only way the loop reaches a tool. ``metrics``, ``logs``, ``deployments``
and ``runbooks`` provide the read tools over an in-memory world;
``remediation`` provides the change tools and their effects on that world;
``change_requests`` records the irreversible changes the copilot refuses to
execute. Every store is built per run and takes its time from the injected
clock.
"""
