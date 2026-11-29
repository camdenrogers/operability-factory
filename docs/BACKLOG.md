# Backlog

Ordered: top is next. Each item says why it matters and what "done" looks like.

## 1. Seamless multi-environment onboarding (next)

**Why.** The factory onboards one environment per service. Its output isn't separated by environment, so
onboarding a second one (for example prod after test) through the UI would overwrite the first one's
config in the PR and leave the first environment's Grafana resources unmanaged. The first test service
is deployed to prod with telemetry arriving, but has SLOs, alerts and a dashboard for `test` only.

**Design.**
- **Intake:** list environments once, each with its own settings:
  ```yaml
  environments:
    test: {url: https://test.example.com}
    prod: {url: https://example.com}
  ```
  Per-environment overrides where they differ (tier/targets, contact point, fault injection).
  Keep accepting today's single `environment` + `url` (one-item list) so existing intakes still load.
- **Output layout:** shared files stay at the top, environment-specific ones move under the environment:
  ```
  operability/service.yaml              shared manifest
  operability/runbook-notes.yaml        shared, reviewed agent notes
  operability/<env>/openslo/ alerts.yaml runbooks/ terraform/ readiness.json
  ```
- **One pipeline run, all environments:** stages produce SLOs, alerts, dashboard, runbooks and Terraform
  per environment; instrumentation stays environment-neutral (deploy config already templates the
  environment, e.g. `deployment.environment.name={{ .Values.env }}`). Readiness is scored per environment.
- **CI:** the generated workflow plans and applies each `operability/<env>/terraform` (a matrix), through
  the central workflow as today. Optionally gate prod applies on a GitHub environment with reviewers.
- **UI:** an environment picker in the sidebar; Run shows all environments in one pass, Review groups
  changes by environment, Result shows SLOs, alerts and verified readiness per environment.
- **Fault injection** stays test-only by default (`faults.environments`).
- **Migration for already-onboarded repos:** the next run moves existing files from `operability/` to
  `operability/<env>/`. Terraform state is already keyed by environment
  (`operability/<service>/<env>`), so moving the directory changes nothing in the backend: the first apply
  must show **no changes** for the existing environment and only additions for the new one.

**Done when.**
- Onboarding the first test service's prod is: pick `prod` (or "all") → Run → Review → Approve.
- Re-running on a repo onboarded under the old layout produces a PR that moves files and adds prod, and
  its plan shows 0 changes for test.
- Both sample services pass end to end with two environments; idempotency and generality tests extended.
- `verify` and the Result page work per environment.

## 2. Dress rehearsal of the demo

Run [DEMO.md](DEMO.md) end to end on the test environment: baseline traffic, 50 % fault, a burn-rate alert
fires, verify shows readiness 100. Fix anything that stalls; capture timings in DEMO.md.

## 3. Identity-based telemetry (no shared ingest key)

A small agent collector per cluster sends to the central collector with the cluster's own cloud identity
(workload identity); Cloud Run accepts only allowed identities, so the public ingest key and the
per-service secret step disappear. Confirm first that the collector's Google auth extension can mint the
ID tokens Cloud Run needs. Until then, the platform could distribute the key itself
(`ClusterExternalSecret` per cluster) so developers have no manual step.

## 4. Platform hardening

- Separate tokens: read-only for `plan` on pull requests, Editor only for `apply` after merge.
- Per-service (or per-team) alert routing instead of one platform-wide `alert-email`; routing labels
  set by the factory, channels owned by the platform team (PagerDuty/Slack connectors).
- Per-service ingest keys (or identity, item 3) so one key can be revoked without affecting others.
- Budget alert ($5/month) on the factory's GCP project, created by the bootstrap.
- `OTEL_EXPORTER_OTLP_COMPRESSION=gzip` in the generated settings (cuts the service's egress 5-10x).
- Replace the rejected `GRAFANA_SA_TOKEN` with a Viewer token for read-only checks.

## 5. Frontend observability

- **nginx tracing** (next for any service with a proxy in front): measures the requests that fail
  while the backend is down, which backend SLIs can't see. Config + image change, no app code.
- **Browser RUM:** a JavaScript language pack (OpenTelemetry web SDK) plus a separate, origin-restricted,
  rate-limited browser endpoint on the collector (browsers can't hold the ingest key). Also proves a
  second language pack.

## 6. Freshness and batch journeys

Journeys without a request path (e.g. a nightly data refresh) can't be measured with zero-code
instrumentation today. Let the pack add a tiny metric (last success time) and generate a freshness SLO.

## 7. More adapters

Dynatrace and GCP Cloud Monitoring backend adapters (interfaces exist); ServiceNow/CMDB for owners and
tiers; PagerDuty for routing.
