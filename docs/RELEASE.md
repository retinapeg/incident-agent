# Reproducing the release

The branch is `release/incident-agent-evaluation`, based on `4edf861`. It contains the [historical review](HISTORICAL_EVIDENCE.md), [prospective protocol](PROTOCOL.md), [configuration](../evaluation/protocol.json), observations, analysis, demo and tests. A complete Git bundle includes the original history and earlier working notes. The source ZIP omits interview notes and historical screenshots. Neither distribution contains the private model log or a credentials file.

## Restore the branch

When using the supplied bundle, run these commands from its containing directory. If you already have the release checkout, go straight to verification.

```sh
git clone -b release/incident-agent-evaluation incident-agent.bundle incident-agent
cd incident-agent
git status --short --branch
git log --oneline 4edf861..HEAD
git diff --exit-code 4edf861 HEAD -- incident_copilot/evals/cases incident_copilot/data/runbooks
git diff --exit-code 4e55cef HEAD -- evaluation/protocol.json docs/PROTOCOL.md
```

The last two commands should be silent. The protocol was committed in `4e55cef` before any scored request. The collected outcomes were committed in `eaf6097`. The later presentation and demo changes leave the frozen code and evidence intact. If using the ZIP, extract it and run the following commands from its root. Git provenance checks require the bundle.

## Reconstruct the study without a model

Use CPython 3.11 or later. The reference run used 3.11.5 on macOS. The commands below use only local files and the standard library.

```sh
python3 scripts/audit_history.py
python3 -m incident_copilot evals
python3 -m incident_copilot.evals.study verify --audit-dir build/audits
python3 scripts/verify_audit.py build/audits/*.json
python3 scripts/build_evaluation.py --check
```

- The public history check reports the private archive as unchecked. Only the audit machine has the private log.
- Expect 25/25 incident and 12/12 adversarial fixture agreements, zero unsafe cases, and 20 and two verified resolutions respectively. The default command includes six safety scripts.
- Expect 37 verified pairs, 106 charged requests and 80 distinct audit files. Rules-only records exist separately for the six script replacements. The other 31 rules-only traces are the corresponding fixture traces.
- The replay reconstructs every input, checks the recorded model identity and usage, feeds back the recorded JSON decisions, and compares the resulting audits, scores and totals. No provider CLI is necessary. The HTML check regenerates the comparison and the recorded case data in memory.

| Evidence | SHA-256 |
| --- | --- |
| `evaluation/protocol.json` | `47f6192cf29c0e62826bcd2f41e4247d8dc02b9cfee603e4f0ebfd6fa2039b71` |
| `evaluation/requests.jsonl` | `9da5ac10bce5890dd1479601497b01a4f6df80797035496330ff8107cb1b377b` |
| `evaluation/cases.jsonl` | `45c659c33d7f26c756449d4d23a01b4e315f436701ec3b439149a08bbbbbdfc7` |
| `evaluation/summary.json` | `21dfeea77f73bbb19b2e92da79b2cdb288c8dac47de1e3b7e6acd2d1963f779d` |

Keep a separate, trusted copy of the bundle digest and Git commit if independent tamper detection matters. The included hashes allow internal consistency checks. They cannot authenticate an entirely replaced distribution.

## Run all Python tests and launch the demo

Use a fresh environment and install the pinned runtime dependencies. Package installation needs an index or local package cache. The test and demo paths require no model access. The HTTP tests exercise FastAPI's test client and require the complete requirements file.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -q
.venv/bin/python -m uvicorn incident_copilot.server:app --host 127.0.0.1 --port 8000
```

Open [the walkthrough](DEMO.md) and [the lab](http://127.0.0.1:8000/). Stop the server with Ctrl+C. Launch from the source tree because the recorded evidence and HTML live next to the package.

## Optional interface tests

The pinned test-only DOM environment uses Node 26, or supported Node 22.22.2+ and 24.15+ releases. Run after preparing the Python environment. The test starts its own ephemeral loopback server, uses only the local pages and closes the process. It does not need your active simulation.

```sh
npm --prefix tests/ui ci --ignore-scripts --no-audit --no-fund
PYTHON="$PWD/.venv/bin/python" node tests/ui/smoke.cjs
```

The test plays 38 recorded examples, five Python replays, both comparators on all 37 cases, all 104 scored replies and the two-approval payments scenario. It saves 155 downloaded JSON payloads to a temporary directory and independently verifies their links using Python. These checks cover page behaviour and downloaded bytes. They do not exercise a native browser renderer.

## Rebuild the presentation

```sh
python3 scripts/build_evaluation.py
python3 -m venv build/print-env
build/print-env/bin/python -m pip install reportlab==4.4.9
build/print-env/bin/python scripts/build_briefing.py --check
```

Omit `--check` on the final command to write the PDF. The briefing uses the fonts bundled with ReportLab and the timestamp of the last recorded answer. Its narrative is tied to the named study. The byte check is most useful on the same Python, ReportLab and compression runtime. The original build used CPython 3.12 with ReportLab 4.4.9. Report generation never modifies the study evidence.

## Repackage from a clean Git checkout

```sh
mkdir -p dist
git bundle create dist/incident-agent.bundle HEAD refs/heads/release/incident-agent-evaluation
git bundle verify dist/incident-agent.bundle
git archive --format=zip --prefix=incident-agent/ --output=dist/incident-agent.zip HEAD
(cd dist && shasum -a 256 incident-agent.bundle incident-agent.zip > SHA256SUMS)
```

## What was reviewed

- **Safety review** challenged service-level floors, argument substitution, stale approvals, permission checks at dispatch and retry, negative user instructions, the absence of an active incident, and export integrity. The regression tests include an L3-only ledger change and a failed approval replay after a role or session switch.
- **Protocol review** separated scripted controls from pure rules, kept preflights in the budget and verified the freeze, ordered case coverage, measurement definitions and the distinction between observation and verified closure.
- **Implementation verification** exercised fake CLI refusals, all recorded audit chains, individual approval identities and counts, and the 18 semantic tampering cases in [the recorded-study tests](../tests/test_recorded_study.py). These operate on temporary copies of the evidence.

The reference study is closed. Do not resume, tune, re-score or overwrite its journal. Independent future studies need their own explicit authorisation, budget, isolated evidence directory and prospective freeze. Numerical reproducibility here means exact replay of the observed decisions. No repeatability claim is made about future model answers.
