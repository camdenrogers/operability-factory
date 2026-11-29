# Demo script

From a repo with no observability to a burn-rate alert firing on a real failure, in about 30 minutes.
Everything runs from the UI (`.venv/bin/streamlit run ui/app.py`, http://localhost:8501); the CLI
equivalents are noted for when you want a terminal on screen.

## Before the audience arrives (about 45 minutes ahead)

1. **Start traffic.** Result page → Traffic → 60-90 minutes at 1 req/s → *Start traffic*
   (`opfactory demo traffic services/pcfb --minutes 90`). Burn-rate alerts compare the last hour with the
   last 5 minutes, so they need a baseline of healthy requests; 30-45 minutes is enough.
2. **Check the platform.** Intake → Platform → *Check status*: collector up and rejecting anonymous
   requests (`opfactory platform status`).
3. **Check the service.** Result page → *Verify now*: metrics, traces and logs ✓
   (`opfactory verify services/pcfb`). Open the Grafana dashboard once so it's cached.
4. Have three tabs ready: the UI, the Grafana dashboard, and the service's site.

## The story

| # | Show | Say |
|---|---|---|
| 1 | **Intake** → *Draft with the agent* on a repo (or the saved draft) | "The agent reads the repo and proposes the 2-3 journeys users would notice failing, with its reasons and questions for us. It may only use routes that exist in the code." |
| 2 | **Connections** tab | "Git and Grafana Cloud today; ServiceNow, PagerDuty, the CMDB, Dynatrace and Google Cloud are the next adapters. The engine is vendor-neutral." |
| 3 | **Run** → *Run pipeline* | "Eleven stages, each explaining what it decided and why. Nothing is applied anywhere." Open *Instrument* and *Runbooks* to show the reasoning. |
| 4 | **Review** | Readiness 10 → 95. "One reviewed PR: instrumentation, SLOs, burn-rate alerts, dashboard, runbooks, CI." Open the chart diff: "the agent's Helm edit is accepted only if the chart renders with exactly these changes." |
| 5 | *Approve & open PR* (or show the merged PR) | "The human approval gate. After merge, CI applies the Grafana config with the platform's identity; the service repo holds no credentials." |
| 6 | **Result** → dashboard and SLO status | "Live SLIs from real traffic. Telemetry goes through the central collector; only the platform holds the Grafana token." |
| 7 | **Result** → Fault: 50 % errors, 15 minutes → *Trigger fault* | "Half of the requests now fail, inside the instrumented app, so they count against the SLOs exactly like a real outage." Switch to Grafana: the error panel jumps. |
| 8 | Wait on the **Alerts** board (auto-refreshes) | `pending` after ~5-8 minutes, `firing` ~2 minutes later. Open the runbook link from the alert: "every alert ships with a runbook citing this repo's own procedures." |
| 9 | *Stop fault* → *Verify now* | Readiness verified score rises to 100: telemetry proven, and an alert fired end to end. |

Fill the wait in step 8 with the architecture (README diagram) or the readiness checklist.

## If something stalls

| Symptom | Fix |
|---|---|
| Alert stays `inactive` | Not enough healthy baseline or too little traffic: raise the error rate to 0.9, or traffic to 2 req/s. The 1-hour window needs about 7 % errors. |
| Fault switch says 404 | The fault hook isn't deployed to this environment yet (the PR adding it must be merged and deployed). |
| Fault switch says 401 | The service's `otel-exporter-otlp-headers` secret doesn't hold the current ingest key. |
| SLO status "not enough traffic yet" | Traffic hasn't run long enough; give it 5 minutes. |
| `not-reporting` fires | The backend stopped sending telemetry: check the pod and the ingest key secret (its runbook has the steps). |

## Afterwards

- *Stop fault* (it also ends by itself) and **stop traffic**. The first test service's database is on a
  free tier with limited compute hours; constant traffic keeps it awake.
- Alerts resolve on their own once errors stop; the email notifications show the full fire/resolve cycle.

## Second sample: proving it's generic

Select **bookshelf** (Flask, plain Kubernetes manifests, different repo layout) and run the pipeline: same
stages, same kind of PR, no service-specific code in the engine (`tests/test_generality.py`). A Node
fixture shows how an unsupported language fails cleanly (`tests/fixtures/node-express`).
