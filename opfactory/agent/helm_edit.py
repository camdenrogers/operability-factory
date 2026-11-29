"""Add the OpenTelemetry env to a Helm chart. Accepted only if the chart still renders and the rendered
output differs from the original by exactly the new env entries on the service's containers."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path, PurePosixPath

import yaml
from pydantic import BaseModel

from ..deploy.base import EnvSetting
from ..deploy.helm_render import compare, containers, find_service_image, render, WORKLOAD_KINDS
from ..packs.base import FileEdit
from .brief import UNTRUSTED
from .llm import LLM, AgentError, Usage

SYSTEM = f"""You edit Helm charts. You make the smallest change that achieves the goal, in the chart's
existing style: if several workloads share an env helper or named template, add the variables there
once rather than repeating them. You never change anything else: no reformatting, no renamed
resources, no new resources, no changes to values that already exist. Secrets are referenced with
secretKeyRef by name; you never create Secret objects and never write secret values.

{UNTRUSTED}"""


class FileChange(BaseModel):
    path: str  # relative to the chart directory
    content: str  # the complete new file


class HelmEdit(BaseModel):
    files: list[FileChange]
    summary: str


def env_yaml(env: list[EnvSetting]) -> str:
    items = [{"name": s.name, "value": s.value} if s.secret is None else
             {"name": s.name, "valueFrom": {"secretKeyRef": {"name": s.secret, "key": s.name}}} for s in env]
    return yaml.safe_dump(items, sort_keys=False)


def add_env_to_chart(llm: LLM, repo_dir: Path, chart_rel: str, environment: str, names: set[str],
                     env: list[EnvSetting]) -> tuple[list[FileEdit], str, Usage]:
    chart = repo_dir / chart_rel
    before, sets = render(chart, environment)
    image = find_service_image(before, names)
    if image is None:
        raise AgentError(f"No container named {sorted(names)} in the rendered chart {chart_rel}; can't tell which "
                         "workload is the service.")
    if not compare(before, before, image, env):
        return [], "Chart already sets every OpenTelemetry variable", Usage()

    targets = [f"{d['kind']} {d['metadata']['name']} / container {c.get('name')}"
               for d in before if d.get("kind") in WORKLOAD_KINDS for c in containers(d) if c.get("image") == image]
    chart_files = [p for p in sorted(chart.rglob("*")) if p.is_file() and p.suffix in {".yaml", ".yml", ".tpl", ".txt"}]
    listing = "\n\n".join(f'<repo_file path="{p.relative_to(chart).as_posix()}">\n{p.read_text()}\n</repo_file>'
                          for p in chart_files)

    prompt = f"""Add these environment variables to every container that runs the service's image ({image}).
In the rendered chart (environment '{environment}') those containers are:
{chr(10).join('- ' + t for t in targets)}

Variables to add (exact names and values):
```yaml
{env_yaml(env)}```

Return only the files you change, each with its complete new content, paths relative to the chart root.

The chart:
{listing}"""

    def validate(edit: HelmEdit) -> list[str]:
        problems = []
        if not edit.files:
            return ["No files were changed."]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "chart"
            shutil.copytree(chart, work)
            for f in edit.files:
                rel = PurePosixPath(f.path)
                if rel.is_absolute() or ".." in rel.parts or not (work / rel).is_file():
                    problems.append(f"{f.path}: only existing files inside the chart may be changed")
                    continue
                (work / rel).write_text(f.content)
            if problems:
                return problems
            try:
                after, _ = render(work, environment, sets)
            except Exception as exc:  # helm's own message is the useful part
                return [f"helm template failed after the edit: {exc}"]
        return compare(before, after, image, env)

    edit, usage, attempts = llm.run("helm-env", SYSTEM, prompt, HelmEdit, validate, effort="high")
    edits = [FileEdit(f"{chart_rel}/{f.path}", f.content, "add OpenTelemetry settings (agent edit, render-verified)")
             for f in edit.files if (chart / f.path).read_text() != f.content]
    retries = len(attempts) - 1
    first_paragraph = edit.summary.strip().split("\n\n")[0]  # the full reasoning is visible in the diff
    note = first_paragraph + (f" (accepted after {retries} correction(s))" if retries > 0 else "")
    return edits, note, usage
