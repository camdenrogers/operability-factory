# Operability Factory

An assembly line that takes a service repo with no observability and produces one reviewed GitOps pull
request that makes it operable: OpenTelemetry instrumentation, SLOs, burn-rate alerts, a dashboard,
runbooks and a readiness score. Vendor-neutral by design; Grafana Cloud is the first backend.

```
intake ─► manifest ─► instrument ─► SLOs ─► alerts ─► dashboard ─► runbooks ─► compile ─► validate ─► (PR)
 repo      service.yaml  language pack   OpenSLO   neutral     neutral       markdown    backend      schema,
 facts                   + deploy adapter          alert spec  dashboard               adapter      terraform,
                                                                                       (Terraform)  secrets
```

## Try it

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp .env.example .env    # fill in; never commit
.venv/bin/streamlit run ui/app.py                                         # the UI: Intake, Run, Review, Result
.venv/bin/python -m opfactory onboard services/bookshelf -v              # add --no-agent for no LLM calls
.venv/bin/python -m opfactory draft https://github.com/org/repo --name svc   # agent drafts an intake
.venv/bin/python -m opfactory pr services/svc --dry-run                     # preview, then drop --dry-run to open the PR
```

Look at `~/Library/Caches/opfactory/runs/bookshelf-test/changes.diff` (macOS; the CLI prints the path). Nothing is applied anywhere: the factory proposes,
a human reviews and merges, and the target repo's CI applies.

## Layout

| Path | What |
|---|---|
| `opfactory/` | Engine: `pipeline.py`, `stages/`, `packs/` (languages), `deploy/` (deploy targets), `adapters/` (backends), `models/` |
| `ui/` | Streamlit UI (`app.py` + `views/`); calls `opfactory/api.py` only |
| `templates/` | Golden templates: OTel env, Terraform for Grafana, runbook |
| `profiles/` | Factory profiles (one per client/engagement) |
| `services/` | Per-service intake (and human-edited `service.yaml`) |
| `examples/` | Second sample service (Flask) |
| `reference/` | Hand-built reference output for the first test service (milestone 1) |
| `schemas/` | JSON Schemas for profile, intake and manifest |
| `docs/` | Spec, decisions, parameterization |

## Status

All six milestones are done:

1. Reference design for the first test service
2. Templates, config models and the deterministic engine (CLI)
3. Agent: intake drafting, render-verified Helm edits, runbook notes citing the repo
4. Readiness score, `opfactory pr`, generated CI, factory CI
5. UI (Intake, Run, Review, Result)
6. Fault injection, load generator, `verify`; see [docs/DEMO.md](docs/DEMO.md)

Plus a central OpenTelemetry collector on Cloud Run in the factory's own GCP project, so onboarded services
need no backend credentials.

**Next:** seamless multi-environment onboarding (test → prod through the UI). Full list: [docs/BACKLOG.md](docs/BACKLOG.md).
