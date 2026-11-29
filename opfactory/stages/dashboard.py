"""Dashboard: one per service. Layout is fixed (SLO status, heartbeat, golden signals, dependencies)."""
from __future__ import annotations

from ..models.specs import DashboardSpec
from ..pipeline import RunContext


def run(ctx: RunContext) -> None:
    manifest = ctx.state["manifest"]
    kinds = sorted({d.kind for d in manifest.dependencies})
    spec = DashboardSpec(title=ctx.profile.folder_title(manifest.name, manifest.environment),
                         service=manifest.name, environment=manifest.environment,
                         slos=[s.name for s in ctx.state["slos"]], dependency_kinds=kinds)
    ctx.state["dashboard"] = spec
    ctx.log(f"Dashboard '{spec.title}': {len(spec.slos)} SLO panels, heartbeat, traffic, errors, latency, saturation",
            "Same layout for every service, so on-call engineers know where to look")
    if "http-api" in kinds:
        ctx.log("Adds outbound HTTP latency and error panels", "the service calls external HTTP APIs")
