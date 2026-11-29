"""Backend adapter interface: compile vendor-neutral specs into one backend's config-as-code."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ..models.intake import ServiceIntake
from ..models.manifest import ServiceManifest
from ..models.profile import FactoryProfile
from ..models.specs import AlertSpec, DashboardSpec, SLOSpec


from ..tools import ToolError


class AdapterError(ToolError):
    """Shown to the user as the stage's failure message."""


@dataclass
class CompileInput:
    manifest: ServiceManifest
    profile: FactoryProfile
    intake: ServiceIntake
    slos: list[SLOSpec]
    alerts: list[AlertSpec]
    dashboard: DashboardSpec
    runbook_base_url: str | None


class BackendAdapter(ABC):
    name: str
    output_dir: str  # under operability/, e.g. "terraform"

    @abstractmethod
    def otlp_endpoint(self) -> str: ...

    @abstractmethod
    def collector_exporter(self, token_env: str) -> tuple[dict, dict, dict[str, str]]:
        """How a central collector forwards to this backend: (extensions, exporters, plain env values).

        The token is read from the environment variable `token_env`, which the deployment fills from a secret.
        """

    @abstractmethod
    def compile(self, inp: CompileInput) -> tuple[dict[str, str], list[str]]:
        """Return ({relative path: content}, notes on what was decided)."""

    validation_summary: str = "valid"

    def format(self, directory: Path) -> None:
        """Optional: rewrite compiled files into the backend tool's canonical format."""

    @abstractmethod
    def validate(self, directory: Path) -> tuple[list[str], dict[str, str]]:
        """Validate compiled output without modifying it.

        Returns (problems, extra files to add next to the output, e.g. a provider lock file).
        """


class NotImplementedAdapter(BackendAdapter):
    """Placeholder that makes the extension point visible and fails clearly if selected."""

    output_dir = ""

    def _fail(self):
        raise AdapterError(f"The '{self.name}' backend adapter is not implemented yet. "
                           "Set backend.type: grafana in the factory profile.")

    def otlp_endpoint(self) -> str:
        self._fail()

    def compile(self, inp: CompileInput):
        self._fail()

    def collector_exporter(self, token_env: str):
        self._fail()

    def validate(self, directory: Path) -> tuple[list[str], dict[str, str]]:
        self._fail()
