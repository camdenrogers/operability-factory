"""Instrument: language pack edits the code; deploy adapter sets the OTel environment; pack verifies."""
from __future__ import annotations

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .. import TEMPLATES
from ..adapters import AdapterError, adapter_for
from ..deploy import ADAPTERS, EnvSetting
from ..deploy.base import DeployError
from ..discovery import Repo
from ..packs import PACKS, PackError
from ..pipeline import RunContext, StageFailed


def run(ctx: RunContext) -> None:
    component, pack, target = ctx.state["component"], ctx.state["pack"], ctx.state["deploy_target"]
    manifest = ctx.state["manifest"]

    if pack is None:
        raise StageFailed(f"No language pack for '{component.language}' (detected from "
                          f"{', '.join(component.markers)} in {component.path}). Supported languages: "
                          f"{', '.join(sorted(PACKS))}. Adding one means adding a pack in opfactory/packs/.")
    if target is None:
        raise StageFailed("No deploy config found (Helm chart, Kubernetes manifests or Compose file), so there's "
                          "nowhere to set the OpenTelemetry settings. Add one, or set deploy.path in the intake.")
    collector = ctx.profile.platform.collector
    try:
        backend_endpoint = adapter_for(ctx.profile).otlp_endpoint()
    except AdapterError as exc:
        raise StageFailed(str(exc)) from exc
    if collector.central and not collector.endpoint:
        raise StageFailed("The central collector isn't deployed yet, so services have nowhere to send telemetry. "
                          "A platform admin runs `opfactory platform bootstrap-gcp` (or links an existing collector).")
    endpoint = collector.endpoint if collector.central else backend_endpoint

    try:
        plan = pack.instrument(ctx.state["repo"], component, ctx.state["detection"], faults=ctx.intake.faults)
    except PackError as exc:
        raise StageFailed(str(exc)) from exc
    for edit in plan.edits:
        ctx.write(edit.path, edit.content, edit.reason)
    for note in plan.notes:
        ctx.log(note, "zero-code instrumentation: no application code changes")
    for w in plan.warnings:
        ctx.warn(w)

    with_credentials = not collector.central or collector.ingest_key_required
    env = _env_settings(ctx, manifest, endpoint, plan.env, with_credentials=with_credentials)
    for s in env:
        if s.secret:
            s.hint = ("`Authorization=Bearer%20<platform ingest key>`; the platform team provides the key"
                      if collector.central else "`Authorization=Basic%20<base64 of instance-id:token>` for Grafana Cloud")
    if collector.central:
        key = " with the platform ingest key" if collector.ingest_key_required else " with no credentials"
        why = (f"Sends to the central collector at {endpoint}{key}; only the collector holds the backend "
               "credential")
    else:
        why = f"Exports straight to {endpoint} over OTLP/HTTP; the auth header comes from a secret, never a file"
    ctx.log(f"OpenTelemetry settings: {', '.join(s.name for s in env)}", why)
    try:
        result = ADAPTERS[target.kind].inject(Repo(ctx.repo_dir), target, manifest.name, component.path, env,
                                              environment=manifest.environment, agent=ctx.llm)
    except DeployError as exc:
        raise StageFailed(str(exc)) from exc
    for edit in result.edits:
        ctx.write(edit.path, edit.content, edit.reason)
    for note in result.notes:
        ctx.log(note)
    if result.usage is not None:
        ctx.record_usage(result.usage)
    ctx.manual_steps += result.manual_steps
    if not result.complete:
        ctx.warn(f"{target.kind} config needs a manual edit; the exact change is listed as a manual step.")

    problems = pack.verify(Repo(ctx.repo_dir), component)
    if problems:
        raise StageFailed("Instrumentation check failed: " + "; ".join(problems))
    ctx.log("Verified: OpenTelemetry packages present and start command wrapped")


def _env_settings(ctx: RunContext, manifest, endpoint: str, pack_env: dict[str, str],
                  with_credentials: bool) -> list[EnvSetting]:
    env = Environment(loader=FileSystemLoader(TEMPLATES / "otel"), undefined=StrictUndefined,
                      trim_blocks=True, lstrip_blocks=True)
    rendered = env.get_template("env.yaml.j2").render(
        service=manifest.name, environment=manifest.environment, otlp_endpoint=endpoint,
        headers_secret=ctx.profile.naming["secret_otlp_headers"].format(
            service=manifest.name, environment=manifest.environment) if with_credentials else None)
    common = yaml.safe_load(rendered)
    settings = [EnvSetting(name=k, value=v.get("value"), secret=v.get("secret")) for k, v in common.items()]
    settings += [EnvSetting(name=k, value=v) for k, v in pack_env.items()]
    return settings
