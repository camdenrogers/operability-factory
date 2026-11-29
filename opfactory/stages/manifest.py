"""Manifest: describe the service in service.yaml (runtime, deploy, dependencies, journeys).

Detected facts are refreshed on every run. Human-owned fields (owner, tier, description, journeys,
dependencies) come from services/<name>/service.yaml when a human has edited it, else from the intake.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import ROOT
from ..models.manifest import DeployInfo, Runtime, ServiceManifest
from ..packs import Detection, pack_for
from ..pipeline import OPERABILITY_DIR, RunContext, StageFailed

HEADER = ("# Service manifest drafted by opfactory. Owner, tier, description, dependencies and journeys\n"
          "# are yours to edit (in the factory UI or services/<name>/service.yaml); the rest is detected.\n")


def run(ctx: RunContext) -> None:
    repo, facts, component = ctx.state["repo"], ctx.state["facts"], ctx.state["component"]
    intake, profile = ctx.intake, ctx.profile

    pack = pack_for(component.language)
    if pack:
        detection = pack.detect(repo, component)
        for note in detection.notes:
            ctx.log(note)
        for w in detection.warnings:
            ctx.warn(w)
    else:
        detection = Detection(language=component.language)
        ctx.warn(f"No language pack for {component.language}: framework, routes and dependencies were not detected.")
    ctx.state["pack"], ctx.state["detection"] = pack, detection

    if intake.criticality not in profile.tiers:
        raise StageFailed(f"Criticality {intake.criticality!r} isn't a tier in profile '{profile.name}' "
                          f"(tiers: {', '.join(profile.tiers)}).")

    target = ctx.state["deploy_target"]
    manifest = ServiceManifest(
        name=intake.name,
        repo=intake.repo.url or intake.repo.path,
        owner=intake.owner,
        tier=intake.criticality,
        environment=intake.environment,
        description=facts.readme_summary,
        runtime=Runtime(language=detection.language, language_version=detection.language_version,
                        framework=detection.framework, server=detection.server,
                        entry_point=detection.entry_point, source_dir=component.path),
        deploy=DeployInfo(target=target.kind if target else "none", path=target.path if target else None,
                          also_found=sorted({t.kind for t in facts.deploy_targets} - {target.kind if target else ""}),
                          ci=facts.ci),
        routes=detection.routes,
        health_endpoint=detection.health_endpoint,
        dependencies=detection.dependencies,
        journeys=intake.journeys,
    )
    for d in manifest.dependencies:
        ctx.log(f"Dependency: {d.name} ({d.kind})", d.detected_from)

    edited = ctx.service_dir / "service.yaml" if ctx.service_dir else None
    if edited and edited.exists():
        human = ServiceManifest.load(edited)
        manifest = manifest.model_copy(update={k: getattr(human, k) for k in
                                               ("owner", "tier", "description", "journeys", "dependencies")})
        ctx.log(f"Using human-edited owner, tier, description, dependencies and journeys from {_short(edited)}")
    else:
        ctx.log(f"Journeys from the intake: {len(manifest.journeys)}")

    _check_journey_routes(ctx, manifest, detection)
    ctx.state["manifest"] = manifest
    ctx.state["runbook_base_url"] = _runbook_base_url(manifest.repo)
    ctx.write(f"{OPERABILITY_DIR}/service.yaml", HEADER + manifest.to_yaml(), "service manifest")
    _codeowners(ctx, facts)


def _codeowners(ctx: RunContext, facts) -> None:
    """Make the owners from the intake required reviewers of operability/ changes."""
    handles = ctx.intake.owner_handles
    if not handles:
        ctx.log("CODEOWNERS not changed", "no owner_handles in the intake")
        return
    bad = [h for h in handles if not re.fullmatch(r"@[\w.-]+(/[\w.-]+)?", h)]
    if bad:
        raise StageFailed(f"owner_handles must be GitHub users or teams like @user or @org/team: {bad}")
    path = next((f for f in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS") if f in facts.files),
                ".github/CODEOWNERS")
    current = (ctx.repo_dir / path).read_text() if (ctx.repo_dir / path).exists() else ""
    line = f"/{OPERABILITY_DIR}/ {' '.join(handles)}"
    kept = [ln for ln in current.splitlines() if not ln.startswith(f"/{OPERABILITY_DIR}/")]
    header = [] if current else ["# Owners review changes to the files below."]
    ctx.write(path, "\n".join(header + kept + [line]) + "\n", "owners review operability changes")
    ctx.log(f"{path}: {line}", "owners from the intake must review operability changes")


def _check_journey_routes(ctx: RunContext, manifest: ServiceManifest, detection: Detection) -> None:
    known = set(detection.routes)
    for j in manifest.journeys:
        for r in j.routes:
            if known and r not in known:
                ctx.warn(f"Journey '{j.name}': route '{r}' wasn't found in the code. SLIs match the route "
                         "template exactly as the framework names it, so a mismatch measures nothing.")
            else:
                ctx.log(f"Journey '{j.name}': {r}", "route found in code" if known else "not checked (no routes detected)")


def _runbook_base_url(repo: str) -> str | None:
    """Where runbooks will be readable after merge. GitHub resolves HEAD to the default branch."""
    m = re.match(r"^(?:https://|git@)github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$", repo or "")
    return f"https://github.com/{m.group(1)}/blob/HEAD/{OPERABILITY_DIR}" if m else None


def _short(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)
