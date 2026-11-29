"""Compile: the backend adapter turns the neutral specs into config-as-code (Terraform for Grafana)."""
from __future__ import annotations

import tempfile
from pathlib import Path

from ..adapters import CompileInput, adapter_for
from ..tools import ToolError as AdapterError  # adapter or tool failures
from ..pipeline import OPERABILITY_DIR, RunContext, StageFailed


def run(ctx: RunContext) -> None:
    try:
        adapter = adapter_for(ctx.profile)
        files, notes = adapter.compile(CompileInput(
            manifest=ctx.state["manifest"], profile=ctx.profile, intake=ctx.intake, slos=ctx.state["slos"],
            alerts=ctx.state["alerts"], dashboard=ctx.state["dashboard"],
            runbook_base_url=ctx.state.get("runbook_base_url")))
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in files.items():
                (Path(tmp) / name).write_text(content)
            adapter.format(Path(tmp))
            formatted = {name: (Path(tmp) / name).read_text() for name in files}
    except AdapterError as exc:
        raise StageFailed(str(exc)) from exc
    for note in notes:
        ctx.log(note)
    for name, content in sorted(formatted.items()):
        ctx.write(f"{OPERABILITY_DIR}/{adapter.output_dir}/{name}", content, f"{adapter.name} config")
    ctx.state["adapter"] = adapter
    ctx.log(f"{len(files)} {adapter.name} files in {OPERABILITY_DIR}/{adapter.output_dir}/")
