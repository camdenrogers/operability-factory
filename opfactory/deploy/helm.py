"""Helm charts: templates are Go templates, not YAML, so this adapter doesn't edit them.

It returns the exact env block to add as a manual step. Milestone 3 adds an LLM edit that is
validated by rendering the chart.
"""
from __future__ import annotations

from ..discovery import DeployTarget, Repo
from .base import DeployAdapter, EnvSetting, InjectResult, secret_step


class HelmAdapter(DeployAdapter):
    kind = "helm"

    def inject(self, repo: Repo, target: DeployTarget, workload: str, component_dir: str,
               env: list[EnvSetting]) -> InjectResult:
        lines = ["env:"]
        for s in env:
            if s.secret is None:
                lines += [f"  - name: {s.name}", f"    value: {s.value!r}".replace("'", '"')]
            else:
                lines += [f"  - name: {s.name}", "    valueFrom:", "      secretKeyRef:",
                          f"        name: {s.secret}", f"        key: {s.name}"]
        block = "\n".join(lines)
        steps = [f"Add these variables to the '{workload}' container (and any job that runs the same image) "
                 f"in {target.path}/templates:\n\n```yaml\n{block}\n```"]
        steps += [secret_step(s, "a Kubernetes Secret (or your secret store, synced to one)") for s in env if s.secret]
        return InjectResult(
            notes=[f"{target.path} is a Helm chart; its templates aren't edited automatically yet"],
            manual_steps=steps,
            complete=False,
        )
