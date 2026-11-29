"""Factory profile: one per client or engagement. Everything here is a default the service intake can override."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from .base import YamlModel

DURATION = r"^\d+[smhd]$"


class LatencyDefault(BaseModel):
    threshold_seconds: float = Field(gt=0)
    target: float = Field(gt=0, lt=1)


class TierDefaults(BaseModel):
    availability: float = Field(gt=0, lt=1, description="Share of requests that must not fail with a 5xx")
    latency: LatencyDefault


class BurnRate(BaseModel):
    """One multi-window burn-rate alert: fires when both windows burn faster than `factor`."""

    name: str = Field(pattern=r"^[a-z0-9-]+$")
    factor: float = Field(gt=0)
    long_window: str = Field(pattern=DURATION)
    short_window: str = Field(pattern=DURATION)
    for_duration: str = Field(default="2m", pattern=DURATION)
    severity: Literal["page", "ticket"] = "page"


class GrafanaBackend(BaseModel):
    url: str = Field(description="Grafana stack URL (not secret)")
    prometheus_datasource_uid: str = "grafanacloud-prom"
    otlp_endpoint: str = Field(description="OTLP gateway URL (not secret)")
    otlp_instance_id: str = Field(description="Stack instance ID used as the OTLP Basic-auth user (not secret)")


class Backend(BaseModel):
    type: Literal["grafana", "dynatrace", "gcp"] = "grafana"
    grafana: GrafanaBackend | None = None

    @model_validator(mode="after")
    def _settings_for_type(self) -> Backend:
        if self.type == "grafana" and self.grafana is None:
            raise ValueError("backend.type is grafana but backend.grafana settings are missing")
        return self


class ContactPoint(BaseModel):
    type: Literal["email"] = "email"
    # A *reference* to the secret holding the address. The address itself never enters a file.
    address_secret: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")


class Heartbeat(BaseModel):
    enabled: bool = True
    absent_for: str = Field(default="10m", pattern=DURATION)


class KubernetesCollector(BaseModel):
    """A collector in a Kubernetes cluster, deployed as a PR to the GitOps repo that syncs to it."""
    target: Literal["kubernetes"] = "kubernetes"
    repo: str = Field(description="GitHub URL of the GitOps repo that deploys to the cluster")
    path: str = Field(description="Directory in that repo synced to the cluster (e.g. by Argo CD or Flux)")
    namespace: str = "observability"
    name: str = "otel-gateway"
    image: str = "otel/opentelemetry-collector-contrib:0.165.0"
    memory_limit_mib: int = 256
    # Where the backend ingest token comes from. With a secret store, an ExternalSecret syncs it;
    # without one, an admin creates the Kubernetes Secret by hand (listed in the PR).
    secret_store_kind: Literal["ClusterSecretStore", "SecretStore"] = "ClusterSecretStore"
    secret_store: str | None = None
    token_secret: str = Field(default="otel-backend-token", description="Name of the token in the secret store")


class CloudRunCollector(BaseModel):
    """A collector on Google Cloud Run in the factory's own project (platform.gcp): scales to zero.

    Deployed by Terraform in the platform repo, applied by that repo's CI after merge. The URL is public,
    so it only accepts requests carrying the platform's ingest key.
    """
    target: Literal["cloud-run"] = "cloud-run"
    name: str = "otel-gateway"
    image: str = "docker.io/otel/opentelemetry-collector-contrib:0.165.0"
    max_instances: int = 2
    memory: str = "512Mi"
    path: str = Field(default="platform/gcp", description="Directory for the collector's Terraform in the platform repo")
    backend_token_secret: str = "grafana-otlp-token"
    ingest_key_secret: str = "opfactory-ingest-key"


CollectorDeploy = KubernetesCollector  # earlier name


class CollectorSettings(BaseModel):
    """The central OpenTelemetry collector services send to.

    none      services export straight to the backend, each with its own credential
    deploy    the factory deploys a new central collector (admin action: opfactory platform deploy-collector)
    existing  services send to a collector the platform team already runs (opfactory platform link-collector)
    """
    mode: Literal["none", "deploy", "existing"] = "none"
    endpoint: str | None = Field(default=None, description="OTLP/HTTP endpoint services send to")
    ingest_key_required: bool = Field(default=False, description="Services must send the platform ingest key")
    deploy: Annotated[KubernetesCollector | CloudRunCollector, Field(discriminator="target")] | None = None

    @model_validator(mode="after")
    def _complete(self) -> CollectorSettings:
        if self.mode == "existing" and not self.endpoint:
            raise ValueError("platform.collector.mode is existing but no endpoint is set")
        if self.mode == "deploy":
            if self.deploy is None:
                raise ValueError("platform.collector.mode is deploy but platform.collector.deploy is missing")
            if self.deploy.target == "kubernetes" and not self.endpoint:
                self.endpoint = f"http://{self.deploy.name}.{self.deploy.namespace}.svc.cluster.local:4318"
            if self.deploy.target == "cloud-run":
                self.ingest_key_required = True  # public URL: never accept anonymous telemetry
        return self

    @property
    def central(self) -> bool:
        return self.mode in ("deploy", "existing")


class GcpPlatform(BaseModel):
    """The factory's own GCP project, separate from every service it onboards.

    Hosts the Cloud Run collector, the backend secrets, Terraform state and the CI identities.
    The last four fields are filled in by `opfactory platform bootstrap-gcp`.
    """
    project: str
    region: str = "us-central1"
    state_bucket: str
    repo: str = Field(description="GitHub URL of the platform repo (platform Terraform + central apply workflow)")
    grafana_token_secret: str = Field(default="grafana-editor-token", description="Backend API token for applies")
    contact_point_secret: str = "alert-email"
    project_number: str | None = None
    workload_identity_provider: str | None = None
    deployer_service_account: str | None = None
    apply_service_account: str | None = None

    @property
    def bootstrapped(self) -> bool:
        return all([self.project_number, self.workload_identity_provider, self.deployer_service_account,
                    self.apply_service_account])


class PlatformSettings(BaseModel):
    gcp: GcpPlatform | None = None
    collector: CollectorSettings = CollectorSettings()

    @model_validator(mode="after")
    def _cloud_run_needs_gcp(self) -> PlatformSettings:
        d = self.collector.deploy
        if self.collector.mode == "deploy" and d is not None and d.target == "cloud-run":
            if self.gcp is None:
                raise ValueError("A cloud-run collector needs platform.gcp (the factory's own project)")
            if not self.collector.endpoint and self.gcp.project_number:
                # Cloud Run's deterministic URL: known as soon as the project exists.
                self.collector.endpoint = f"https://{d.name}-{self.gcp.project_number}.{self.gcp.region}.run.app"
        return self


class AgentSettings(BaseModel):
    enabled: bool = True  # off = deterministic mode (no LLM calls); also `--no-agent` on the CLI
    model: str = "claude-opus-5-5"


class PullRequest(BaseModel):
    branch: str = "operability/onboard"
    reviewers: list[str] = []
    labels: list[str] = ["operability"]


class FactoryProfile(YamlModel):
    name: str
    backend: Backend
    naming: dict[str, str] = Field(
        default={"folder": "{service} ({environment})", "secret_otlp_headers": "otel-exporter-otlp-headers"},
        description="Name patterns. Placeholders: {service}, {environment}",
    )
    slo_window: str = Field(default="28d", pattern=DURATION)
    tiers: dict[str, TierDefaults]
    burn_rates: list[BurnRate]
    heartbeat: Heartbeat = Heartbeat()
    contact_point: ContactPoint
    runbook_template: str = "runbook.md.j2"
    escalation: list[str] = Field(default=["Service owner"], description="Escalation steps after the owner")
    platform: PlatformSettings = PlatformSettings()
    agent: AgentSettings = AgentSettings()
    pull_request: PullRequest = PullRequest()
    readiness_weights: dict[str, int] = {}

    @model_validator(mode="after")
    def _burn_rates_can_fire(self) -> FactoryProfile:
        for tier, d in self.tiers.items():
            for target in (d.availability, d.latency.target):
                check_burn_rates(self.burn_rates, target, where=f"tier {tier}")
        return self

    @classmethod
    def load(cls, path) -> FactoryProfile:
        """Load YAML, filling ${VAR} placeholders from the environment or .env.

        Only non-secret settings (URLs, IDs) may be referenced: generated files embed these values.
        """
        from pathlib import Path

        import yaml

        from ..secrets import get_setting, is_secret_name

        def fill(match: re.Match) -> str:
            name = match.group(1)
            if is_secret_name(name):
                raise ValueError(f"Profile references ${{{name}}}, which looks like a secret. Profiles may only "
                                 "reference non-secret settings; secrets stay in the secret store.")
            value = get_setting(name)
            if not value:
                raise ValueError(f"Profile references ${{{name}}}, but it isn't set in the environment or .env.")
            return value

        def walk(node):  # after parsing, so placeholders in comments are ignored
            if isinstance(node, dict):
                return {k: walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [walk(v) for v in node]
            return re.sub(r"\$\{([A-Z0-9_]+)\}", fill, node) if isinstance(node, str) else node

        return cls.model_validate(walk(yaml.safe_load(Path(path).read_text()) or {}))

    def folder_title(self, service: str, environment: str) -> str:
        return self.naming["folder"].format(service=service, environment=environment)


def check_burn_rates(burn_rates: list[BurnRate], target: float, where: str) -> None:
    """A burn rate above 1 / (1 - target) needs an error ratio over 100%, so the alert could never fire."""
    for b in burn_rates:
        if b.factor * (1 - target) >= 1:
            limit = 1 / (1 - target)
            raise ValueError(
                f"Burn rate '{b.name}' ({b.factor}x) can never fire for a {target:.4g} target in {where}: "
                f"the most a {target:.4g} SLO can burn is {limit:.3g}x. Lower the factor or raise the target."
            )


def duration_seconds(d: str) -> int:
    n, unit = int(re.match(r"\d+", d).group()), d[-1]
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
