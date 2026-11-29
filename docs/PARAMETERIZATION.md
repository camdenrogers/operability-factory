# From reference to templates (milestone 2)

Milestone 1 hand-wrote the output for the first test service ([reference/pcfb/](../reference/pcfb/)).
Milestone 2 turned it into templates. This is the list of every service-specific value in the reference,
what it became, and why.

## Where values come from now

| In the reference | Now | Source | Why |
|---|---|---|---|
| `pcfb-backend` | `service` | Intake `name` | It's the OTel `service.name`, the Prometheus `job`, and the prefix of every resource name. |
| `camdenrogers`, `tier-2` | `owner`, `tier` | Intake (`owner`, `criticality`); human-editable in service.yaml | Owners and criticality are business facts the repo can't tell us reliably. |
| `test` | `environment` | Intake `environment` | One run per environment; it's in every selector, name and state prefix. |
| `/api/predict`, `/api/(rankings\|teams\|model)` | Route matchers | Journeys (intake or edited service.yaml) | Journeys are business decisions. Routes are checked against routes found in the code. |
| Hand-written regex `/api/(rankings\|teams\|model)` | Generated, escaped alternation | `promql.route_matchers` | Route templates contain regex characters (`{id}`, `.`); escaping by hand is error-prone. |
| `0.995` / `0.95` / `0.5 s` | Targets and latency threshold | Profile tier defaults, overridable per journey | Consistent targets across a client's services; exceptions are explicit. |
| `28d` | SLO window | Profile `slo_window` | An engagement-wide policy. |
| `14.4x 1h/5m`, `6x 6h/30m`, `for` | Burn-rate policy | Profile `burn_rates` | Policy, not per service. **Validated** so a factor that can never fire for a target is rejected. |
| `0.0720` thresholds | Computed `factor × (1 − target)` | Alerts stage | Derived, never typed. |
| `grafanacloud-prom`, OTLP endpoint | Data source UID, endpoint | Profile `backend.grafana` (endpoint from `.env` via `${VAR}`, non-secret only) | Per Grafana stack, shared by all services. |
| Alert email | Contact point address | Terraform variable fed by CI from the secret store; profile names the secret | Personal data never enters a repo. |
| GCS bucket + `operability/pcfb-backend/test` | Terraform backend | Intake `terraform_backend`; prefix gets `<service>/<environment>` appended | State location is per organisation; the suffix keeps services apart. |
| `https://github.com/.../blob/main/operability/runbooks` | Runbook base URL | Derived from the repo URL (`blob/HEAD` = default branch) | Works for any GitHub repo without knowing its default branch. |
| Python 3.12, FastAPI, uvicorn, `app.main:app` | Runtime | Python pack `detect` (requirements, Dockerfile, code) | Detected, never assumed. |
| Postgres, CFBD API | Dependencies | Python pack (driver packages; hostnames in non-docstring string literals) | Feed runbook causes and dashboard dependency panels. |
| `/api/health` | Health endpoint, excluded from telemetry | Python pack (route named health/healthz/livez/readyz/ping) | Probes shouldn't count as user traffic. |
| `requirements.txt` + Dockerfile `CMD` edits | Instrumentation edits | Python pack `instrument` | One pack per language; the engine never branches on language. |
| Helm `_helpers.tpl`, CronJob, ExternalSecret edits | Env injection | Deploy adapter (`kubernetes`, `compose` edit files; `helm` is an agent edit accepted only if the render differs by exactly the new env) | Helm templates are Go templates; the agent edits them, `helm template` proves the edit. |
| Runbook text (Neon, `env/test`, `kubectl create job`) | Generic causes and first checks, plus agent notes citing repo files | Runbook template + manifest + `operability/runbook-notes.yaml` (agent-drafted, reviewed in the PR) | Repo-specific commands come from the repo's own docs, each with a checked citation. |
| Dashboard layout | Fixed | Template | Same layout for every service, so on-call engineers know where to look. |

## Structural changes from the reference

- **`variables.tf` → `locals.tf` (generated) + static files.** Everything service-specific is in one generated
  `locals.tf`; `main.tf`, `alerts.tf` and `dashboard.tf` are the same for every service. A reviewer reads one file.
- **PromQL is built in Python, not in HCL.** The reference built queries with `replace(..., "WINDOW", ...)`;
  the factory computes full expressions (`promql.py`), which is testable and readable in the PR.
- **`for` → `for_duration`.** `for` is an HCL keyword and broke parsing when it was an object's first key.
- **Neutral specs in between.** SLOs are OpenSLO documents whose SLI is an OpenTelemetry metric + attributes,
  and alerts are a neutral `alerts.yaml`. Only the Grafana adapter knows PromQL. The reference wrote PromQL
  straight into OpenSLO, which tied it to one backend.
- **`le` label formatting.** The reference wrote `le="0.5"`. The adapter now writes bucket labels the way
  Grafana Cloud's OTLP ingestion does (`1`, not `1.0`), so thresholds like 1 s work too.

## Not parameterized (on purpose)

- The heartbeat query and dashboard panel queries: they depend only on OTel conventions.
- `no_data_state = OK` on burn alerts: quiet periods are not outages; the heartbeat covers outages.
- Per-rule `notification_settings`: the factory never touches a stack's shared notification policy.
