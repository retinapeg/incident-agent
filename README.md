# incident-copilot

An AI copilot for a bank's IT-operations team, built as a simulation with the
Python standard library only (3.11+).

Given an incident ticket the copilot reads metrics, logs and runbooks, proposes
a remedy, and either executes it (reads), asks a human to approve it
(reversible changes) or raises a change request (irreversible changes). Every
step lands in a hash-chained audit trail with secrets redacted.

```
python3 -m incident_copilot run INC-2026-1001
python3 -m incident_copilot evals
python3 -m incident_copilot report --out report.html
python3 -m incident_copilot demo --out demo.html
python3 -m unittest discover -v
```

`demo` writes the one-screen interview page: scoreboard, INC-2026-1001 and
ADV-2026-2006 as stage pipelines, audit chain.

Live mode and the payments simulation (`pip install -e ".[live]"`):

```
python3 -m uvicorn incident_copilot.server:app --port 8000   # then open http://localhost:8000
python3 -m incident_copilot run INC-2026-1001 --planner llm   # Claude as the planner (needs ANTHROPIC_API_KEY)
```

The page's "Payments sim" tab is a synthetic bank payment path whose telemetry responds
to what the copilot executes, driven by chat: see `INTERVIEW_HANDOVER.md` and
`docs/SIM_MODEL.md`. `docs/LIVE.md` covers the Claude client and the cost log.

Start with `docs/MAP.md` for the reading order, then `docs/ARCHITECTURE.md`
for the contracts between packages.
