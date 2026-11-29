# Spec: Operability Factory MVP

Kept up to date. "Agreed changes" at the end records where the build deliberately differs from the original text.

## Context

An MVP of an "Operability Factory": an agentic assembly line that takes a service repo with zero
observability and produces a single reviewed GitOps pull request that makes it operable: OpenTelemetry
instrumentation, SLOs, burn-rate alerts, a dashboard, runbooks, and a readiness score. It will become a
consulting accelerator for an observability practice, so it must demo well and be vendor-neutral
(Grafana Cloud first; Dynatrace and GCP Cloud Monitoring as later backend adapters).

- Test application: the first test service (see `services/pcfb/intake.yaml`). It currently has zero
  observability. Its stack and deployment are discovered from the repo, not assumed.
- Backend: Grafana Cloud (free tier). OTLP endpoint + token and a Grafana service account token via `.env`.
- LLM: Claude via the Anthropic API (`ANTHROPIC_API_KEY` in `.env`).

## Generality requirement (critical)

The first test service is only the first test subject and demo app. The factory must work on any service repo.

- No service-specific names, paths, endpoints, journeys, or thresholds anywhere in `opfactory/`, `templates/`,
  or `ui/`. Everything service-specific comes from intake, the manifest, or the profile at runtime. A test
  fails if the first test service's name (any case) appears in those directories.
- Discovery is general: detect language, framework, entry points, and deploy target from repo contents.
- Instrumentation is a pluggable "language pack" interface (detect → instrument → verify). Implement the pack
  for the first test service's language only, designed so adding another language is just adding a pack.
- Milestone 1's output is a reference example, not a template. Milestone 2 lists what was parameterized and why
  ([PARAMETERIZATION.md](PARAMETERIZATION.md)).
- A second, different sample service lives in `examples/` from milestone 2 onward; every milestone's tests run
  the pipeline against both.
- When a stage can't handle a repo (unsupported language, no detectable deploy config), it fails gracefully
  with a clear message, never crashes or falls back to assumptions about the first test service.

## Architecture principles (non-negotiable)

1. **Engine first, UI second.** A Python pipeline engine that runs headless via CLI AND is driven by the UI.
   The UI never contains business logic.
2. **Templates + LLM, not free generation.** The LLM reads the repo and fills/adapts golden templates. Every
   generated artifact is validated (schema checks, `terraform validate`, YAML lint) before it can be proposed.
3. **Everything is config-as-code.** UI settings are saved as YAML (factory profile + service intake).
   Generated output lands as files in a branch on the target repo and is applied via Terraform.
4. **Human approval gate.** Nothing is applied to Grafana or merged without a human approving the PR. The
   factory opens the PR; CI or a human applies after merge.
5. **Backend adapter pattern.** Generic intermediate formats (OpenSLO for SLOs, a neutral alert/dashboard
   spec) compiled by a `grafana` adapter. Stub interfaces for `dynatrace` and `gcp`.
6. **Idempotent.** Re-running on the same repo produces the same output or a minimal diff, never duplicates.
7. **Secrets** only in `.env` (gitignored). Never write tokens into generated files, logs, or PRs.

## Pipeline stages

1. **Intake**: read repo (code, README, Dockerfile, dependency files, CODEOWNERS, deploy config).
2. **Manifest**: produce `service.yaml` (name, owner, criticality tier, runtime, dependencies, 2–3 critical
   user journeys with how each could be measured). Human-editable in the UI.
3. **Instrument**: OpenTelemetry SDK setup + collector config or direct OTLP export to Grafana Cloud.
4. **SLOs**: OpenSLO YAML per journey, defaults from the profile's tier, compiled to `grafana_slo`.
5. **Alerts**: multi-window, multi-burn-rate alerts per SLO (fast and slow), as Terraform, each linked to its runbook.
6. **Dashboard**: one service dashboard (golden signals + SLO status) as Terraform.
7. **Runbooks**: one markdown runbook per alert (what fired, likely causes from dependencies, first checks, escalation).
8. **Readiness score**: 0–100 against a weighted checklist, before and after.
9. **PR**: branch under `operability/` (plus required code changes), PR via `gh` with artifacts and before/after score.

## Configuration model

- `profiles/<name>.yaml`: target backend, naming conventions, SLO targets by tier, burn-rate windows, alert
  contact point, runbook template, required PR reviewers, readiness-score weights.
- `services/<name>/intake.yaml`: repo path/URL, deploy source, criticality, owner, confirmed journeys.
- Pydantic models with JSON Schema (`schemas/`).

## UI (Streamlit, multi-page, demo-quality)

1. **Intake**: connect sources (Git repo, deploy config, Grafana Cloud, with test-connection buttons); greyed-out
   "coming soon" connectors (ServiceNow, PagerDuty, CMDB, Dynatrace, GCP Cloud Monitoring); edit profile; saves YAML.
2. **Run**: live pipeline view: per stage status, duration, collapsible log of decisions and why.
3. **Review**: editable `service.yaml`, generated files as diffs, readiness before → after, "Approve & open PR".
4. **Result**: PR link, dashboard link, SLO status, and a "Trigger fault" button (latency/error injection) to
   watch the burn alert fire live.

## Milestones (stop after each with a demo)

1. Golden path by hand (reference output).
2. Templates + engine: templates, config models, deterministic pipeline (CLI).
3. Agent: LLM-driven intake/manifest drafting and template filling, with validators and retries.
4. Readiness score + PR creation + CI validation (GitHub Actions: lint, schema, `terraform validate`/plan).
5. UI: the four pages, wired to the engine.
6. Fault injection + end-to-end demo script, then run the factory on the second sample to prove it's generic.

## Agreed changes

| Date | Change |
|---|---|
| 2026-11-28 | Milestone 1 is a reference **design** validated offline. Nothing is applied and the first test service's repo is not changed until the MVP onboards it. |
| 2026-11-28 | Availability SLOs are request-based at the tier default (tier 2: 99.5%). Server health is a separate heartbeat alert (`not-reporting`), not an SLO. |
| 2026-11-28 | A central OpenTelemetry collector is part of the factory: an admin deploys a new one (PR to the platform GitOps repo) or links an existing one. Services send to it with no credentials. Direct export remains available (`platform.collector.mode: none`). |
| 2026-11-28 | The CLI takes a service directory: `opfactory onboard services/<name>` (intake.yaml inside). Milestone 3 adds drafting an intake from a bare repo URL. Run as `python -m opfactory` on macOS (see CLAUDE.md). |
| 2026-11-28 | Helm charts are edited by the agent and accepted only if `helm template` renders exactly the added env (milestone 3); without the agent the env block is a manual step. Plain Kubernetes manifests and Compose files are edited deterministically. |
| 2026-11-28 | `opfactory draft <repo>` drafts `services/<name>/intake.yaml` (journeys, owner, tier, open questions) for a human to review; `onboard` then runs from the reviewed intake. |
| 2026-11-28 | Fault injection: opt-in generic middleware from the language pack, test environment only, admin-token protected. Demo traffic from a vendor-neutral load generator. |
