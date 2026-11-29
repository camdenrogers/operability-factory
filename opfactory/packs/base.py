"""Language pack interface: detect -> instrument -> verify.

Adding a language means adding one LanguagePack subclass and registering it in packs/__init__.py.
The pipeline never branches on language anywhere else.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..discovery import Component, Repo
from ..models.manifest import Dependency


@dataclass
class Detection:
    """What the pack learned about one component."""

    language: str
    language_version: str | None = None
    framework: str | None = None
    server: str | None = None
    entry_point: str | None = None
    routes: list[str] = field(default_factory=list)  # "GET /path" as the framework names it
    health_endpoint: str | None = None
    dependencies: list[Dependency] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # why each fact was concluded
    warnings: list[str] = field(default_factory=list)


@dataclass
class FileEdit:
    path: str  # relative to the repo root
    content: str
    reason: str


@dataclass
class InstrumentPlan:
    edits: list[FileEdit]
    env: dict[str, str]  # language-specific OTEL_* settings for the deploy adapter to inject
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class PackError(Exception):
    """A repo this pack recognises but can't instrument safely. The message is shown to the user."""


class LanguagePack(ABC):
    language: str
    # Latency SLI thresholds must sit on a histogram bucket boundary to be measurable.
    latency_buckets_seconds: tuple[float, ...] = ()

    @abstractmethod
    def detect(self, repo: Repo, component: Component) -> Detection: ...

    @abstractmethod
    def instrument(self, repo: Repo, component: Component, detection: Detection, faults=None) -> InstrumentPlan:
        """Edits that add telemetry. `faults` (intake FaultSettings, or None) asks for the demo fault hook too."""

    @abstractmethod
    def verify(self, repo: Repo, component: Component) -> list[str]:
        """Static checks on the instrumented repo. Returns problems; empty means OK."""
