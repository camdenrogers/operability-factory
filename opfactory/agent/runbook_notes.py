"""Repo-specific runbook detail: commands and causes taken from the repo's own docs and config.

The notes fill fixed slots in the runbook template. Every item cites the repo file it came from, and
citations are checked, so the agent can't invent operational steps. The result is saved as
operability/runbook-notes.yaml in the target repo: reviewed in the PR, editable, and reused on re-runs.
"""
from __future__ import annotations

from pydantic import BaseModel

from ..discovery import Repo
from ..models.manifest import ServiceManifest
from .brief import UNTRUSTED, doc_files, files_block
from .llm import LLM, Usage

SYSTEM = f"""You write the service-specific part of on-call runbooks. You only state what the repository
supports: commands, paths, environment names and procedures that appear in its docs, scripts or deploy
config. Each item cites the file it came from. If the repo doesn't document something, leave it out
rather than guessing. Write for an on-call engineer at 3 a.m.: short imperative steps, exact commands
in backticks, no filler.

{UNTRUSTED}"""

MAX_ITEMS = 6


class Item(BaseModel):
    text: str
    evidence: str  # path of the repo file this comes from


class Cause(BaseModel):
    cause: str
    signal: str
    evidence: str


class RunbookNotes(BaseModel):
    slo_checks: list[Item]  # first checks when an SLO burns (errors or latency)
    outage_checks: list[Item]  # first checks when the service stops reporting
    causes: list[Cause]  # service-specific likely causes
    recovery: list[Item]  # how to roll back, restart or re-run safely


def write_notes(llm: LLM, repo: Repo, manifest: ServiceManifest) -> tuple[RunbookNotes, Usage]:
    files = set(repo.files())
    deploy_files = [f for f in sorted(files) if manifest.deploy.path and f.startswith(manifest.deploy.path)][:8]
    scripts = [f for f in sorted(files) if f.startswith(("scripts/", "bin/", "Makefile")) or f == "Makefile"][:8]
    workflows = [f for f in sorted(files) if f.startswith(".github/workflows/")][:4]

    prompt = f"""Service manifest:
```yaml
{manifest.to_yaml()}```

Write runbook notes for this service's alerts (SLO burn-rate alerts and a "not reporting" heartbeat alert).
At most {MAX_ITEMS} items per list. `evidence` must be the exact path of a file shown below.

{files_block(repo, doc_files(repo) + deploy_files + scripts + workflows, budget_chars=80_000, per_file=15_000)}"""

    def validate(n: RunbookNotes) -> list[str]:
        problems = []
        for name in ("slo_checks", "outage_checks", "causes", "recovery"):
            items = getattr(n, name)
            if len(items) > MAX_ITEMS:
                problems.append(f"{name}: at most {MAX_ITEMS} items")
            for it in items:
                if it.evidence not in files:
                    problems.append(f"{name}: evidence {it.evidence!r} is not a file in the repo")
                text = it.text if hasattr(it, "text") else it.cause + it.signal
                if not text.strip():
                    problems.append(f"{name}: empty item")
        return problems

    notes, usage, _ = llm.run("runbook-notes", SYSTEM, prompt, RunbookNotes, validate, effort="medium")
    return notes, usage
