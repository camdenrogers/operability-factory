"""Service intake: what a human tells the factory about one service. Saved as services/<name>/intake.yaml."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .base import YamlModel

HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


class RouteRef(BaseModel):
    """A route as the web framework names it (this is what OpenTelemetry records as http.route)."""

    method: str
    path: str

    @classmethod
    def parse(cls, text: str) -> RouteRef:
        method, _, path = text.strip().partition(" ")
        if method.upper() not in HTTP_METHODS or not path.startswith("/"):
            raise ValueError(f"Route must look like 'GET /path', got {text!r}")
        return cls(method=method.upper(), path=path.strip())

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


class Journey(BaseModel):
    name: str
    routes: list[str] = Field(description="Routes that make up the journey, e.g. 'GET /api/orders/{id}'")
    slis: list[Literal["availability", "latency"]] = ["availability", "latency"]
    availability_target: float | None = Field(default=None, gt=0, lt=1, description="Overrides the tier default")
    latency_threshold_seconds: float | None = Field(default=None, gt=0)
    latency_target: float | None = Field(default=None, gt=0, lt=1)
    probe: list[str] = Field(default=[], description="Requests a load generator can send to exercise the journey")

    @field_validator("routes")
    @classmethod
    def _parse_routes(cls, routes: list[str]) -> list[str]:
        if not routes:
            raise ValueError("A journey needs at least one route")
        return [str(RouteRef.parse(r)) for r in routes]

    def route_refs(self) -> list[RouteRef]:
        return [RouteRef.parse(r) for r in self.routes]

    @property
    def slug(self) -> str:
        return "-".join("".join(c if c.isalnum() else " " for c in self.name.lower()).split())


class RepoSource(BaseModel):
    url: str | None = Field(default=None, description="Git URL to clone")
    ref: str | None = Field(default=None, description="Branch, tag or commit; default branch if empty")
    path: str | None = Field(default=None, description="Local checkout to use instead of cloning")
    component: str | None = Field(default=None, description="Sub-directory holding the service, if the repo has several")

    @model_validator(mode="after")
    def _one_source(self) -> RepoSource:
        if bool(self.url) == bool(self.path):
            raise ValueError("Set exactly one of repo.url or repo.path")
        return self


class TerraformBackend(BaseModel):
    type: Literal["gcs", "s3", "azurerm", "remote"]
    config: dict[str, str] = Field(description="Backend settings; prefix/key gets the service and environment appended")


class DeploySettings(BaseModel):
    source: Literal["auto", "helm", "kubernetes", "compose"] = "auto"
    path: str | None = Field(default=None, description="Chart or manifest directory, if detection should be skipped")


class FaultSettings(BaseModel):
    """Fault injection for demos: a hook the language pack adds, active only in these environments and
    switched on by a request carrying the platform ingest key."""
    enabled: bool = True
    path: str = Field(default="/__opfactory/faults", description="Control path, as the service receives it")
    environments: list[str] = ["test"]


class GcpWorkloadIdentity(BaseModel):
    """CI authenticates to GCP with workload identity federation; secrets come from Secret Manager."""
    workload_identity_provider: str
    planner_service_account: str = Field(description="Read-only identity used on pull requests")
    deployer_service_account: str = Field(description="Identity used to apply after merge")
    secret_project: str = Field(description="Project holding the secrets named below")


class CiSettings(BaseModel):
    """How the generated workflow gets credentials for `terraform plan/apply`. Without it, CI only validates.

    central                the factory's apply workflow does it with the platform's identity (no secrets in the repo)
    gcp-workload-identity  the repo's own GCP identity reads secrets from its own Secret Manager
    github-secrets         the repo's GitHub Actions secrets
    """
    auth: Literal["central", "gcp-workload-identity", "github-secrets"]
    gcp: GcpWorkloadIdentity | None = None
    # Names (never values) of the secrets holding the backend API token and the alert contact address.
    grafana_token_secret: str = "ci-grafana-sa-token"
    contact_point_secret: str = "alert-email"

    @model_validator(mode="after")
    def _gcp_settings(self) -> CiSettings:
        if self.auth == "gcp-workload-identity" and self.gcp is None:
            raise ValueError("ci.auth is gcp-workload-identity but ci.gcp is missing")
        return self


class ServiceIntake(YamlModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$", description="Service name; becomes OTEL_SERVICE_NAME")
    repo: RepoSource
    owner: str
    owner_handles: list[str] = Field(default=[], description="GitHub users/teams (e.g. @org/team) for CODEOWNERS")
    criticality: str = Field(description="A tier name from the factory profile, e.g. tier-2")
    environment: str = "test"
    url: str | None = Field(default=None, description="Base URL of this environment (load generator, fault control)")
    faults: FaultSettings = FaultSettings()
    deploy: DeploySettings = DeploySettings()
    journeys: list[Journey] = []
    terraform_backend: TerraformBackend | None = None
    ci: CiSettings | None = None

    @field_validator("journeys")
    @classmethod
    def _unique_journeys(cls, journeys: list[Journey]) -> list[Journey]:
        slugs = [j.slug for j in journeys]
        if len(slugs) != len(set(slugs)):
            raise ValueError("Journey names must be unique")
        return journeys
