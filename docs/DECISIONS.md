# Decisions

Short log of key choices. Newest last.

| Date | Decision | Why |
|---|---|---|
| 2026-11-28 | Secrets live only in `.env` (gitignored, mode 600) locally and in the target's secret store (e.g. GCP Secret Manager) when deployed. Generated files reference secrets by name only. | Spec principle 7. |
| 2026-11-28 | `scripts/check_secrets.py` runs as a pre-commit hook (`core.hooksPath=.githooks`), will run in CI, and will gate generated output before any PR is opened. It matches `.env` values (raw, base64, base64 `user:token`) and known token shapes, and never prints values. | Defence in depth: the hook covers this repo, the shape patterns cover runners without `.env`, the output gate covers target repos. |
| 2026-11-28 | Factory holds a read-only Grafana token at most. Terraform for Grafana is applied only by the target repo's CI after a human merges the PR, using a token from that repo's secret store. | Human approval gate; least privilege. |
| 2026-11-28 | The OTLP write token belongs to the service, not the factory. Endpoint and instance ID are non-secret profile settings. | The factory never sends telemetry itself. |
| 2026-11-28 | Telemetry is exported directly from the SDK to Grafana Cloud OTLP; no collector for the first target. | Egress is already allowed; a collector costs node capacity. Packs can still emit collector config. |
| 2026-11-28 | Python pack uses zero-code auto-instrumentation (`opentelemetry-instrument`). | Smallest code change; works across Python web frameworks. |
| 2026-11-28 | Readiness score is "projected" at PR time and "verified" after deploy (`opfactory verify`). Approval is enforced by the target repo's branch protection, not by the factory. | Telemetry can't be checked before the code is deployed. |
| 2026-11-28 | Fault injection: opt-in generic middleware from the language pack, enabled by env var in test only, controlled through an admin-token-protected endpoint. | Demo needs live burn; must never reach prod. |
| 2026-11-28 | Demo traffic comes from a small, vendor-neutral load generator the factory ships. | No vendor dependency. |
| 2026-11-28 | No local applies. Grafana Terraform is applied only by the target repo's CI with remote state. | User preference. |
| 2026-11-28 | Milestone 1 is a reference design in `reference/pcfb/`, validated offline only. No changes to the first test service's repo, secret store or Grafana until the MVP onboards it. | User wants the product to do the first real onboarding. Unverified assumptions are listed in the reference README. |
| 2026-11-28 | Availability SLIs are request-based at the tier default (tier 2: 99.5% / 28d). Server health is a separate heartbeat alert (`absent_over_time(target_info[10m])`), not an SLO. | A down process records no requests, so outages would be invisible to the SLI; the heartbeat catches them without a vendor probe. |
| 2026-11-28 | Alert routing uses per-rule `notification_settings`; the factory never writes the stack-wide notification policy. | That policy is a singleton other teams may own. |
| 2026-11-28 | Contact addresses and other personal data are passed to Terraform from the secret store, never committed. | The first target repo is public. |
| 2026-11-28 | Second sample: small Python Flask app with plain Kubernetes manifests; a tiny Node/Express fixture proves unsupported languages fail cleanly. | Proves generality across framework and deploy target. |
| 2026-11-28 | Burn-rate multipliers are validated against the SLO target: a burn rate × (1 − target) ≥ 1 can never fire and is rejected or capped. | Standard 14.4× / 6× pairs are impossible for low targets such as 90%. |
| 2026-11-28 | Engine is deterministic in milestone 2: journeys come from the intake; the LLM arrives in milestone 3. | Prove templates, validators and idempotency before adding a non-deterministic step. |
| 2026-11-28 | SLIs in OpenSLO are expressed as OpenTelemetry metric + attributes (`metricSource.type: OpenTelemetry`); only backend adapters write query languages. | Keeps the intermediate format vendor-neutral. |
| 2026-11-28 | Three extension points, each a small interface: language packs (`packs/`), deploy-target adapters (`deploy/`), backend adapters (`adapters/`). | Adding a language, deploy target or backend never touches the pipeline. |
| 2026-11-28 | Deploy configs are edited with ruamel.yaml round-tripping; Helm templates are not edited (manual step) until milestone 3. | Keeps comments and formatting so PR diffs are minimal; Go templates aren't YAML. |
| 2026-11-28 | Python pack pins OTel to SDK 1.45.2 / contrib 0.66b2, with a metric contract test per framework. | Reproducible builds; the queries' metric/label assumptions are proven, not hoped. |
| 2026-11-28 | Generated Terraform: one generated `locals.tf` holds every service-specific value; other files are identical across services. PromQL is built in Python. | One file to review per service; queries are unit-testable. |
| 2026-11-28 | Profiles may use `${VAR}` placeholders for non-secret settings (stack URL, OTLP endpoint, instance ID); secret-looking names are refused. | Profiles can be committed without stack-specific values, and can never pull a secret into output. |
| 2026-11-28 | Runbooks keep anything a human writes below the generated marker. Human edits to `services/<name>/service.yaml` override owner, tier, description, dependencies and journeys. | Re-running must never destroy human work. |
| 2026-11-28 | `.env` accepts `KEY: value` as well as `KEY=value`. | The scanner silently tracked no values when the file used colons; fixed and tested. |
