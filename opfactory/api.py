"""The engine's API for the UI (and anything else that drives the factory).

The Streamlit pages only call these functions and lay out what they return; every decision, check and
file write happens here or deeper in the engine. Each function is safe to call repeatedly.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import ROOT, WORKSPACE
from .models import FactoryProfile, ServiceIntake, ServiceManifest
from .models.specs import SLOSpec
from .pipeline import RunContext, StageResult, default_out_dir, run_pipeline  # noqa: F401 (StageResult: UI type)
from .secrets import get_setting

PROFILES = ROOT / "profiles"
SERVICES = ROOT / "services"


@dataclass
class Check:
    ok: bool
    message: str


@dataclass
class Connector:
    name: str
    kind: str  # source | backend | itsm | incident | cmdb
    available: bool
    description: str


# --- profile --------------------------------------------------------------------------------------

def profiles() -> list[str]:
    return sorted(p.stem for p in PROFILES.glob("*.yaml"))


def load_profile(name: str = "default") -> FactoryProfile:
    return FactoryProfile.load(PROFILES / f"{name}.yaml")


def update_profile(name: str, updates: dict[str, Any]) -> FactoryProfile:
    """Set values by dotted path (e.g. "tiers.tier-2.availability"), keeping the file's comments.

    The result is validated; if it's invalid the file is left unchanged and ValueError says why.
    """
    from .deploy.base import round_trip_yaml

    path = PROFILES / f"{name}.yaml"
    original = path.read_text()
    y = round_trip_yaml()
    data = y.load(original)
    for dotted, value in updates.items():
        keys = dotted.split(".")
        node = data
        for key in keys[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        last = keys[-1]
        if isinstance(node, list):
            node[int(last)] = value
        else:
            node[last] = value
    with path.open("w") as f:
        y.dump(data, f)
    try:
        return FactoryProfile.load(path)
    except Exception as exc:
        path.write_text(original)
        raise ValueError(f"Not saved: {exc}") from exc


# --- services and intake --------------------------------------------------------------------------

def services() -> list[str]:
    return sorted(p.parent.name for p in SERVICES.glob("*/intake.yaml"))


def load_intake(name: str) -> ServiceIntake:
    return ServiceIntake.load(SERVICES / name / "intake.yaml")


def intake_text(name: str) -> str:
    return (SERVICES / name / "intake.yaml").read_text()


def save_intake_text(name: str, text: str) -> ServiceIntake:
    """Validate, then save. The service directory is named after the intake's `name`."""
    intake = ServiceIntake.model_validate(yaml.safe_load(text) or {})
    if intake.name != name and (SERVICES / intake.name).exists():
        raise ValueError(f"A service named {intake.name!r} already exists")
    target = SERVICES / intake.name / "intake.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text if text.endswith("\n") else text + "\n")
    return intake


def new_intake_text(name: str, repo: str, owner: str, criticality: str) -> str:
    source = {"url": repo} if re.match(r"^(https?://|git@)", repo) else {"path": repo}
    data = {"name": name, "repo": source, "owner": owner, "criticality": criticality, "environment": "test",
            "journeys": [{"name": "Main journey", "routes": ["GET /"], "slis": ["availability", "latency"]}]}
    return "# Service intake. Replace the placeholder journey with 2-3 real ones (or use Draft with agent).\n" \
        + yaml.safe_dump(data, sort_keys=False)


# --- connections ----------------------------------------------------------------------------------

def check_repo(repo: str) -> Check:
    if not re.match(r"^(https?://|git@)", repo):
        path = Path(repo) if Path(repo).is_absolute() else ROOT / repo
        return Check(path.is_dir(), f"Local directory {'found' if path.is_dir() else 'not found'}: {repo}")
    result = subprocess.run(["git", "ls-remote", "--heads", repo], capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        return Check(False, "Can't read the repository (wrong URL, or no access)")
    branches = len(result.stdout.splitlines())
    return Check(True, f"Reachable: {branches} branch{'es' if branches != 1 else ''}")


def scan_repo(repo: str, ref: str | None = None) -> dict:
    """What the factory sees in a repo: components, deploy configs, CI, owners, routes."""
    from .discovery import Repo, discover
    from .models.intake import RepoSource
    from .packs import pack_for
    from .source import checkout

    source = RepoSource(url=repo, ref=ref) if re.match(r"^(https?://|git@)", repo) else RepoSource(path=repo)
    slug = re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")[-60:]
    path, described = checkout(source, WORKSPACE / "scans" / slug)
    r = Repo(path)
    facts = discover(r)
    components = []
    for c in facts.components:
        pack = pack_for(c.language)
        d = pack.detect(r, c) if pack else None
        components.append({"path": c.path, "language": c.language, "supported": pack is not None,
                           "framework": d.framework if d else None, "routes": d.routes if d else []})
    return {"source": described, "files": len(facts.files), "components": components,
            "deploy": [f"{t.kind}: {t.path}" for t in facts.deploy_targets], "gitops": facts.gitops,
            "ci": facts.ci, "codeowners": facts.codeowners}


def check_grafana(profile: FactoryProfile) -> Check:
    from .grafana_api import Grafana, GrafanaError

    if profile.backend.type != "grafana":
        return Check(False, f"{profile.backend.type} backend isn't implemented yet")
    g = profile.backend.grafana
    problems = []
    for var in ("GRAFANA_SA_TOKEN", "GRAFANA_EDITOR_TOKEN"):  # read-only token first
        token = get_setting(var)
        if not token:
            continue
        try:
            return Check(True, Grafana(g.url, g.prometheus_datasource_uid, token=token).health() + f" (using {var})")
        except GrafanaError as exc:
            problems.append(f"{var}: {exc}")
    return Check(False, "; ".join(problems) or "No Grafana token set (GRAFANA_SA_TOKEN)")


def check_agent(profile: FactoryProfile) -> Check:
    if not profile.agent.enabled:
        return Check(False, "Agent disabled in the profile")
    if not get_setting("ANTHROPIC_API_KEY"):
        return Check(False, "ANTHROPIC_API_KEY not set")
    return Check(True, f"Ready ({profile.agent.model})")


def connectors() -> list[Connector]:
    return [
        Connector("Git repository", "source", True, "Service code, deploy config, CI and owners"),
        Connector("Grafana Cloud", "backend", True, "Telemetry, SLOs, alerts and dashboards"),
        Connector("Dynatrace", "backend", False, "Backend adapter (interface defined, not implemented)"),
        Connector("GCP Cloud Monitoring", "backend", False, "Backend adapter (interface defined, not implemented)"),
        Connector("ServiceNow", "itsm", False, "Owners and criticality from the CMDB; change records for PRs"),
        Connector("PagerDuty", "incident", False, "Route alerts to the owning team's escalation policy"),
        Connector("CMDB", "cmdb", False, "Service catalogue: owners, tiers, dependencies"),
    ]


# --- drafting, running, reviewing -----------------------------------------------------------------

def draft_intake(repo: str, name: str | None, profile: FactoryProfile, ref: str | None = None):
    """Agent drafts an intake for a repo; saved to services/<name>/intake.yaml. Returns (name, draft, usage)."""
    from .agent import LLM
    from .agent.intake_draft import draft_intake as draft, to_intake_yaml
    from .discovery import Repo, discover
    from .models.intake import RepoSource
    from .source import checkout

    is_url = re.match(r"^(https?://|git@)", repo) is not None
    source = RepoSource(url=repo, ref=ref) if is_url else RepoSource(path=repo)
    slug = re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")[-60:]
    path, _ = checkout(source, WORKSPACE / "drafts" / slug)
    r = Repo(path)
    facts = discover(r)
    if not facts.components:
        raise ValueError("No service code found (no dependency manifest)")
    result, _, usage = draft(LLM(model=profile.agent.model), r, facts, profile, name_hint=name)
    name = name or result.service_name
    result = result.model_copy(update={"service_name": name})
    repo_field = {"url": repo, **({"ref": ref} if ref else {})} if is_url else {"path": repo}
    text = to_intake_yaml(result, repo_field, single_component=len(facts.components) == 1)
    target = SERVICES / name / "intake.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return name, result, usage


def run(name: str, profile: FactoryProfile, *, use_agent: bool, on_update=None) -> RunContext:
    from .agent import LLM

    llm = LLM(model=profile.agent.model) if use_agent and check_agent(profile).ok else None
    intake = load_intake(name)
    return run_pipeline(profile, intake, service_dir=SERVICES / name, on_update=on_update, llm=llm)


RUN_FIELDS = {"stages", "changes", "manual_steps", "readiness", "slos"}


def last_run(name: str) -> dict | None:
    """The service's most recent run, or None. A run saved by an older factory version (missing fields
    the UI needs) is returned with `"outdated": True` so pages can ask for a fresh run instead of failing."""
    path = default_out_dir(load_intake(name)) / "run.json"
    if not path.exists():
        return None
    run = json.loads(path.read_text())
    run["outdated"] = not RUN_FIELDS <= set(run)
    return run


@dataclass
class FileDiff:
    path: str
    new: bool
    reason: str
    diff: str
    added: int = 0
    removed: int = 0


def review(name: str) -> list[FileDiff]:
    """The last run's changes, one diff per file, in a stable order: code and deploy first, then operability/."""
    out_dir = default_out_dir(load_intake(name))
    run_info = last_run(name)
    if not run_info:
        return []
    per_file: dict[str, list[str]] = {}
    current = None
    for line in (out_dir / "changes.diff").read_text().splitlines(keepends=True):
        if line.startswith("--- "):
            current = None
            pending = line
            continue
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            per_file[current] = [pending, line]
            continue
        if current:
            per_file[current].append(line)
    files = []
    for c in run_info["changes"]:
        body = "".join(per_file.get(c["path"], []))
        added = sum(1 for ln in body.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in body.splitlines() if ln.startswith("-") and not ln.startswith("---"))
        files.append(FileDiff(c["path"], c["new"], c["reason"], body, added, removed))
    return sorted(files, key=lambda f: (f.path.startswith(("operability/", ".github/")), f.path))


def manifest_text(name: str) -> str:
    edited = SERVICES / name / "service.yaml"
    if edited.exists():
        return edited.read_text()
    generated = default_out_dir(load_intake(name)) / "changes" / "operability" / "service.yaml"
    return generated.read_text() if generated.exists() else ""


def save_manifest_text(name: str, text: str) -> ServiceManifest:
    """Human edits to service.yaml. Owner, tier, description, dependencies and journeys from this file
    override the intake on the next run; detected fields are refreshed from the repo."""
    manifest = ServiceManifest.model_validate(yaml.safe_load(text) or {})
    (SERVICES / name / "service.yaml").write_text(text if text.endswith("\n") else text + "\n")
    return manifest


def has_manifest_edits(name: str) -> bool:
    return (SERVICES / name / "service.yaml").exists()


def discard_manifest_edits(name: str) -> None:
    (SERVICES / name / "service.yaml").unlink(missing_ok=True)


def approve(name: str, profile: FactoryProfile):
    """Open or update the PR for the last run: the human approval step."""
    from .pr import open_pr
    intake = load_intake(name)
    return open_pr(profile, intake, default_out_dir(intake))


# --- result ---------------------------------------------------------------------------------------

def pr_status(name: str, profile: FactoryProfile) -> dict | None:
    from .pr import PRError, github_slug
    intake = load_intake(name)
    try:
        slug = github_slug(intake.repo.url)
    except PRError:
        return None
    out = subprocess.run(["gh", "pr", "list", "--repo", slug, "--head", profile.pull_request.branch, "--state", "all",
                          "--limit", "1", "--json", "url,state,number,title"],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    prs = json.loads(out) if out else []
    return prs[0] if prs else None


def dashboard_url(name: str, profile: FactoryProfile) -> str | None:
    if profile.backend.type != "grafana":
        return None
    intake = load_intake(name)
    uid = f"{intake.name}-{intake.environment}"[:40]
    return f"{profile.backend.grafana.url.rstrip('/')}/d/{uid}"


@dataclass
class SloStatus:
    name: str
    journey: str
    target: float
    sli: float | None = None
    budget_remaining: float | None = None
    note: str = ""


def slo_status(name: str, profile: FactoryProfile) -> list[SloStatus]:
    """Each SLO's SLI over its window, queried live from the backend."""
    from .adapters.grafana import promql
    from .grafana_api import Grafana, GrafanaError

    run_info = last_run(name) or {}
    specs = [SLOSpec.model_validate(s) for s in run_info.get("slos", [])]
    out = []
    g = profile.backend.grafana
    token = get_setting("GRAFANA_SA_TOKEN") or get_setting("GRAFANA_EDITOR_TOKEN")
    client = Grafana(g.url, g.prometheus_datasource_uid, token=token) if g else None
    for s in specs:
        status = SloStatus(s.name, s.journey, s.target)
        good, total = promql.good_total(s)
        query = f"sum(increase({good}[{s.window}])) / sum(increase({total}[{s.window}]))"
        try:
            result = client.query(query) if client else []
            value = float(result[0]["value"][1]) if result else math.nan
            if math.isnan(value):  # no series, or 0/0: counters exist but haven't grown within the window
                status.note = "not enough traffic in the window yet"
            else:
                status.sli = value
                status.budget_remaining = 1 - (1 - value) / (1 - s.target)
        except (GrafanaError, ValueError, KeyError) as exc:
            status.note = str(exc)
        out.append(status)
    return out


def platform_status(profile: FactoryProfile) -> list[str]:
    from .platform import collector_status
    return collector_status(profile)



def deploy_collector(profile: FactoryProfile):
    """Admin: open (or update) the PR that deploys the central collector. Returns (bundle, PR result)."""
    from .platform import deploy_collector as deploy
    return deploy(profile)


def link_collector(profile_name: str, endpoint: str) -> None:
    """Admin: use a collector the platform team already runs."""
    from .platform import link_collector as link
    link(PROFILES / f"{profile_name}.yaml", endpoint)


# --- demo and verification ------------------------------------------------------------------------

def _demo_dir() -> Path:
    path = WORKSPACE / "demo"
    path.mkdir(parents=True, exist_ok=True)
    return path


def start_traffic(name: str, minutes: float, rps: float) -> None:
    """Journey traffic in a background process (so it survives page reloads); stop with stop_traffic."""
    import os
    import sys

    stop_traffic(name)
    log = (_demo_dir() / f"{name}-traffic.log").open("w")
    proc = subprocess.Popen([sys.executable, "-m", "opfactory", "demo", "traffic", str(SERVICES / name),
                             "--minutes", str(minutes), "--rps", str(rps)], cwd=ROOT, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    (_demo_dir() / f"{name}-traffic.json").write_text(json.dumps({"pid": proc.pid, "minutes": minutes, "rps": rps}))


def traffic_status(name: str) -> dict:
    import os

    info_path = _demo_dir() / f"{name}-traffic.json"
    log_path = _demo_dir() / f"{name}-traffic.log"
    last = (log_path.read_text().strip().splitlines() or [""])[-1] if log_path.exists() else ""
    if not info_path.exists():
        return {"running": False, "last": last}
    info = json.loads(info_path.read_text())
    try:
        os.kill(info["pid"], 0)
        running = True
    except OSError:
        running = False
    return {"running": running, "last": last, **info}


def stop_traffic(name: str) -> None:
    import os
    import signal

    status = traffic_status(name)
    if status.get("running"):
        os.kill(status["pid"], signal.SIGTERM)
    (_demo_dir() / f"{name}-traffic.json").unlink(missing_ok=True)


def fault(name: str, profile: FactoryProfile, action: str, **kwargs) -> dict:
    from .demo import fault as switch
    return switch(load_intake(name), profile, action, **kwargs)


def alerts(name: str, profile: FactoryProfile) -> list[dict]:
    from .demo import alert_states
    return alert_states(load_intake(name), profile)


def verify(name: str, profile: FactoryProfile) -> dict:
    from .verify import verify as run_verify
    intake = load_intake(name)
    return run_verify(profile, intake, default_out_dir(intake))


def readiness(name: str, profile: FactoryProfile) -> dict | None:
    """Readiness before / after for the last run, with post-deploy verification applied to "after"."""
    from .verify import apply_verification

    run_info = last_run(name)
    if not run_info or not run_info.get("readiness"):
        return None
    path = default_out_dir(load_intake(name)) / "verify.json"
    verification = json.loads(path.read_text()) if path.exists() else None
    return {"before": run_info["readiness"]["before"],
            "after": apply_verification(run_info["readiness"]["after"], verification, profile.readiness_weights),
            "verified_at": verification.get("checked_at") if verification else None}
