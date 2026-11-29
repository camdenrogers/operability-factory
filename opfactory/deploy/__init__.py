"""Deploy-target adapters: put the OTel settings where the service's deployment reads its environment.

Each adapter edits the deploy config it understands, or (when it can't edit safely) returns the exact
block to add as a manual step, so the PR description can say what a human must do.
"""
from .base import DeployAdapter, EnvSetting, InjectResult
from .compose import ComposeAdapter
from .helm import HelmAdapter
from .kubernetes import KubernetesAdapter

ADAPTERS: dict[str, DeployAdapter] = {a.kind: a for a in [KubernetesAdapter(), ComposeAdapter(), HelmAdapter()]}

__all__ = ["ADAPTERS", "DeployAdapter", "EnvSetting", "InjectResult"]
