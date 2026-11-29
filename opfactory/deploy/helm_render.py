"""Render a Helm chart and compare renders: the validator behind agent-made chart edits."""
from __future__ import annotations

import copy
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from .base import EnvSetting

WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
PLACEHOLDER = "opfactory-validate"


class RenderError(Exception):
    pass


def helm_available() -> bool:
    return shutil.which("helm") is not None


def render(chart: Path, environment: str, extra_set: dict[str, str] | None = None) -> tuple[list[dict], dict[str, str]]:
    """Render with values.yaml and values-<environment>.yaml (if present).

    Values marked `required` in templates are filled with a placeholder, discovered one at a time,
    so any chart renders without knowing its values in advance. Returns (docs, the --set values used).
    """
    sets = dict(extra_set or {})
    files = [f for f in (chart / "values.yaml", chart / f"values-{environment}.yaml") if f.exists()]
    for _ in range(10):
        cmd = ["helm", "template", "opfactory", str(chart)]
        for f in files:
            cmd += ["-f", str(f)]
        for k, v in sets.items():
            cmd += ["--set-string", f"{k}={v}"]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode == 0:
            return [d for d in yaml.safe_load_all(result.stdout) if isinstance(d, dict)], sets
        m = re.search(r"execution error at \([^)]*\): ([\w.\-]+) is required", result.stderr)
        if not m or m.group(1) in sets:
            raise RenderError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "helm template failed")
        sets[m.group(1)] = PLACEHOLDER
    raise RenderError("Too many required values to fill")


def containers(doc: dict) -> list[dict]:
    """The containers of a workload, whatever its kind."""
    spec = doc.get("spec") or {}
    if doc.get("kind") == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    pod = ((spec.get("template") or {}).get("spec")) or {}
    return pod.get("containers") or []


def find_service_image(docs: list[dict], names: set[str]) -> str | None:
    """Image of the service's main container: a container (or its workload) named after the service/component."""
    for doc in docs:
        if doc.get("kind") not in WORKLOAD_KINDS:
            continue
        for c in containers(doc):
            if c.get("name") in names or (doc.get("metadata") or {}).get("name") in names:
                return c.get("image")
    return None


def _key(doc: dict) -> tuple[str, str]:
    return doc.get("kind", ""), (doc.get("metadata") or {}).get("name", "")


def _env_ok(env: list[dict], want: EnvSetting) -> bool:
    for e in env:
        if e.get("name") != want.name:
            continue
        if want.secret is None:
            return str(e.get("value")) == want.value
        ref = ((e.get("valueFrom") or {}).get("secretKeyRef")) or {}
        return ref.get("name") == want.secret and ref.get("key") == want.name and ref.get("optional") is True
    return False


def compare(before: list[dict], after: list[dict], image: str, env: list[EnvSetting]) -> list[str]:
    """Problems with an edit. The only allowed change: `env` added to every container running `image`."""
    problems = []
    new_names = {s.name for s in env}
    b, a = {_key(d): d for d in before}, {_key(d): d for d in after}
    if set(b) != set(a):
        added, removed = sorted(set(a) - set(b)), sorted(set(b) - set(a))
        problems.append(f"Rendered resources changed (added {added}, removed {removed}); only env may change.")
    targets = 0
    for key in sorted(set(a) & set(b)):
        before_doc, after_doc = copy.deepcopy(b[key]), copy.deepcopy(a[key])
        if key[0] in WORKLOAD_KINDS:
            for c in containers(after_doc):
                if c.get("image") == image:
                    targets += 1
                    missing = [s.name for s in env if not _env_ok(c.get("env") or [], s)]
                    if missing:
                        problems.append(f"{key[0]} {key[1]}, container {c.get('name')}: missing or wrong "
                                        f"{', '.join(missing)}")
            # Ignore the new variables on both sides; anything else that differs is an unwanted change.
            for doc in (before_doc, after_doc):
                for c in containers(doc):
                    if c.get("image") == image and "env" in c:
                        c["env"] = [e for e in c["env"] or [] if e.get("name") not in new_names]
                        if not c["env"]:
                            del c["env"]
        if before_doc != after_doc:
            problems.append(f"{key[0]} {key[1]} changed beyond the added environment variables.")
    if targets == 0:
        problems.append(f"No container running image {image} found after the edit.")
    return problems
