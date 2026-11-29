"""Pipeline engine: runs stages in order, records what each decided and why, and stops cleanly on failure.

The CLI and the UI both call `run_pipeline`. Stage functions live in opfactory/stages/.
"""
from __future__ import annotations

import difflib
import json
import shutil
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import WORKSPACE
from .models.intake import ServiceIntake
from .models.profile import FactoryProfile
from .secrets import redact

OPERABILITY_DIR = "operability"


class StageFailed(Exception):
    """A stage can't continue. The message is shown to the user as-is, so make it actionable."""


@dataclass
class LogEntry:
    decision: str
    why: str = ""


@dataclass
class StageResult:
    key: str
    title: str
    status: str = "pending"  # pending | running | done | failed | skipped
    seconds: float = 0.0
    log: list[LogEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class Change:
    path: str
    before: str | None  # None for a new file
    after: str
    reason: str


@dataclass
class RunContext:
    profile: FactoryProfile
    intake: ServiceIntake
    service_dir: Path | None  # services/<name>/ (holds a human-edited service.yaml, if any)
    out_dir: Path
    llm: Any = None  # agent.LLM when the agent is on; None = deterministic mode
    state: dict[str, Any] = field(default_factory=dict)  # stage outputs: repo, facts, manifest, slos, ...
    changes: dict[str, Change] = field(default_factory=dict)
    manual_steps: list[str] = field(default_factory=list)
    results: list[StageResult] = field(default_factory=list)
    _current: StageResult | None = None

    @property
    def repo_dir(self) -> Path:
        return self.out_dir / "repo"

    def log(self, decision: str, why: str = "") -> None:
        self._current.log.append(LogEntry(redact(decision), redact(why)))

    def warn(self, message: str) -> None:
        self._current.warnings.append(redact(message))

    def record_usage(self, usage) -> None:
        """Add one agent task's token usage to the run total and log it on the current stage."""
        from .agent import Usage
        total = self.state.setdefault("agent_usage", Usage())
        total.add(usage)
        self.log(f"Agent: {usage.summary()}")

    def write(self, rel: str, content: str, reason: str) -> None:
        """Write a file into the working copy and record it as a change (no-op if unchanged)."""
        path = self.repo_dir / rel
        before = path.read_text() if path.exists() else None
        if rel in self.changes:
            before = self.changes[rel].before
        if before == content:
            self.changes.pop(rel, None)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.changes[rel] = Change(rel, before, content, reason)

    def diff(self) -> str:
        out = []
        for rel in sorted(self.changes):
            c = self.changes[rel]
            out += difflib.unified_diff((c.before or "").splitlines(keepends=True), c.after.splitlines(keepends=True),
                                        fromfile=f"a/{rel}" if c.before is not None else "/dev/null",
                                        tofile=f"b/{rel}")
        return "".join(out)


Stage = tuple[str, str, Callable[[RunContext], None]]
Listener = Callable[[StageResult], None]


def default_out_dir(intake: ServiceIntake) -> Path:
    return WORKSPACE / "runs" / f"{intake.name}-{intake.environment}"


def run_pipeline(profile: FactoryProfile, intake: ServiceIntake, *, service_dir: Path | None = None,
                 out_dir: Path | None = None, on_update: Listener | None = None,
                 stages: list[Stage] | None = None, llm: Any = None) -> RunContext:
    """Run every stage. Pass an agent.LLM as `llm` to enable agent steps; None runs deterministically."""
    from .stages import STAGES

    ctx = RunContext(profile=profile, intake=intake, service_dir=service_dir,
                     out_dir=out_dir or default_out_dir(intake), llm=llm)
    ctx.out_dir.mkdir(parents=True, exist_ok=True)
    stages = stages or STAGES
    ctx.results = [StageResult(key, title) for key, title, _ in stages]
    notify = on_update or (lambda r: None)

    failed = False
    for (key, title, fn), result in zip(stages, ctx.results):
        if failed:
            result.status = "skipped"
            notify(result)
            continue
        ctx._current = result
        result.status = "running"
        notify(result)
        start = time.monotonic()
        try:
            fn(ctx)
            result.status = "done"
        except StageFailed as exc:
            result.status, result.error, failed = "failed", redact(str(exc)), True
        except Exception as exc:  # a bug, not a user problem: still fail cleanly, keep the trace in run.json
            result.status, failed = "failed", True
            result.error = redact(f"Internal error in {title}: {exc.__class__.__name__}: {exc}")
            result.log.append(LogEntry("traceback", redact(traceback.format_exc(limit=5))))
        result.seconds = round(time.monotonic() - start, 2)
        notify(result)
    ctx._current = None
    write_outputs(ctx)
    return ctx


def write_outputs(ctx: RunContext) -> None:
    """changes/ (only changed files), changes.diff, run.json. Deterministic apart from timings."""
    changes_dir = ctx.out_dir / "changes"
    if changes_dir.exists():
        shutil.rmtree(changes_dir)
    for rel, c in sorted(ctx.changes.items()):
        p = changes_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(c.after)
    (ctx.out_dir / "changes.diff").write_text(ctx.diff())
    run = {
        "service": ctx.intake.name,
        "environment": ctx.intake.environment,
        "source": ctx.state.get("source"),
        "ok": all(r.status == "done" for r in ctx.results),
        "stages": [asdict(r) for r in ctx.results],
        "changes": [{"path": c.path, "new": c.before is None, "reason": c.reason} for c in ctx.changes.values()],
        "manual_steps": ctx.manual_steps,
        "readiness": ctx.state.get("readiness"),
        "slos": [s.model_dump(mode="json") for s in ctx.state.get("slos", [])],
        "agent": ctx.state["agent_usage"].summary() if "agent_usage" in ctx.state else "off",
    }
    (ctx.out_dir / "run.json").write_text(redact(json.dumps(run, indent=2)))
