"""Readiness: score the repo before and after the factory's changes and record it in the PR."""
from __future__ import annotations

import json

from ..pipeline import OPERABILITY_DIR, RunContext
from ..readiness import RepoView, score

ICON = {"pass": "✓", "projected": "~", "fail": "✗"}


def run(ctx: RunContext) -> None:
    detection, manifest = ctx.state["detection"], ctx.state["manifest"]
    kwargs = dict(component=ctx.state["component"], pack=ctx.state["pack"],
                  health_endpoint=detection.health_endpoint, ci=ctx.state["facts"].ci,
                  journeys=sum(1 for j in manifest.journeys if j.slis))
    weights = ctx.profile.readiness_weights
    original = RepoView(ctx.repo_dir, {rel: c.before for rel, c in ctx.changes.items()})
    earlier = original.read(f"{OPERABILITY_DIR}/readiness.json")
    if earlier:  # onboarded before: keep the true starting point, so re-runs don't rewrite history
        before_score = json.loads(earlier)["before"]
        ctx.log("Before score kept from the earlier onboarding's readiness.json")
    else:
        before_score = score(original, weights, **kwargs).as_dict()
    after = score(RepoView(ctx.repo_dir), weights, **kwargs)
    ctx.state["readiness"] = {"before": before_score, "after": after.as_dict()}

    for c in after.checks:
        ctx.log(f"{ICON[c.state]} {c.name} ({c.weight}): {c.evidence}")
    ctx.log(f"Readiness {before_score['score']} -> {after.score} (projected; {after.verified_score} verified)",
            "'~' checks are configured but only provable after deploy (opfactory verify)")
    ctx.write(f"{OPERABILITY_DIR}/readiness.json", json.dumps(ctx.state["readiness"], indent=2) + "\n",
              "readiness score before and after")
