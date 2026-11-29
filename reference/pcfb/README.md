# Reference output: first test service (milestone 1)

This is the hand-built answer key for onboarding the first test service. It is a **design, not a
deployment**: nothing here has been applied to Grafana and nothing has been changed in the service's
repo. The first real onboarding will be done by the factory itself once the MVP runs. Milestone 2 turns
this into templates; [the template map](#template-map-for-milestone-2) lists what becomes a parameter.

| File | What it is | Checked with |
|---|---|---|
| [service.yaml](service.yaml) | The manifest the Manifest stage should produce | Read-through |
| [openslo.yaml](openslo.yaml) | Vendor-neutral SLOs (OpenSLO v1) | YAML parse |
| [terraform/](terraform/) | Grafana folder, contact point, 3 SLOs, 7 alert rules, dashboard | `terraform validate` + `fmt` against grafana provider 4.55; rendered thresholds, queries and dashboard JSON |
| [runbooks/](runbooks/) | 2 of the 7 runbooks, as examples of the template's output | Read-through |
| This file | The code and config changes the PR would make, readiness score, assumptions | — |

## 1. What the PR would change in the service repo

One PR, branch `operability/onboard`, all files under `operability/` plus the minimum code changes.

### Instrumentation (Python language pack, zero-code)

| File | Change |
|---|---|
| `backend/requirements.txt` | Add `opentelemetry-distro`, `opentelemetry-exporter-otlp-proto-http`, and instrumentations for `fastapi`, `sqlalchemy`, `httpx`, `logging`, `system-metrics`. Versions pinned by the pack's version table, not chosen at random. |
| `backend/Dockerfile` | `CMD ["opentelemetry-instrument", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]` (same command, wrapped) |
| `deploy/charts/.../_helpers.tpl` (`backendEnv`) | `OTEL_*` settings below, shared by the API and the refresh CronJob |
| `deploy/charts/.../cronjob.yaml` | Wrap the command: `[opentelemetry-instrument, python, -m, app.cli, refresh]`; `OTEL_SERVICE_NAME=pcfb-refresh` |
| `deploy/charts/.../externalsecret.yaml` | Add `OTEL_EXPORTER_OTLP_HEADERS`, built with an ESO template from the `grafana-otlp-token` secret: `Authorization=Basic base64(<instance id>:<token>)` |
| `deploy/charts/.../values.yaml` | `otel.endpoint` (non-secret) |
| `docker-compose.yml` | Same `OTEL_*` variables, read from the developer's `.env`, so local runs can export too (off by default) |
| `CODEOWNERS` | `/operability/ @<owner>` (the repo has none; adds 5 readiness points) |

Environment variables:

```
OTEL_SERVICE_NAME=pcfb-backend
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<env>,service.version=<image tag>
OTEL_EXPORTER_OTLP_ENDPOINT=<profile: otlp endpoint>
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_HEADERS=<from secret store>
OTEL_SEMCONV_STABILITY_OPT_IN=http            # stable metric names: http.server.request.duration (s)
OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
OTEL_LOGS_EXPORTER=otlp
OTEL_METRIC_EXPORT_INTERVAL=60000             # also the heartbeat interval
OTEL_PYTHON_FASTAPI_EXCLUDED_URLS=api/health  # probes don't count as traffic
```

Why it fits this deployment: the root filesystem is read-only and processes run as non-root, and
zero-code instrumentation needs neither. Egress to the internet is allowed, so the SDK exports
straight to Grafana Cloud (no collector, which would need a larger node here).

### Operability files

```
operability/
  service.yaml               manifest (from the Manifest stage, human-edited in Review)
  openslo/*.yaml             one SLO per file
  terraform/                 versions.tf, variables.tf, main.tf, alerts.tf, dashboard.tf
  runbooks/<alert>.md        one per alert (7)
  readiness.json             before/after score with each check's evidence
.github/workflows/operability.yml
```

### CI workflow (`operability.yml`)

Follows the repo's existing conventions (`ci.yml`, `deploy.yml`): same pinned actions, workload identity
login, token masking, and the same "check the comment for tokens before posting" step.

- **Pull request:** `terraform fmt -check`, `validate`, `plan` with the planner identity; plan posted as a PR comment.
- **Push to main:** `terraform apply` with the deployer identity.
- Secrets read at run time from Secret Manager: `ci-grafana-sa-token` (Editor role), `alert-email`.
  Passed as `GRAFANA_AUTH` and `TF_VAR_alert_email`; masked before anything else runs.

### Prerequisites the PR description lists (manual, one time)

1. Create Secret Manager entries `grafana-otlp-token`, `ci-grafana-sa-token`, `alert-email`
   (added in `infra/platform/secrets.tf` → `external_secrets`), then store values with the `put` helper from `docs/platform.md`.
2. Confirm the planner identity can read `ci-grafana-sa-token` (the deployer can already read every secret).

The factory can't do these: they need a human with access to the secret store.

## 2. Alerts

| Alert | Fires when | Window pair | Threshold |
|---|---|---|---|
| `predict-availability-fast-burn` | 14.4× budget burn | 1h and 5m | 5xx ratio > 7.2% |
| `predict-availability-slow-burn` | 6× | 6h and 30m | > 3% |
| `predict-latency-fast-burn` | 14.4× | 1h and 5m | > 72% slower than 500 ms |
| `predict-latency-slow-burn` | 6× | 6h and 30m | > 30% |
| `browse-availability-fast-burn` | 14.4× | 1h and 5m | > 7.2% |
| `browse-availability-slow-burn` | 6× | 6h and 30m | > 3% |
| `not-reporting` | no telemetry for 10 min | — | heartbeat absent |

- SLO resources are created with Grafana's built-in alerting **off**; the rules above are explicit so they
  port to other backends and carry `runbook_url`.
- Rules use per-rule `notification_settings`, so the stack's shared notification policy is never overwritten.
- `no_data_state = OK` on burn alerts (quiet periods aren't outages); outages come from `not-reporting`.
- Spot preemptions show up as `not-reporting`, not as spent error budget. That's deliberate: the SLOs
  measure the service's behaviour when it's running; server health is a separate signal.

## 3. Readiness score

| Check | Weight | Before | Projected after | Evidence |
|---|---|---|---|---|
| Traces exported | 10 | 0 | 10 → verify | OTel distro + FastAPI/SQLAlchemy/httpx |
| Metrics exported | 10 | 0 | 10 → verify | HTTP server/client + process metrics |
| Logs exported | 5 | 0 | 5 → verify | logging instrumentation |
| SLO for every measurable journey | 15 | 0 | 15 | 3 SLOs, 2 of 3 journeys (freshness not measurable) |
| Burn-rate alerts for every SLO | 10 | 0 | 10 | 6 rules |
| Every alert has a runbook | 10 | 0 | 10 | 7/7 |
| Service dashboard | 10 | 0 | 10 | golden signals + SLO status |
| Heartbeat / absence alert | 5 | 0 | 5 | `not-reporting` |
| Owner recorded (CODEOWNERS) | 5 | 0 | 5 | added |
| Health endpoint with probes | 5 | 5 | 5 | `/api/health`, startup/readiness/liveness |
| Deployed by CI/CD | 5 | 5 | 5 | GitHub Actions + ArgoCD |
| Alerting proven end to end | 5 | 0 | 0 | needs fault-injection demo |
| Contact point configured | 5 | 0 | 5 | email |
| **Total** | **100** | **10** | **95 (projected)** | |

The three telemetry rows are "projected" until `opfactory verify` sees data after deploy. The fault-injection
demo earns the last 5. Weights are a profile setting.

## 4. Assumptions to verify on the first live run

These can't be confirmed without sending real telemetry. Each becomes a check in the language pack's
verify step or in `opfactory verify`.

1. **Label names in Grafana Cloud.** Queries assume the OTLP gateway maps `service.name` → `job` (no
   `service.namespace` set) and promotes `deployment.environment.name` → `deployment_environment_name`.
   If the environment isn't promoted, filter with a join on `target_info` instead.
2. **Metric names.** ✅ *Verified 2026-11-28* for FastAPI and Flask with SDK 1.45.2 / 0.66b2
   (`tests/test_python_pack.py::test_metric_contract`): `http_server_request_duration_seconds_{bucket,count}`
   with `http_route` (the framework's route template), `http_response_status_code`, `http_request_method`.
   Still open: `http_client_request_duration_seconds_*` with `server_address`; `process_cpu_time_seconds_total`.
3. **Bucket boundary.** ✅ *Verified*: `le="0.5"` exists by default. Grafana Cloud formats integer bounds as
   `1` (Go), not `1.0` (Python exporter); the adapter writes the Grafana form.
4. **Heartbeat.** `target_info` is written on every metrics export, so it disappears when the process
   stops. Short-lived processes (the refresh job) export only at exit and are excluded from it.
5. **Prometheus data source UID** is `grafanacloud-prom` (a profile setting).

Mitigation before the live run: the Python pack's verify step runs the instrumented app locally against
an OTel Collector with a Prometheus exporter, which applies the same OTLP → Prometheus name translation,
and checks that every metric and label the queries use exists.

## 5. Deferred

- **Freshness journey:** needs a custom metric from the refresh job (model age). The factory reports it
  as a recommendation instead of inventing an SLO it can't measure.
- **Frontend (browser) telemetry:** out of scope for the MVP.
- **Prod:** same module with `environment = prod`, after the demo on test.

## Template map for milestone 2

What was hand-written above, and where each value will come from.

| Value in the reference | Becomes | Source |
|---|---|---|
| `pcfb-backend`, `pcfb-refresh` | `service.name`, process names | Manifest (intake → LLM draft → human edit) |
| `camdenrogers`, `tier-2` | owner, tier | Intake |
| Routes `/api/predict`, `/api/(rankings\|teams\|model)` | journey route matchers | Manifest journeys |
| 0.995 / 0.95 / 0.5 s | SLO targets and latency threshold | Profile defaults by tier, overridable per journey in the manifest |
| 28d window | SLO window | Profile |
| 14.4×/1h/5m, 6×/6h/30m, `for` durations | burn-rate policy | Profile (validated: factor × (1 − target) < 1) |
| `test` | environment | Intake (per run) |
| `grafanacloud-prom`, OTLP endpoint | data source UID, endpoint | Profile (backend settings) |
| Alert email | contact point address | Profile, **by secret reference only** |
| GCS bucket + prefix, workload identity, secret names | Terraform backend and CI auth | Deploy-target adapter (detected: GitHub Actions + GCP) |
| Helm `_helpers.tpl`, CronJob, ExternalSecret edits | where env vars and secrets are injected | Deploy-target adapter (detected: Helm + External Secrets) |
| `requirements.txt`, Dockerfile `CMD` wrap | instrumentation code change | Language pack (detected: Python + uvicorn) |
| Runbook "likely causes" rows | dependency-specific causes | Manifest dependencies + LLM, from a fixed runbook template |
| Runbook commands (`kubectl`, `env/test`) | operational commands | Deploy-target adapter + repo docs (LLM, reviewed) |
| `runbook_base_url` | runbook links | Repo URL + default branch from intake |
| Dashboard layout | fixed | Template (same for every service) |
| Readiness weights | checklist weights | Profile |
