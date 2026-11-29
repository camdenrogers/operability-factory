"""service.yaml: the factory's description of a service. Drafted by the Manifest stage, editable by a human."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .base import YamlModel
from .intake import Journey


class Runtime(BaseModel):
    language: str
    language_version: str | None = None
    framework: str | None = None
    server: str | None = None
    entry_point: str | None = None
    source_dir: str = "."


class DeployInfo(BaseModel):
    target: Literal["helm", "kubernetes", "compose", "none"]
    path: str | None = None
    also_found: list[str] = []
    ci: str | None = None


class Dependency(BaseModel):
    name: str
    kind: Literal["database", "cache", "queue", "http-api", "other"]
    detected_from: str


class ServiceManifest(YamlModel):
    name: str
    repo: str
    owner: str
    tier: str
    environment: str
    description: str | None = None
    runtime: Runtime
    deploy: DeployInfo
    routes: list[str] = Field(default=[], description="Routes found in the code")
    health_endpoint: str | None = None
    dependencies: list[Dependency] = []
    journeys: list[Journey] = []
