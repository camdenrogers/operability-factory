"""SLOs: one per journey and SLI kind, with targets from the profile's tier unless the journey overrides them."""
from __future__ import annotations

import yaml

from ..models.profile import check_burn_rates
from ..models.specs import SLOSpec
from ..openslo import to_openslo
from ..pipeline import OPERABILITY_DIR, RunContext, StageFailed


def run(ctx: RunContext) -> None:
    manifest, profile, pack = ctx.state["manifest"], ctx.profile, ctx.state["pack"]
    if not manifest.journeys:
        raise StageFailed("No critical user journeys to measure. Add 2-3 journeys (name + routes) to the intake "
                          "or to service.yaml in the Review step.")
    tier = profile.tiers[manifest.tier]
    slos: list[SLOSpec] = []
    for j in manifest.journeys:
        for kind in j.slis:
            if kind == "availability":
                target = j.availability_target or tier.availability
                source = "journey override" if j.availability_target else f"{manifest.tier} default"
                desc = "Share of requests that don't fail with a 5xx."
                threshold = None
            else:
                threshold = j.latency_threshold_seconds or tier.latency.threshold_seconds
                target = j.latency_target or tier.latency.target
                source = "journey override" if (j.latency_target or j.latency_threshold_seconds) else f"{manifest.tier} default"
                desc = f"Share of requests served in under {threshold:g} s."
                buckets = pack.latency_buckets_seconds
                if buckets and threshold not in buckets:
                    raise StageFailed(f"Journey '{j.name}': latency threshold {threshold:g}s isn't a histogram bucket "
                                      f"boundary, so it can't be measured. Use one of: {', '.join(f'{b:g}' for b in buckets)}.")
            try:
                check_burn_rates(profile.burn_rates, target, where=f"journey '{j.name}'")
            except ValueError as exc:
                raise StageFailed(str(exc)) from exc
            slo = SLOSpec(name=f"{j.slug}-{kind}", service=manifest.name, environment=manifest.environment,
                          journey=j.name, kind=kind, description=desc, target=target, window=profile.slo_window,
                          routes=j.route_refs(), latency_threshold_seconds=threshold)
            slos.append(slo)
            ctx.log(f"SLO {slo.name}: {target:.4g} over {profile.slo_window}"
                    + (f", threshold {threshold:g}s" if threshold else ""), source)
            ctx.write(f"{OPERABILITY_DIR}/openslo/{slo.name}.yaml",
                      yaml.safe_dump(to_openslo(slo), sort_keys=False), "OpenSLO definition")
    ctx.state["slos"] = slos
