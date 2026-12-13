# Local lab and model access

## Run a demonstration without inference

From the checkout root with Python 3.11 or later, start one local server.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn incident_copilot.server:app --host 127.0.0.1 --port 8000
```

Follow the [demo guide](DEMO.md). The server uses the checkout's `lab/` and `evaluation/` directories. Do not load a credentials file. The old SDK planner, alternate-model fallback and conversational provider switches have been retired from the application.

| Surface | What runs |
| --- | --- |
| `/` | Step or play a packaged deterministic case. Python rebuilds the world and replays prior proposals up to the next decision. Recorded mode uses the saved fixture traces. |
| `/#sim` | A single shared, seeded payments world, rules-based chat, role-play requesters and separate named approval buttons. Every reset replaces the session. |
| `/evals` | The original, rules-only and model-backed results, exact recorded decisions and audit downloads. No provider activity. |
| `GET /api/health` | The server reports model access disabled. Supplying a model to `/api/start` or enabling a provider in the payments controls is refused. |
| `GET /api/cases` | Only packaged case labels, IDs, roles and planner types. The HTTP replay accepts known IDs. |
| `GET /api/evals` | Fresh deterministic fixture scoreboard. |
| `GET /api/calls` | The released study summary with timing and usage aggregates. The private historical log is never opened by the server. |
| `GET /api/chat/audit` | The current full redacted session snapshot from genesis. Save raw JSON to preserve numbers such as `1.0` in the hashed material. |

The local interface can switch identities so one demonstrator can exercise the workflow. It has no authenticated users, multi-tenant isolation or durable storage. Keep it loopback-only. The two shareable static pages need neither Python nor a server for recorded playback.

## Subscription experiment

The only provider-backed path used for the release was the explicit study command. [ClaudeCode](../incident_copilot/subscription.py) checks a first-party individual subscription, an absent API key source, the CLI version and exact model label. It passes a redacted state via standard input in a fresh directory with a restricted environment. The CLI has no tools, MCP servers, browser, project instructions or persistent session. Responses require a single message identity, matching model usage, accepted plan status, no overage and bounded output.

[AdvisoryPlanner](../incident_copilot/core/advisory.py) decodes a narrow JSON action, with at most four model decisions per case. Name, scope, arguments, policy, approval, execution and verification remain in deterministic code. A separate [journal](../incident_copilot/evals/journal.py) persists a charge before each invocation. [Study replay](../incident_copilot/evals/study.py) uses recorded decisions and reconstructs every model input without invoking the CLI.

This experiment is complete. All [release commands](RELEASE.md) run offline after local dependencies are present. The first preflight lacks the later billing metadata. The second and all 104 scored calls include the stricter checks. See the [frozen protocol](PROTOCOL.md) for exact bounds and the [report](EVALUATION.md) for the request accounting and limits of the study.
