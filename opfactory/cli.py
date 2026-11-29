"""opfactory command line.

  opfactory draft <repo-url-or-path>     agent drafts services/<name>/intake.yaml for a human to review
  opfactory onboard services/<name>      run the pipeline for a service (dir with intake.yaml, or the file)
  opfactory pr services/<name>           open or update the PR for the last reviewed run (the approval step)
  opfactory platform bootstrap-gcp       admin, once: create the factory's GCP project, CI identities and secrets
  opfactory platform deploy-collector    admin: open a PR that deploys the central OpenTelemetry collector
  opfactory platform link-collector --endpoint URL   admin: use a collector the platform team already runs
  opfactory platform status              admin: collector mode, deploy PR, and whether its telemetry arrives
  opfactory verify services/<name>       after deploy: telemetry arriving? an alert fired? (verified readiness)
  opfactory demo traffic services/<name> [--minutes 30 --rps 1]      journey traffic against the service's url
  opfactory demo fault services/<name> start|stop|status [--error-rate 0.5 --latency-ms 0 --minutes 10]
  opfactory demo alerts services/<name>  the service's alert rules and their live state
  opfactory schema                       write JSON Schemas for profile, intake and manifest to schemas/

Agent steps (intake drafting, Helm edits, runbook notes) use Claude when ANTHROPIC_API_KEY is set and the
profile's agent is enabled. --no-agent runs fully deterministically.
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
    onboard.add_argument("--no-agent", action="store_true", help="deterministic mode: no LLM calls")

    draft = sub.add_parser("draft", help="draft an intake for a repo with the agent")
    draft.add_argument("repo", help="git URL or local path")
    draft.add_argument("--name", help="service name (default: the agent proposes one)")
    draft.add_argument("--ref", help="branch, tag or commit to read")
    draft.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))
    draft.add_argument("--force", action="store_true", help="overwrite an existing intake.yaml")

    pr = sub.add_parser("pr", help="open or update the PR for the last run (after reviewing it)")
    pr.add_argument("service", help="services/<name> directory or path to an intake.yaml")
    pr.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))
    pr.add_argument("--out", help="run directory (default: workspace/runs/<service>-<env>)")
    pr.add_argument("--dry-run", action="store_true", help="print the PR description; don't touch GitHub")

    platform = sub.add_parser("platform", help="platform admin actions (central collector)")
    psub = platform.add_subparsers(dest="action", required=True)
    for name, text in [("bootstrap-gcp", "create the factory's own GCP project, CI identities and secrets (once)"),
                       ("deploy-collector", "open a PR that deploys a new central collector"),
                       ("link-collector", "record an existing central collector in the profile"),
                       ("status", "show the central collector's state")]:
        a = psub.add_parser(name, help=text)
        a.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))
        if name == "deploy-collector":
            a.add_argument("--dry-run", action="store_true", help="validate and print the bundle; don't open a PR")
        if name == "link-collector":
            a.add_argument("--endpoint", required=True, help="OTLP/HTTP endpoint, e.g. http://otel.observability.svc:4318")

    ver = sub.add_parser("verify", help="check telemetry and alerting for a deployed service")
    ver.add_argument("service")
    ver.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))

    demo = sub.add_parser("demo", help="demo tooling: traffic, fault switch, alert states")
    dsub = demo.add_subparsers(dest="action", required=True)
    tr = dsub.add_parser("traffic", help="send journey traffic to the service's url")
    tr.add_argument("service")
    tr.add_argument("--minutes", type=float, default=30)
    tr.add_argument("--rps", type=float, default=1.0)
    fa = dsub.add_parser("fault", help="start, stop or show the service's injected fault")
    fa.add_argument("service")
    fa.add_argument("switch", choices=["start", "stop", "status"])
    fa.add_argument("--error-rate", type=float, default=0.5)
    fa.add_argument("--latency-ms", type=int, default=0)
    fa.add_argument("--minutes", type=float, default=10)
    al = dsub.add_parser("alerts", help="the service's alert rules and their live state")
    al.add_argument("service")
    for p in (fa, al):
        p.add_argument("--profile", default=str(ROOT / "profiles" / "default.yaml"))

    sub.add_parser("schema", help="write JSON Schemas to schemas/")

    args = parser.parse_args(argv)
    if args.command == "schema":
        return _schema()
    if args.command == "draft":
        return _draft(args)
    if args.command == "pr":
        return _pr(args)
    if args.command == "platform":
        return _platform(args)
    if args.command in ("verify", "demo"):
        return _demo(args)
    return _onboard(args)


def _agent(profile: FactoryProfile, disabled: bool):
    """An LLM handle, or None (with the reason printed) for deterministic mode."""
    from .agent import LLM
    from .secrets import get_setting
    if disabled or not profile.agent.enabled:
        print("Agent: off (deterministic mode)\n")
        return None
    if not get_setting("ANTHROPIC_API_KEY"):
        print("Agent: off (ANTHROPIC_API_KEY not set)\n")
        return None
    print(f"Agent: on ({profile.agent.model})\n")
    return LLM(model=profile.agent.model)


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
                       out_dir=Path(args.out) if args.out else None, on_update=show,
                       llm=_agent(profile, args.no_agent))

    ok = all(r.status == "done" for r in ctx.results)
    print(f"\n{len(ctx.changes)} files changed. Output: {ctx.out_dir}")
    print(f"  changes.diff   all changes as one diff\n  changes/       changed files only\n  run.json       stage log")
    if "agent_usage" in ctx.state:
        print(f"Agent usage: {ctx.state['agent_usage'].summary()}")
    if ctx.manual_steps:
        print("\nManual steps (will go in the PR description):")
        for i, step in enumerate(dict.fromkeys(ctx.manual_steps), 1):
            print(f"  {i}. " + step.replace("\n", "\n     "))
    return 0 if ok else 1


def _draft(args) -> int:
    import re

    from . import WORKSPACE
    from .agent import AgentError
    from .agent.intake_draft import draft_intake, to_intake_yaml
    from .discovery import Repo, discover
    from .models.intake import RepoSource
    from .source import SourceError, checkout

    try:
        profile = FactoryProfile.load(args.profile)
    except (ValidationError, ValueError) as exc:
        print(f"error: invalid profile:\n{exc}", file=sys.stderr)
        return 2
    llm = _agent(profile, disabled=False)
    if llm is None:
        print("error: drafting needs the agent (set ANTHROPIC_API_KEY and enable agent in the profile)", file=sys.stderr)
        return 2
    is_url = re.match(r"^(https?://|git@)", args.repo) is not None
    source = RepoSource(url=args.repo, ref=args.ref) if is_url else RepoSource(path=args.repo)
    slug = re.sub(r"[^a-z0-9]+", "-", args.repo.lower()).strip("-")[-60:]
    try:
        path, desc = checkout(source, WORKSPACE / "drafts" / slug)
    except SourceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    repo = Repo(path)
    facts = discover(repo)
    if not facts.components:
        print("error: no service code found (no dependency manifest)", file=sys.stderr)
        return 1
    print(f"Reading {desc}: {len(facts.files)} files, components: "
          + ", ".join(f"{c.path} ({c.language})" for c in facts.components))
    try:
        draft, _, usage = draft_intake(llm, repo, facts, profile, name_hint=args.name)
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    name = args.name or draft.service_name
    out = ROOT / "services" / name / "intake.yaml"
    if out.exists() and not args.force:
        print(f"error: {out.relative_to(ROOT)} exists; use --force to overwrite", file=sys.stderr)
        return 1
    repo_field = {"url": args.repo, **({"ref": args.ref} if args.ref else {})} if is_url else {"path": args.repo}
    draft = draft.model_copy(update={"service_name": name})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(to_intake_yaml(draft, repo_field, single_component=len(facts.components) == 1))

    print(f"\nDraft for {name} ({draft.criticality}, owner: {draft.owner or 'unknown'})")
    for j in draft.journeys:
        print(f"  - {j.name}: {', '.join(j.routes)} [{', '.join(j.slis)}]\n      why: {j.why}")
    if draft.open_questions:
        print("\nOpen questions:")
        for q in draft.open_questions:
            print(f"  ? {q}")
    print(f"\nWrote {out.relative_to(ROOT)}. Review it, then: python -m opfactory onboard services/{name}")
    print(f"Agent usage: {usage.summary()}")
    return 0


def _pr(args) -> int:
    from .pipeline import default_out_dir
    from .pr import PRError, _load_run, open_pr, render_description

    intake_path = Path(args.service)
    intake_path = intake_path / "intake.yaml" if intake_path.is_dir() else intake_path
    try:
        profile = FactoryProfile.load(args.profile)
        intake = ServiceIntake.load(intake_path)
        run_dir = Path(args.out) if args.out else default_out_dir(intake)
        if args.dry_run:
            print(render_description(profile, intake, run_dir, _load_run(run_dir)))
            return 0
        result = open_pr(profile, intake, run_dir)
    except PRError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    action = "Opened" if result.created else "Updated"
    print(f"{action} {result.url}" + ("" if result.pushed else " (branch already up to date)"))
    return 0


def _platform(args) -> int:
    from . import platform as plat
    from .pr import PRError

    try:
        if args.action == "link-collector":
            plat.link_collector(Path(args.profile), args.endpoint)
            print(f"Linked: services onboarded with {args.profile} will send to {args.endpoint}")
            return 0
        if args.action == "bootstrap-gcp":
            from .platform_gcp import BootstrapError, bootstrap_gcp
            try:
                pending = bootstrap_gcp(Path(args.profile), log=lambda line: print("  " + line))
            except BootstrapError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print("\nStill to do:\n" + "\n".join(f"  - {p}" for p in pending) if pending else "\nBootstrap complete.")
            return 0
        profile = FactoryProfile.load(args.profile)
        if args.action == "status":
            print("\n".join(plat.collector_status(profile)))
            return 0
        bundle, result = plat.deploy_collector(profile, dry_run=args.dry_run)
    except (ValueError, ValidationError, PRError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Collector bundle valid ({len(bundle.files)} files); services will send to {bundle.endpoint}")
    for note in bundle.notes:
        print(f"  - {note}")
    if args.dry_run:
        for path, text in bundle.files.items():
            print(f"\n--- {path}\n{text}")
        return 0
    print(("Opened " if result.created else "Updated ") + result.url
          + ("" if result.pushed else " (branch already up to date)"))
    steps = "\n".join(f"  - {s}" for s in bundle.admin_steps) or "  nothing: the bootstrap already stored the secrets"
    print("\nBefore merging:\n" + steps)
    return 0


def _demo(args) -> int:
    from .demo import DemoError, alert_states, fault, run_traffic
    from .grafana_api import GrafanaError
    from .pipeline import default_out_dir
    from .verify import verify

    path = Path(args.service)
    intake = ServiceIntake.load(path / "intake.yaml" if path.is_dir() else path)
    try:
        if args.command == "verify":
            result = verify(FactoryProfile.load(args.profile), intake, default_out_dir(intake))
            for name, check in result.items():
                if name != "checked_at":
                    print(f"  {'✓' if check['ok'] else '✗'} {name:9} {check['evidence']}")
            return 0
        if args.action == "traffic":
            print(f"Sending journey traffic to {intake.url} for {args.minutes:g} min at ~{args.rps:g} req/s", flush=True)
            run_traffic(intake, args.minutes, args.rps, log=lambda line: print(line, flush=True))
            return 0
        profile = FactoryProfile.load(args.profile)
        if args.action == "fault":
            state = fault(intake, profile, args.switch, error_rate=args.error_rate, latency_ms=args.latency_ms,
                          minutes=args.minutes)
            print(json.dumps(state))
            return 0
        for a in alert_states(intake, profile):
            print(f"  {a['state']:9} {a['name']}")
        return 0
    except (DemoError, GrafanaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _schema() -> int:
    out = ROOT / "schemas"
    out.mkdir(exist_ok=True)
    for name, model in [("profile", FactoryProfile), ("intake", ServiceIntake), ("service", ServiceManifest)]:
        (out / f"{name}.schema.json").write_text(json.dumps(model.model_json_schema(), indent=2) + "\n")
        print(f"wrote schemas/{name}.schema.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
