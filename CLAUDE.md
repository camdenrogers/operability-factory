# CLAUDE.md

Conventions for working in this repo. The spec is [docs/SPEC.md](docs/SPEC.md); key choices are in
[docs/DECISIONS.md](docs/DECISIONS.md); what's next is in [docs/BACKLOG.md](docs/BACKLOG.md) (top item first).

## What this is

Operability Factory: a Python pipeline that takes a service repo with no observability and produces the
changes for one reviewed GitOps PR (OTel instrumentation, OpenSLO SLOs, burn-rate alerts, dashboard,
runbooks, Terraform). Engine first (`opfactory/`, runs headless); UI later (`ui/`, no business logic).

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/streamlit run ui/app.py                              # the UI, at http://localhost:8501
.venv/bin/python -m opfactory onboard services/bookshelf -v   # second sample, local
.venv/bin/python -m opfactory onboard services/pcfb -v        # first test service, clones from GitHub
.venv/bin/python -m opfactory draft <git-url> --name <svc>    # agent drafts services/<svc>/intake.yaml
.venv/bin/python -m opfactory onboard services/<svc> --no-agent  # deterministic, no LLM calls
.venv/bin/python -m opfactory pr services/<svc> --dry-run      # preview the PR description
.venv/bin/python -m opfactory pr services/<svc>                # open/update the PR (the human approval step)
.venv/bin/python -m opfactory platform deploy-collector --dry-run   # admin: central collector bundle
.venv/bin/python -m opfactory platform status                  # admin: collector mode, PR, telemetry
.venv/bin/python -m opfactory verify services/<svc>            # after deploy: telemetry arriving? alert fired?
.venv/bin/python -m opfactory demo traffic|fault|alerts services/<svc>   # demo tooling (docs/DEMO.md)
.venv/bin/python -m opfactory schema                          # regenerate schemas/*.json after model changes
.venv/bin/pytest -q                                           # offline tests (needs terraform and helm on PATH)
.venv/bin/pytest -q -m live                                   # live Claude API tests: costs money, ask first
```

Agent steps live in `opfactory/agent/`: each is one structured request validated in code (see
docs/DECISIONS.md). Answers are cached in `workspace/agent-cache/`; delete an entry to force a fresh answer.
Test agent logic offline with the `ScriptedLLM` in `tests/test_agent.py`, not with live calls.

Use `python -m opfactory`, not the `opfactory` script: on this Mac the editable install's `.pth` file keeps
getting the macOS `hidden` flag, and Python 3.13 skips hidden `.pth` files.

Output goes to the workspace, `~/Library/Caches/opfactory/runs/<service>-<env>/` on macOS (set
`OPFACTORY_WORKSPACE` to move it; never a synced folder): `changes.diff`, `changes/`, `run.json`, `repo/`.

## Rules

- **Generic engine.** No service-specific names in `opfactory/`, `templates/` or `ui/`
  (`tests/test_generality.py` enforces it). Service facts come from `services/<name>/intake.yaml`,
  detection, or the profile. `reference/` and `services/` may name services.
- **New language = new pack** in `opfactory/packs/` (detect → instrument → verify), registered in
  `packs/__init__.py`. **New backend = new adapter** in `opfactory/adapters/`. **New deploy target = new
  adapter** in `opfactory/deploy/`. The pipeline must not branch on language, backend or deploy target.
- **Fail with a message, not a crash.** Stages raise `StageFailed("what's wrong and what to do")`.
- **Idempotent.** Re-running on the same or an already-onboarded repo gives identical output or no changes.
  Keep output deterministic (sorted, no timestamps in generated files).
- **Secrets.** Only in `.env` (gitignored; `KEY: value` or `KEY=value`) and target secret stores. Never print
  `.env` values, never write them to files. Generated files reference secrets by name. Everything logged goes
  through `secrets.redact`; the Validate stage scans every changed file; the pre-commit hook
  (`git config core.hooksPath .githooks`) scans commits.
- **Validate before proposing.** Every generated artifact passes YAML/schema/OpenSLO checks and
  `terraform fmt` + `validate` in the Validate stage.
- **Agent outputs are validated, never trusted.** A new agent step needs a code validator that would catch
  its likely failure mode, a deterministic fallback, and offline tests with a scripted model.
- **Nothing applies.** The factory never applies Terraform or changes Grafana. CI in the target repo applies
  after a human merges.
- **UI holds no logic.** `ui/views/*.py` only lay out what `opfactory/api.py` returns. Views live in
  `ui/views/`, never `ui/pages/` (Streamlit would auto-load that folder as a legacy multipage app and
  bypass `ui/app.py`). Test pages with Streamlit's AppTest (`tests/test_ui.py`).
- Prefer simple, readable code; this code is presented to clients.

## Local machine

Apple Silicon Mac, zsh. No Homebrew (the `/usr/local` copy is x86): install arm64 binaries into `~/.local/bin`
(terraform, helm 4.3.2 and otelcol-contrib 0.165.0 are there, checksums verified).
