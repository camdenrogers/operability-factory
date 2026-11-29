from __future__ import annotations

import io
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ruamel.yaml import YAML

from ..discovery import DeployTarget, Repo
from ..packs.base import FileEdit


@dataclass
class EnvSetting:
    name: str
    value: str | None = None  # plain value, or
    secret: str | None = None  # name of a secret (Kubernetes Secret, env var for compose) holding it
    hint: str | None = None  # what the secret's value looks like, for the manual step


@dataclass
class InjectResult:
    edits: list[FileEdit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    manual_steps: list[str] = field(default_factory=list)
    complete: bool = True  # False when a human must finish the change
    usage: object = None  # agent.Usage, when an agent did the edit


class DeployError(Exception):
    """The deploy config can't be edited safely. The message is shown to the user."""


class DeployAdapter(ABC):
    kind: str

    @abstractmethod
    def inject(self, repo: Repo, target: DeployTarget, workload: str, component_dir: str,
               env: list[EnvSetting], environment: str = "", agent=None) -> InjectResult:
        """Set `env` on the workload. `agent` (an agent.LLM or None) is for adapters that need one."""


def k8s_env_entry(s: EnvSetting) -> dict:
    """The Kubernetes env entry for a setting. Secret references are optional: if the secret is missing,
    the pod still starts and only telemetry export fails. Observability must never block the app."""
    if s.secret is None:
        return {"name": s.name, "value": s.value}
    return {"name": s.name, "valueFrom": {"secretKeyRef": {"name": s.secret, "key": s.name, "optional": True}}}


def round_trip_yaml() -> YAML:
    """YAML loader/dumper that keeps comments, key order and quoting, so PR diffs stay small."""
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def dump_all(y: YAML, docs: list) -> str:
    buf = io.StringIO()
    y.dump_all(docs, buf)
    return buf.getvalue()


def secret_step(setting: EnvSetting, how: str) -> str:
    value = f" The value is {setting.hint}." if setting.hint else ""
    return f"Store the value of {setting.name} in {how} named `{setting.secret}`.{value} Never commit it."
