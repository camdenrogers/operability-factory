"""Validate everything before it can be proposed: YAML, schemas, runbook links, backend config, secrets."""
from __future__ import annotations

import yaml
from pydantic import ValidationError

from .. import secrets
from ..tools import ToolError as AdapterError  # adapter or tool failures
from ..models.manifest import ServiceManifest
from ..openslo import OpenSLODocument
from ..pipeline import OPERABILITY_DIR, RunContext, StageFailed


def run(ctx: RunContext) -> None:
    problems: list[str] = []
    changed = {rel: c.after for rel, c in ctx.changes.items()}

    for rel, text in changed.items():
        if rel.endswith((".yaml", ".yml")):
            try:
                list(yaml.safe_load_all(text))
            except yaml.YAMLError as exc:
                problems.append(f"{rel}: invalid YAML ({str(exc).splitlines()[0]})")
    ctx.log(f"YAML parses: {sum(r.endswith(('.yaml', '.yml')) for r in changed)} files")

    try:
        ServiceManifest.model_validate(yaml.safe_load((ctx.repo_dir / OPERABILITY_DIR / "service.yaml").read_text()))
        ctx.log("service.yaml matches the manifest schema")
    except ValidationError as exc:
        problems.append(f"service.yaml: {exc.error_count()} schema errors: {exc.errors()[0]['msg']}")

    for path in sorted((ctx.repo_dir / OPERABILITY_DIR / "openslo").glob("*.yaml")):
        try:
            OpenSLODocument.model_validate(yaml.safe_load(path.read_text()))
        except ValidationError as exc:
            problems.append(f"{path.name}: not valid OpenSLO v1: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}")
    ctx.log(f"OpenSLO documents valid: {len(ctx.state['slos'])}")

    missing = [a.runbook for a in ctx.state["alerts"] if not (ctx.repo_dir / OPERABILITY_DIR / a.runbook).exists()]
    problems += [f"alert runbook missing: {m}" for m in missing]
    ctx.log(f"Every alert has a runbook: {len(ctx.state['alerts']) - len(missing)}/{len(ctx.state['alerts'])}")

    adapter = ctx.state["adapter"]
    out = ctx.repo_dir / OPERABILITY_DIR / adapter.output_dir
    try:
        backend_problems, extra = adapter.validate(out)
    except AdapterError as exc:
        raise StageFailed(str(exc)) from exc
    problems += backend_problems
    for name, content in extra.items():
        ctx.write(f"{OPERABILITY_DIR}/{adapter.output_dir}/{name}", content, f"{adapter.name} provider lock file")
    if not backend_problems:
        ctx.log(f"{adapter.name}: {adapter.validation_summary}")

    leaks = secrets.check({rel: c.after for rel, c in ctx.changes.items()})
    problems += leaks
    ctx.log("Secret scan: " + ("clean" if not leaks else f"{len(leaks)} findings"),
            "Every changed file is checked for .env values and token-shaped strings")

    if problems:
        raise StageFailed("Validation failed:\n- " + "\n- ".join(problems))
