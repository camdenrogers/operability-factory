"""Docker Compose: add environment entries to the service built from the component's directory."""
from __future__ import annotations

import posixpath
from pathlib import PurePosixPath

from ..discovery import DeployTarget, Repo
from ..packs.base import FileEdit
from .base import DeployAdapter, DeployError, EnvSetting, InjectResult, dump_all, round_trip_yaml


class ComposeAdapter(DeployAdapter):
    kind = "compose"

    def inject(self, repo: Repo, target: DeployTarget, workload: str, component_dir: str,
               env: list[EnvSetting], environment: str = "", agent=None) -> InjectResult:
        y = round_trip_yaml()
        text = repo.read(target.path) or ""
        doc = y.load(text)
        services = (doc or {}).get("services") or {}
        compose_dir = str(PurePosixPath(target.path).parent)

        def builds_component(svc) -> bool:
            build = svc.get("build") if isinstance(svc, dict) else None
            context = build.get("context") if isinstance(build, dict) else build
            return bool(context) and posixpath.normpath(posixpath.join(compose_dir, context)) == \
                posixpath.normpath(component_dir)

        name = workload if workload in services else next((n for n, s in services.items() if builds_component(s)), None)
        if name is None:
            raise DeployError(f"No service in {target.path} is named '{workload}' or builds '{component_dir}'.")

        svc = services[name]
        result = InjectResult()
        environment = svc.get("environment")
        if environment is None:
            svc["environment"] = environment = {}
        for s in env:
            # Secrets come from the shell or an untracked .env at `docker compose up` time.
            value = s.value if s.secret is None else f"${{{s.name}:-}}"
            if isinstance(environment, list):
                entry = f"{s.name}={value}"
                idx = next((i for i, e in enumerate(environment) if str(e).split("=", 1)[0] == s.name), None)
                if idx is None:
                    environment.append(entry)
                else:
                    environment[idx] = entry
            else:
                environment[s.name] = value
            if s.secret:
                result.manual_steps.append(f"For local runs, export {s.name} (or put it in an untracked .env) "
                                           "before `docker compose up`.")

        new_text = dump_all(y, [doc])
        if new_text != text:
            result.edits.append(FileEdit(target.path, new_text, "inject OpenTelemetry settings"))
            result.notes.append(f"{target.path}: set {len(env)} OTEL_* variables on service '{name}'")
        else:
            result.notes.append(f"{target.path}: OpenTelemetry settings already present")
        return result
