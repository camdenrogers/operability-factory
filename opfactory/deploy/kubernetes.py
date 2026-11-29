"""Plain Kubernetes manifests: add env entries to the service's container."""
from __future__ import annotations

from pathlib import PurePosixPath

from ..discovery import DeployTarget, Repo
from ..packs.base import FileEdit
from .base import DeployAdapter, DeployError, EnvSetting, InjectResult, dump_all, round_trip_yaml, secret_step

WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet"}


class KubernetesAdapter(DeployAdapter):
    kind = "kubernetes"

    def inject(self, repo: Repo, target: DeployTarget, workload: str, component_dir: str,
               env: list[EnvSetting], environment: str = "", agent=None) -> InjectResult:
        y = round_trip_yaml()
        text = repo.read(target.path) or ""
        docs = list(y.load_all(text))
        candidates = [d for d in docs if isinstance(d, dict) and d.get("kind") in WORKLOADS]
        names = {workload, PurePosixPath(component_dir).name}
        chosen = [d for d in candidates if d.get("metadata", {}).get("name") in names] or \
            (candidates if len(candidates) == 1 else [])
        if len(chosen) != 1:
            found = ", ".join(str(d.get("metadata", {}).get("name")) for d in candidates) or "none"
            raise DeployError(f"Can't tell which workload in {target.path} runs '{workload}' (found: {found}). "
                              "Set deploy.path in the intake or name the workload after the service.")
        doc = chosen[0]
        containers = doc["spec"]["template"]["spec"]["containers"]
        container = next((c for c in containers if c.get("name") in names), None) or \
            (containers[0] if len(containers) == 1 else None)
        if container is None:
            raise DeployError(f"{doc['metadata']['name']} in {target.path} has several containers and none is "
                              f"named '{workload}'.")

        result = InjectResult()
        env_list = container.setdefault("env", [])
        for s in env:
            entry = {"name": s.name, "value": s.value} if s.secret is None else \
                {"name": s.name, "valueFrom": {"secretKeyRef": {"name": s.secret, "key": s.name}}}
            existing = next((e for e in env_list if e.get("name") == s.name), None)
            if existing is None:
                env_list.append(entry)
            elif _plain(existing) != entry:
                existing.clear()
                existing.update(entry)
            if s.secret:
                result.manual_steps.append(secret_step(s, f"a Kubernetes Secret (key `{s.name}`)"))

        new_text = dump_all(y, docs)
        if new_text != text:
            result.edits.append(FileEdit(target.path, new_text, "inject OpenTelemetry settings"))
            result.notes.append(f"{target.path}: set {len(env)} OTEL_* variables on container "
                                f"'{container.get('name')}' of {doc['kind']} {doc['metadata']['name']}")
        else:
            result.notes.append(f"{target.path}: OpenTelemetry settings already present")
        return result


def _plain(node) -> object:
    if isinstance(node, dict):
        return {k: _plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    return node
