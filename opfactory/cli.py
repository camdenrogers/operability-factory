"""opfactory command line.

  opfactory onboard services/<name>      run the pipeline for a service (dir with intake.yaml, or the file)
  opfactory schema                       write JSON Schemas for profile, intake and manifest to schemas/
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import ROOT
from .models import FactoryProfile, ServiceIntake, ServiceManifest
from .pipeline import StageResult, run_pipeline

ICONS = {"pending": "·", "running": "…", "done": "✓", "failed": "✗", "skipped": "-"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opfactory", description="Operability Factory")
    sub = parser.add_subparsers(dest="command", required=True)

    onboard = sub.add_parser("onboard", help="run the pipeline for one service")
    onboard.add_argument("service", help="services/<name> directory or path to an intake.yaml")
    onboard.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))
    onboard.add_argument("--out", help="output directory (default: workspace/runs/<service>-<env>)")
    onboard.add_argument("-v", "--verbose", action="store_true", help="show every decision and why")

    sub.add_parser("schema", help="write JSON Schemas to schemas/")

    args = parser.parse_args(argv)
    if args.command == "schema":
        return _schema()
    return _onboard(args)


def _onboard(args) -> int:
    intake_path = Path(args.service)
    if intake_path.is_dir():
        intake_path = intake_path / "intake.yaml"
    try:
        profile = FactoryProfile.load(args.profile)
        intake = ServiceIntake.load(intake_path)
    except FileNotFoundError as exc:
        print(f"error: {exc.filename} not found", file=sys.stderr)
        return 2
    except (ValidationError, ValueError) as exc:
        print(f"error: invalid configuration:\n{exc}", file=sys.stderr)
        return 2

    print(f"Onboarding {intake.name} ({intake.environment}) with profile '{profile.name}'\n")

    def show(r: StageResult) -> None:
        if r.status in ("running", "pending"):
            return
        line = f"  {ICONS[r.status]} {r.title:<22} {r.status:<8} {r.seconds:>6.2f}s"
        print(line)
        if args.verbose:
            for entry in r.log:
                print(f"      - {entry.decision}" + (f"\n        why: {entry.why}" if entry.why else ""))
        for w in r.warnings:
            print(f"      ! {w}")
        if r.error:
            print("      " + r.error.replace("\n", "\n      "))

    ctx = run_pipeline(profile, intake, service_dir=intake_path.parent,
                       out_dir=Path(args.out) if args.out else None, on_update=show)

    ok = all(r.status == "done" for r in ctx.results)
    print(f"\n{len(ctx.changes)} files changed. Output: {ctx.out_dir}")
    print(f"  changes.diff   all changes as one diff\n  changes/       changed files only\n  run.json       stage log")
    if ctx.manual_steps:
        print("\nManual steps (will go in the PR description):")
        for i, step in enumerate(dict.fromkeys(ctx.manual_steps), 1):
            print(f"  {i}. " + step.replace("\n", "\n     "))
    return 0 if ok else 1


def _schema() -> int:
    out = ROOT / "schemas"
    out.mkdir(exist_ok=True)
    for name, model in [("profile", FactoryProfile), ("intake", ServiceIntake), ("service", ServiceManifest)]:
        (out / f"{name}.schema.json").write_text(json.dumps(model.model_json_schema(), indent=2) + "\n")
        print(f"wrote schemas/{name}.schema.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
