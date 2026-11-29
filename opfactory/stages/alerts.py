"""Alerts: multi-window burn-rate alerts per SLO, plus a heartbeat alert, as a vendor-neutral spec."""
from __future__ import annotations

import yaml

from ..models.specs import AlertSpec
from ..pipeline import OPERABILITY_DIR, RunContext


def run(ctx: RunContext) -> None:
    manifest, profile = ctx.state["manifest"], ctx.profile
    alerts: list[AlertSpec] = []
    for slo in ctx.state["slos"]:
        for b in profile.burn_rates:
            name = f"{slo.name}-{b.name}"
            alerts.append(AlertSpec(
                name=name, service=manifest.name, environment=manifest.environment, kind="burn-rate",
                severity=b.severity, for_duration=b.for_duration, slo=slo.name, factor=b.factor,
                long_window=b.long_window, short_window=b.short_window,
                threshold=round(b.factor * (1 - slo.target), 6), runbook=f"runbooks/{name}.md",
                summary=f"{manifest.name} {slo.name} is burning error budget {b.factor:g}x too fast ({manifest.environment})",
            ))
            ctx.log(f"Alert {name}: error ratio > {b.factor * (1 - slo.target):.4g} over {b.long_window} and {b.short_window}",
                    f"{b.factor:g}x burn of a {slo.target:.4g} SLO (profile burn-rate policy '{b.name}')")
    if profile.heartbeat.enabled:
        alerts.append(AlertSpec(
            name="not-reporting", service=manifest.name, environment=manifest.environment, kind="heartbeat",
            severity="page", for_duration="5m", absent_for=profile.heartbeat.absent_for, runbook="runbooks/not-reporting.md",
            summary=f"{manifest.name} has sent no telemetry for {profile.heartbeat.absent_for} ({manifest.environment})",
        ))
        ctx.log(f"Alert not-reporting: no telemetry for {profile.heartbeat.absent_for}",
                "A stopped process records no failed requests, so SLOs can't see outages; the heartbeat can")
    ctx.state["alerts"] = alerts
    spec = {"service": manifest.name, "environment": manifest.environment,
            "alerts": [a.model_dump(exclude_none=True) for a in alerts]}
    ctx.write(f"{OPERABILITY_DIR}/alerts.yaml",
              "# Vendor-neutral alert spec. Backend adapters compile it; see terraform/ for Grafana.\n"
              + yaml.safe_dump(spec, sort_keys=False), "neutral alert spec")
