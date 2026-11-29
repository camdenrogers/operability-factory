"""Platform admin actions: the central OpenTelemetry collector that every onboarded service sends to.

  deploy_collector   generate the collector as config-as-code and open a PR to the platform's GitOps repo
  link_collector     point the profile at a collector the platform team already runs
  collector_status   what's configured, where its PR is, and whether its own telemetry reaches the backend

Only the collector holds the backend credential; services get an in-cluster endpoint and no secret.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from ruamel.yaml import YAML

from . import TEMPLATES
from .adapters import adapter_for
from .models.profile import CollectorDeploy, FactoryProfile
from .pr import PRResult, github_slug, push_and_open

TOKEN_ENV = "BACKEND_TOKEN"
BRANCH = "operability/platform-collector"


@dataclass
class Bundle:
    files: dict[str, str]  # path in the GitOps repo -> content
    endpoint: str
    admin_steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what was decided about the target repo


def collector_config(profile: FactoryProfile, d: CollectorDeploy) -> dict:
    """OTLP in, memory limiter + batching, backend exporter from the backend adapter, self-telemetry."""
    extensions, exporters, _ = adapter_for(profile).collector_exporter(TOKEN_ENV)
    memory_limit = int(d.memory_limit_mib * 0.8)
    def pipeline() -> dict:  # a fresh dict per signal, so the YAML has no anchors/aliases
        return {"receivers": ["otlp"], "processors": ["memory_limiter", "batch"], "exporters": list(exporters)}
    return {
        "extensions": {"health_check": {"endpoint": "0.0.0.0:13133"}, **extensions},
        "receivers": {"otlp": {"protocols": {"grpc": {"endpoint": "0.0.0.0:4317"},
                                             "http": {"endpoint": "0.0.0.0:4318"}}}},
        "processors": {"memory_limiter": {"check_interval": "1s", "limit_mib": memory_limit,
                                          "spike_limit_mib": max(16, memory_limit // 4)},
                       "batch": {}},
        "exporters": exporters,
        "service": {
            "extensions": ["health_check", *extensions],
            # The collector reports its own metrics through its own pipeline, so it has a heartbeat too.
            "telemetry": {"resource": {"service.name": d.name},
                          "metrics": {"level": "normal", "readers": [{"periodic": {
                              "interval": 60000,
                              "exporter": {"otlp": {"protocol": "http/protobuf",
                                                    "endpoint": "http://localhost:4318/v1/metrics"}}}}]}},
            "pipelines": {"traces": pipeline(), "metrics": pipeline(), "logs": pipeline()},
        },
    }


def build_bundle(profile: FactoryProfile) -> Bundle:
    c = profile.platform.collector
    if c.mode != "deploy" or c.deploy is None:
        raise ValueError("platform.collector.mode must be 'deploy' (with deploy settings) to deploy a collector")
    d = c.deploy
    config = yaml.safe_dump(collector_config(profile, d), sort_keys=False)
    _, _, plain_env = adapter_for(profile).collector_exporter(TOKEN_ENV)
    context = dict(
        name=d.name, namespace=d.namespace, image=d.image, config=config.rstrip(),
        config_checksum=hashlib.sha256(config.encode()).hexdigest()[:16],
        labels="{app.kubernetes.io/name: %s, app.kubernetes.io/part-of: operability-factory}" % d.name,
        plain_env=plain_env, token_env=TOKEN_ENV, memory_limit_mib=d.memory_limit_mib,
        memory_request_mib=max(64, d.memory_limit_mib // 2),
        secret_store_kind=d.secret_store_kind, secret_store=d.secret_store, token_secret=d.token_secret,
    )
    env = Environment(loader=FileSystemLoader(TEMPLATES / "platform" / "collector"), undefined=StrictUndefined,
                      trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    prefix = d.path.rstrip("/")
    files = {f"{prefix}/{d.name}.yaml": env.get_template("gateway.yaml.j2").render(**context),
             f"{prefix}/{d.name}-networkpolicy.yaml": env.get_template("networkpolicy.yaml.j2").render(**context)}
    steps = []
    if d.secret_store:
        files[f"{prefix}/{d.name}-secret.yaml"] = env.get_template("secret.yaml.j2").render(**context)
        steps.append(f"Create the secret `{d.token_secret}` in the secret store behind {d.secret_store_kind} "
                     f"`{d.secret_store}` and store the backend ingest token in it (a write-only token: metrics, "
                     "logs, traces).")
        steps.append(f"Grant the identity External Secrets uses for `{d.secret_store}` read access to "
                     f"`{d.token_secret}`. If your secrets and their access are managed as code, add them there "
                     "the same way as the existing ones.")
    else:
        steps.append(f"Create the Kubernetes Secret `{d.name}-backend` (key `token`) in namespace `{d.namespace}` "
                     "holding the backend ingest token.")
    return Bundle(files=files, endpoint=c.endpoint, admin_steps=steps)


def validate_bundle(profile: FactoryProfile, bundle: Bundle) -> list[str]:
    problems = []
    for path, text in bundle.files.items():
        try:
            docs = [d for d in yaml.safe_load_all(text) if d]
        except yaml.YAMLError as exc:
            problems.append(f"{path}: invalid YAML ({str(exc).splitlines()[0]})")
            continue
        for doc in docs:
            if not {"apiVersion", "kind", "metadata"} <= set(doc):
                problems.append(f"{path}: a document is missing apiVersion, kind or metadata")
    exe = shutil.which("otelcol-contrib")
    if exe is None:
        problems.append("otelcol-contrib is not installed, so the collector config can't be validated")
        return problems
    config = yaml.safe_dump(collector_config(profile, profile.platform.collector.deploy), sort_keys=False)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        f.write(config)
        f.flush()
        # Dummy values only: validation needs the variables to exist, not real credentials.
        result = subprocess.run([exe, "validate", f"--config={f.name}"], capture_output=True, text=True,
                                timeout=60, env={"BACKEND_USER": "0", TOKEN_ENV: "validate-only", "PATH": "/usr/bin:/bin"})
    if result.returncode != 0:
        problems.append("collector config: " + (result.stderr.strip().splitlines() or ["invalid"])[-1])
    return problems


def allow_namespace_in_secret_store(repo_dir: Path, d: CollectorDeploy) -> tuple[dict[str, str], list[str]]:
    """If the GitOps repo defines the secret store and restricts it to some namespaces, add the collector's.

    Returns ({path: new content}, notes). Edits keep comments and layout (round-trip YAML).
    """
    from .deploy.base import dump_all, round_trip_yaml
    from .discovery import Repo

    if not d.secret_store:
        return {}, []
    repo = Repo(repo_dir)
    for rel in repo.files():
        if not rel.endswith((".yaml", ".yml")):
            continue
        text = repo.read(rel) or ""
        if d.secret_store_kind not in text or d.secret_store not in text:
            continue
        y = round_trip_yaml()
        try:
            docs = list(y.load_all(text))
        except Exception:  # e.g. Helm templates, which aren't YAML until rendered
            continue
        for doc in docs:
            if not (isinstance(doc, dict) and doc.get("kind") == d.secret_store_kind
                    and (doc.get("metadata") or {}).get("name") == d.secret_store):
                continue
            conditions = (doc.get("spec") or {}).get("conditions") or []
            restricted = [c for c in conditions if "namespaces" in c]
            if not restricted or any(d.namespace in c["namespaces"] for c in restricted):
                return {}, [f"{rel}: {d.secret_store} already serves namespace {d.namespace}"]
            restricted[0]["namespaces"].append(d.namespace)
            return {rel: dump_all(y, docs)}, [f"{rel}: allow namespace {d.namespace} to use {d.secret_store}"]
    return {}, [f"{d.secret_store_kind} {d.secret_store} isn't defined in this repo; make sure it serves "
                f"namespace {d.namespace}"]


def deploy_collector(profile: FactoryProfile, *, dry_run: bool = False) -> tuple[Bundle, PRResult | None]:
    from . import WORKSPACE
    from .models.intake import RepoSource
    from .source import checkout

    bundle = build_bundle(profile)
    d = profile.platform.collector.deploy
    repo_dir, _ = checkout(RepoSource(url=d.repo), WORKSPACE / "platform" / "repo")
    extra, notes = allow_namespace_in_secret_store(repo_dir, d)
    bundle.files.update(extra)
    bundle.notes = notes
    problems = validate_bundle(profile, bundle)
    if problems:
        raise ValueError("Collector bundle failed validation:\n- " + "\n- ".join(problems))
    if dry_run:
        return bundle, None
    slug = github_slug(d.repo)
    base = subprocess.run(["gh", "repo", "view", slug, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"],
                          capture_output=True, text=True, timeout=60).stdout.strip() or "main"
    body = render_platform_description(profile, bundle)
    result = push_and_open(slug=slug, base=base, branch=BRANCH, files=bundle.files, workdir="platform-collector",
                           title=f"Platform: deploy the central OpenTelemetry collector ({d.name})",
                           commit=[f"Deploy the central OpenTelemetry collector ({d.name})",
                                   "Generated by Operability Factory (platform admin action)."],
                           body=body, labels=profile.pull_request.labels, reviewers=profile.pull_request.reviewers)
    return bundle, result


def render_platform_description(profile: FactoryProfile, bundle: Bundle) -> str:
    d = profile.platform.collector.deploy
    env = Environment(loader=FileSystemLoader(TEMPLATES / "platform"), undefined=StrictUndefined,
                      trim_blocks=True, lstrip_blocks=True)
    return env.get_template("pr-description.md.j2").render(
        d=d, endpoint=bundle.endpoint, files=sorted(bundle.files), admin_steps=bundle.admin_steps, notes=bundle.notes,
        backend=profile.backend.type)


def link_collector(profile_path: Path, endpoint: str) -> None:
    """Record an existing collector in the profile (keeps the file's comments and layout)."""
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError("The endpoint must be an OTLP/HTTP URL, e.g. http://otel-gateway.observability.svc:4318")
    y = YAML()
    y.preserve_quotes = True
    data = y.load(profile_path.read_text())
    platform = data.setdefault("platform", {})
    platform["collector"] = {"mode": "existing", "endpoint": endpoint}
    with profile_path.open("w") as f:
        y.dump(data, f)
    FactoryProfile.load(profile_path)  # fail loudly if the result isn't a valid profile


def collector_status(profile: FactoryProfile) -> list[str]:
    from .grafana_api import Grafana, GrafanaError

    c = profile.platform.collector
    lines = [f"Mode: {c.mode}" + (f", endpoint {c.endpoint}" if c.endpoint else "")]
    if c.mode == "none":
        return lines + ["Services export straight to the backend, each with its own credential."]
    if c.mode == "deploy":
        slug = github_slug(c.deploy.repo)
        out = subprocess.run(["gh", "pr", "list", "--repo", slug, "--head", BRANCH, "--state", "all", "--limit", "1",
                              "--json", "url,state"], capture_output=True, text=True, timeout=60).stdout.strip()
        prs = json.loads(out) if out else []
        lines.append(f"Deploy PR: {prs[0]['state'].lower()} {prs[0]['url']}" if prs
                     else "Deploy PR: none yet (run `opfactory platform deploy-collector`)")
    name = c.deploy.name if c.deploy else None
    if profile.backend.type == "grafana" and name:
        g = profile.backend.grafana
        try:
            series = Grafana(g.url, g.prometheus_datasource_uid).query(f'count(target_info{{job="{name}"}})')
            lines.append("Collector telemetry: arriving" if series else "Collector telemetry: not seen yet")
        except GrafanaError as exc:
            lines.append(f"Collector telemetry: unknown ({exc})")
    return lines
