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

from . import TEMPLATES
from .adapters import adapter_for
from .deploy.base import round_trip_yaml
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


def collector_config(profile: FactoryProfile, d) -> dict:
    """OTLP in, memory limiter, backend exporter from the backend adapter.

    In a cluster: batching, a retry queue and self-telemetry (the collector's own heartbeat).
    On Cloud Run: CPU exists only while a request is handled, so each request is forwarded before it's
    answered (no batching, no queue), and the public endpoint only accepts the platform ingest key.
    """
    serverless = d.target == "cloud-run"
    extensions, exporters, _ = adapter_for(profile).collector_exporter(TOKEN_ENV)
    memory_mib = int(d.memory.rstrip("Mi")) if serverless else d.memory_limit_mib
    limit = int(memory_mib * 0.8)
    receivers = {"otlp": {"protocols": {"http": {"endpoint": "0.0.0.0:4318"}}}}
    processors = {"memory_limiter": {"check_interval": "1s", "limit_mib": limit, "spike_limit_mib": max(16, limit // 4)}}
    if serverless:
        extensions = {"bearertokenauth/ingest": {"token": "${env:INGEST_KEY}"}, **extensions}
        receivers["otlp"]["protocols"]["http"]["auth"] = {"authenticator": "bearertokenauth/ingest"}
        exporters = {k: {**v, "sending_queue": {"enabled": False}} for k, v in exporters.items()}
        telemetry = {"metrics": {"level": "none"}}
    else:
        extensions = {"health_check": {"endpoint": "0.0.0.0:13133"}, **extensions}
        receivers["otlp"]["protocols"]["grpc"] = {"endpoint": "0.0.0.0:4317"}
        processors["batch"] = {}
        # The collector reports its own metrics through its own pipeline, so it has a heartbeat too.
        telemetry = {"resource": {"service.name": d.name},
                     "metrics": {"level": "normal", "readers": [{"periodic": {
                         "interval": 60000,
                         "exporter": {"otlp": {"protocol": "http/protobuf",
                                               "endpoint": "http://localhost:4318/v1/metrics"}}}}]}}

    def pipeline() -> dict:  # a fresh dict per signal, so the YAML has no anchors/aliases
        return {"receivers": ["otlp"], "processors": list(processors), "exporters": list(exporters)}

    return {
        "extensions": extensions,
        "receivers": receivers,
        "processors": processors,
        "exporters": exporters,
        "service": {"extensions": list(extensions), "telemetry": telemetry,
                    "pipelines": {"traces": pipeline(), "metrics": pipeline(), "logs": pipeline()}},
    }


def build_bundle(profile: FactoryProfile) -> Bundle:
    c = profile.platform.collector
    if c.mode != "deploy" or c.deploy is None:
        raise ValueError("platform.collector.mode must be 'deploy' (with deploy settings) to deploy a collector")
    return _cloud_run_bundle(profile) if c.deploy.target == "cloud-run" else _kubernetes_bundle(profile)


def _cloud_run_bundle(profile: FactoryProfile) -> Bundle:
    """Terraform for the collector + the platform repo's CI + the central apply workflow."""
    from .adapters.grafana.hcl import to_hcl
    from .stages.ci import ACTIONS, TERRAFORM_VERSION

    c, gcp = profile.platform.collector, profile.platform.gcp
    if not gcp.bootstrapped:
        raise ValueError("The factory's GCP project isn't bootstrapped yet. Run `opfactory platform bootstrap-gcp` "
                         "once (platform admin); it creates the project, CI identities, state bucket and secrets.")
    d = _merged(c.deploy, gcp)
    config = yaml.safe_dump(collector_config(profile, c.deploy), sort_keys=False)
    _, _, plain_env = adapter_for(profile).collector_exporter(TOKEN_ENV)

    folder = TEMPLATES / "platform" / "cloud-run"
    tf = Environment(loader=FileSystemLoader(folder), undefined=StrictUndefined,
                     trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    tf.filters["hcl"] = to_hcl
    # Workflow templates use [[ ]] / [% %] so GitHub's own ${{ }} expressions pass through untouched.
    gh = Environment(loader=FileSystemLoader(folder), undefined=StrictUndefined,
                     variable_start_string="[[", variable_end_string="]]", block_start_string="[%",
                     block_end_string="%]", trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    common = {"d": d, "actions": ACTIONS, "terraform_version": TERRAFORM_VERSION}

    main_tf = tf.get_template("main.tf.j2").render(d=d, config=config, plain_env=plain_env, token_env=TOKEN_ENV,
                                                   provider_version=GOOGLE_PROVIDER)
    files = {
        f"{d['path']}/main.tf": _terraform_fmt(main_tf),
        ".github/workflows/platform.yml": gh.get_template("platform-workflow.yml.j2").render(**common, base="main"),
        ".github/workflows/operability-apply.yml": gh.get_template("apply-workflow.yml.j2").render(
            **common, grafana_url=profile.backend.grafana.url.rstrip("/"),
            apply_service_account=gcp.apply_service_account, grafana_token_secret=gcp.grafana_token_secret,
            contact_point_secret=gcp.contact_point_secret),
    }
    return Bundle(files=files, endpoint=c.endpoint, notes=[
        f"Cloud Run service `{d['name']}` in project `{gcp.project}` ({gcp.region}); scales to zero",
        "Central apply workflow for service repos: `.github/workflows/operability-apply.yml`",
    ])


GOOGLE_PROVIDER = "~> 7.0"


def _merged(d, gcp) -> dict:
    """Collector settings plus the platform project fields the templates need, as one mapping."""
    return {**d.model_dump(), **{k: getattr(gcp, k) for k in (
        "project", "region", "state_bucket", "workload_identity_provider", "deployer_service_account")}}


def _terraform_fmt(text: str) -> str:
    from .tools import terraform
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "main.tf").write_text(text)
        terraform(["fmt", "-no-color", "-list=false"], Path(tmp))
        return (Path(tmp) / "main.tf").read_text()


def _kubernetes_bundle(profile: FactoryProfile) -> Bundle:
    c = profile.platform.collector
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
    """YAML parses (and Kubernetes documents are well-formed), Terraform validates, and the collector
    config is accepted by the real collector binary."""
    from .tools import ToolError, last_lines, terraform

    d = profile.platform.collector.deploy
    problems = []
    for path, text in bundle.files.items():
        if path.endswith((".yaml", ".yml")):
            try:
                docs = [doc for doc in yaml.safe_load_all(text) if doc]
            except yaml.YAMLError as exc:
                problems.append(f"{path}: invalid YAML ({str(exc).splitlines()[0]})")
                continue
            if d.target == "kubernetes" and not path.startswith(".github/"):
                if any(not {"apiVersion", "kind", "metadata"} <= set(doc) for doc in docs):
                    problems.append(f"{path}: a document is missing apiVersion, kind or metadata")
        elif path.endswith(".tf"):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "main.tf").write_text(text)
                try:
                    init = terraform(["init", "-backend=false", "-input=false", "-no-color"], Path(tmp), check=False)
                    result = init if init.returncode else terraform(["validate", "-no-color"], Path(tmp), check=False)
                except ToolError as exc:
                    problems.append(str(exc))
                    continue
                if result.returncode:
                    problems.append(f"{path}: {last_lines(result.stderr or result.stdout)}")

    exe = shutil.which("otelcol-contrib")
    if exe is None:
        return problems + ["otelcol-contrib is not installed, so the collector config can't be validated"]
    config = yaml.safe_dump(collector_config(profile, d), sort_keys=False)
    # Dummy values only: validation needs the variables to exist, not real credentials.
    env = {"BACKEND_USER": "0", TOKEN_ENV: "validate-only", "INGEST_KEY": "validate-only",
           "PATH": "/usr/bin:/bin", "OTELCOL_CONFIG": config}
    result = subprocess.run([exe, "validate", "--config=env:OTELCOL_CONFIG"], capture_output=True, text=True,
                            timeout=60, env=env)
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
    """Validate the collector bundle and open (or update) the PR that deploys it."""
    from . import WORKSPACE
    from .models.intake import RepoSource
    from .source import checkout

    d = profile.platform.collector.deploy
    bundle = build_bundle(profile)
    repo_url = profile.platform.gcp.repo if d.target == "cloud-run" else d.repo
    if d.target == "kubernetes":
        repo_dir, _ = checkout(RepoSource(url=repo_url), WORKSPACE / "platform" / "repo")
        extra, notes = allow_namespace_in_secret_store(repo_dir, d)
        bundle.files.update(extra)
        bundle.notes += notes
    problems = validate_bundle(profile, bundle)
    if problems:
        raise ValueError("Collector bundle failed validation:\n- " + "\n- ".join(problems))
    if dry_run:
        return bundle, None
    slug = github_slug(repo_url)
    base = subprocess.run(["gh", "repo", "view", slug, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"],
                          capture_output=True, text=True, timeout=60).stdout.strip() or "main"
    result = push_and_open(slug=slug, base=base, branch=BRANCH, files=bundle.files, workdir="platform-collector",
                           title=f"Platform: deploy the central OpenTelemetry collector ({d.name})",
                           commit=[f"Deploy the central OpenTelemetry collector ({d.name})",
                                   "Generated by Operability Factory (platform admin action)."],
                           body=render_platform_description(profile, bundle),
                           labels=profile.pull_request.labels, reviewers=profile.pull_request.reviewers)
    return bundle, result


def render_platform_description(profile: FactoryProfile, bundle: Bundle) -> str:
    c = profile.platform.collector
    d, backend = c.deploy, profile.backend.type
    if d.target == "cloud-run":
        gcp = profile.platform.gcp
        rows = [("Runs on", f"Cloud Run `{d.name}` in project `{gcp.project}` ({gcp.region}), 0-{d.max_instances} "
                            f"instances, {d.memory}; scales to zero when idle"),
                ("Endpoint for services", f"`{bundle.endpoint}` (OTLP/HTTP, with the platform ingest key)"),
                ("Image", f"`{d.image}`"),
                ("Pipeline", f"OTLP in (ingest key checked) → memory limiter → {backend}, forwarded before replying"),
                ("Cost", "Request-based billing; MVP traffic fits Cloud Run's free tier")]
        after = ["This repo's `Platform` workflow applies the Terraform with the platform's own identity.",
                 "Service repos call `.github/workflows/operability-apply.yml` to apply their Grafana config."]
    else:
        rows = [("Endpoint for services", f"`{bundle.endpoint}` (OTLP/HTTP; gRPC on 4317)"),
                ("Namespace", f"`{d.namespace}`"), ("Image", f"`{d.image}`"),
                ("Memory", f"limit {d.memory_limit_mib} Mi; the memory limiter sheds load before it"),
                ("Pipeline", f"OTLP in → memory limiter → batch → {backend}")]
        after = [f"Your GitOps controller deploys it. Check: `kubectl -n {d.namespace} get pods,svc`.",
                 f"The collector reports its own metrics, so `target_info{{job=\"{d.name}\"}}` appears in the backend."]
    env = Environment(loader=FileSystemLoader(TEMPLATES / "platform"), undefined=StrictUndefined,
                      trim_blocks=True, lstrip_blocks=True)
    return env.get_template("pr-description.md.j2").render(
        name=d.name, backend=backend, ingest_key=c.ingest_key_required, rows=rows, files=sorted(bundle.files),
        notes=bundle.notes, admin_steps=bundle.admin_steps, after=after)


def link_collector(profile_path: Path, endpoint: str) -> None:
    """Record an existing collector in the profile (keeps the file's comments and layout)."""
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError("The endpoint must be an OTLP/HTTP URL, e.g. http://otel-gateway.observability.svc:4318")
    y = round_trip_yaml()  # keeps comments, indentation and line length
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
        slug = github_slug(profile.platform.gcp.repo if c.deploy.target == "cloud-run" else c.deploy.repo)
        out = subprocess.run(["gh", "pr", "list", "--repo", slug, "--head", BRANCH, "--state", "all", "--limit", "1",
                              "--json", "url,state"], capture_output=True, text=True, timeout=60).stdout.strip()
        prs = json.loads(out) if out else []
        lines.append(f"Deploy PR: {prs[0]['state'].lower()} {prs[0]['url']}" if prs
                     else "Deploy PR: none yet (run `opfactory platform deploy-collector`)")
    if c.deploy is not None and c.deploy.target == "cloud-run":
        return lines + [_probe(c.endpoint)]
    name = c.deploy.name if c.deploy else None
    if profile.backend.type == "grafana" and name:
        g = profile.backend.grafana
        try:
            series = Grafana(g.url, g.prometheus_datasource_uid).query(f'count(target_info{{job="{name}"}})')
            lines.append("Collector telemetry: arriving" if series else "Collector telemetry: not seen yet")
        except GrafanaError as exc:
            lines.append(f"Collector telemetry: unknown ({exc})")
    return lines


def _probe(endpoint: str | None) -> str:
    """An anonymous OTLP request must be refused: proves the collector is up and enforcing the ingest key."""
    import urllib.error
    import urllib.request

    if not endpoint:
        return "Collector: not deployed yet (run `opfactory platform bootstrap-gcp`, then deploy-collector)"
    req = urllib.request.Request(endpoint.rstrip("/") + "/v1/traces", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=30)
        return "Collector: UP but accepted an anonymous request; the ingest key is not enforced!"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return f"Collector: up at {endpoint}, rejecting requests without the ingest key ({exc.code})"
        if exc.code == 404:
            return f"Collector: not deployed at {endpoint} yet (404)"
        return f"Collector: unexpected response {exc.code} from {endpoint}"
    except (urllib.error.URLError, TimeoutError) as exc:
        return f"Collector: unreachable at {endpoint} ({exc})"
