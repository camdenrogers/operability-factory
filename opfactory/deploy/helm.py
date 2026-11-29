"""Helm charts: templates are Go templates, not YAML, so they can't be edited mechanically.

With the agent on (and helm installed), the agent edits the chart and the edit is accepted only if the
chart renders and the rendered output differs by exactly the new env entries (see helm_render.compare).
Otherwise, or if the agent can't produce a valid edit, the exact env block is returned as a manual step.
"""
from __future__ import annotations

from pathlib import PurePosixPath

from ..discovery import DeployTarget, Repo
from .base import DeployAdapter, EnvSetting, InjectResult, secret_step
from .helm_render import RenderError, helm_available


class HelmAdapter(DeployAdapter):
    kind = "helm"

    def inject(self, repo: Repo, target: DeployTarget, workload: str, component_dir: str,
               env: list[EnvSetting], environment: str = "", agent=None) -> InjectResult:
        secrets = [secret_step(s, "a Kubernetes Secret (or your secret store, synced to one)") for s in env if s.secret]
        if agent is not None and helm_available():
            from ..agent import AgentError
            from ..agent.helm_edit import add_env_to_chart
            names = {workload, PurePosixPath(component_dir).name}
            try:
                edits, summary, usage = add_env_to_chart(agent, repo.root, target.path, environment, names, env)
                return InjectResult(edits=edits, notes=[f"{target.path}: {summary}"], manual_steps=secrets,
                                    usage=usage)
            except (AgentError, RenderError) as exc:
                fallback = f"Agent couldn't edit the chart ({exc}); falling back to a manual step."
                return _manual(target, workload, env, secrets, extra_note=fallback)
        reason = "agent is off" if agent is None else "helm is not installed"
        return _manual(target, workload, env, secrets, extra_note=f"Chart not edited: {reason}.")


def _manual(target: DeployTarget, workload: str, env: list[EnvSetting], secrets: list[str],
            extra_note: str) -> InjectResult:
    lines = ["env:"]
    for s in env:
        if s.secret is None:
            lines += [f"  - name: {s.name}", f"    value: {s.value!r}".replace("'", '"')]
        else:
            lines += [f"  - name: {s.name}", "    valueFrom:", "      secretKeyRef:",
                      f"        name: {s.secret}", f"        key: {s.name}"]
    block = "\n".join(lines)
    step = (f"Add these variables to the '{workload}' container (and any job that runs the same image) "
            f"in {target.path}/templates:\n\n```yaml\n{block}\n```")
    return InjectResult(notes=[f"{target.path} is a Helm chart. {extra_note}"], manual_steps=[step, *secrets],
                        complete=False)
