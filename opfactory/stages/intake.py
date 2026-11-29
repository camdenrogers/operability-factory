"""Intake: get a working copy, read it, and pick the component and deploy target to work on."""
from __future__ import annotations

from pathlib import PurePosixPath

from ..discovery import Repo, discover
from ..pipeline import RunContext, StageFailed
from ..source import SourceError, checkout, default_branch

DEPLOY_PRIORITY = ["helm", "kubernetes", "compose"]


def run(ctx: RunContext) -> None:
    try:
        path, description = checkout(ctx.intake.repo, ctx.repo_dir)
    except SourceError as exc:
        raise StageFailed(str(exc)) from exc
    ctx.state["source"] = description
    ctx.state["default_branch"] = default_branch(ctx.intake.repo)
    ctx.log(f"Working copy from {description}", "The original repo is never modified; secret files (.env, keys) are not copied.")

    repo = Repo(path)
    facts = discover(repo)
    ctx.state["repo"], ctx.state["facts"] = repo, facts
    ctx.log(f"Read {len(facts.files)} files")
    if facts.readme_summary:
        ctx.log("README summary found", facts.readme_summary)

    component = _pick_component(ctx, facts)
    ctx.state["component"] = component

    target = _pick_deploy_target(ctx, facts, component)
    ctx.state["deploy_target"] = target

    ctx.log(f"CI: {facts.ci or 'none found'}")
    if facts.gitops:
        ctx.log(f"GitOps: Argo CD applications in {', '.join(facts.gitops)}", "Changes reach the cluster after merge")
    if facts.codeowners:
        ctx.log(f"CODEOWNERS: {', '.join(facts.codeowners)}")
    else:
        ctx.log("No CODEOWNERS file", f"Owner comes from the intake: {ctx.intake.owner}")


def _pick_component(ctx: RunContext, facts):
    comps = facts.components
    if not comps:
        raise StageFailed("No service code found: the repo has no dependency manifest "
                          "(requirements.txt, pyproject.toml, package.json, go.mod, pom.xml, ...).")
    listing = ", ".join(f"{c.path} ({c.language})" for c in comps)
    wanted = ctx.intake.repo.component
    if wanted:
        match = [c for c in comps if PurePosixPath(c.path) == PurePosixPath(wanted)]
        if not match:
            raise StageFailed(f"repo.component is {wanted!r}, but the components found are: {listing}.")
        component, why = match[0], "named in the intake (repo.component)"
    elif len(comps) == 1:
        component, why = comps[0], "the only component in the repo"
    else:
        raise StageFailed(f"This repo has several components: {listing}. "
                          "Set repo.component in the intake to the one that serves the API.")
    ctx.log(f"Component: {component.path} ({component.language}, from {', '.join(component.markers)})", why)
    return component


def _pick_deploy_target(ctx: RunContext, facts, component):
    targets = facts.deploy_targets
    settings = ctx.intake.deploy
    for t in targets:
        ctx.log(f"Found deploy config: {t.kind} at {t.path}", t.detail)
    if settings.path:
        targets = [t for t in targets if PurePosixPath(t.path) == PurePosixPath(settings.path)]
        if not targets:
            raise StageFailed(f"deploy.path {settings.path!r} is not a Helm chart, Kubernetes manifest or Compose file.")
    if settings.source != "auto":
        targets = [t for t in targets if t.kind == settings.source]
    if not targets:
        ctx.warn("No deploy config found (Helm chart, Kubernetes manifests or Compose file).")
        return None
    targets.sort(key=lambda t: DEPLOY_PRIORITY.index(t.kind))
    best = [t for t in targets if t.kind == targets[0].kind]
    name = PurePosixPath(component.path).name
    chosen = next((t for t in best if ctx.intake.name in t.detail or (name != "." and name in t.detail)), best[0])
    others = [f"{t.kind} {t.path}" for t in targets if t is not chosen]
    ctx.log(f"Deploy target: {chosen.kind} at {chosen.path}",
            "Highest-priority deploy config found (Helm > Kubernetes manifests > Compose)"
            + (f"; also found {', '.join(others)}" if others else ""))
    return chosen
