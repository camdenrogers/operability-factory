"""Readiness score: 0-100 against the profile's weighted checklist.

Each check looks at a view of the repo, so the same code scores the original repo ("before") and the
working copy with the factory's changes ("after"). States:
  pass       the repo shows it
  projected  configured in the repo, but only provable once deployed (telemetry actually arriving)
  fail       missing
`opfactory verify` (later milestone) turns projected into pass after deploy.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from .discovery import Repo

OPS = "operability"


class RepoView(Repo):
    """A repo as it was before some changes: changed files read as their earlier content (or absent)."""

    def __init__(self, root: Path, overrides: dict[str, str | None] | None = None):
        super().__init__(root)
        self.overrides = overrides or {}

    def files(self) -> list[str]:
        base = set(super().files())
        base -= {p for p, text in self.overrides.items() if text is None}
        base |= {p for p, text in self.overrides.items() if text is not None}
        return sorted(base)

    def read(self, rel: str) -> str | None:
        if rel in self.overrides:
            return self.overrides[rel]
        return super().read(rel)

    def exists(self, rel: str) -> bool:
        return self.read(rel) is not None


@dataclass
class CheckResult:
    name: str
    weight: int
    state: str  # pass | projected | fail
    evidence: str


@dataclass
class Score:
    score: int
    verified_score: int  # counting only "pass"
    checks: list[CheckResult]

    def as_dict(self) -> dict:
        return {"score": self.score, "verified_score": self.verified_score,
                "checks": [asdict(c) for c in self.checks]}


def score(view: RepoView, weights: dict[str, int], *, component, pack, health_endpoint: str | None,
          ci: str | None, journeys: int) -> Score:
    results = []
    for name, weight in weights.items():
        fn = CHECKS.get(name)
        if fn is None:
            results.append(CheckResult(name, weight, "fail", "unknown check name in profile"))
            continue
        state, evidence = fn(view, component=component, pack=pack, health_endpoint=health_endpoint,
                             ci=ci, journeys=journeys)
        results.append(CheckResult(name, weight, state, evidence))
    total = sum(weights.values()) or 1
    projected = sum(r.weight for r in results if r.state in ("pass", "projected"))
    verified = sum(r.weight for r in results if r.state == "pass")
    return Score(round(100 * projected / total), round(100 * verified / total), results)


# --- checks -------------------------------------------------------------------------------------

def _grep(view: RepoView, pattern: str, suffixes=(".yaml", ".yml", ".tf", ".json", ".txt", ".toml", ".py")) -> str | None:
    """First file whose text matches `pattern`."""
    rx = re.compile(pattern)
    for f in view.files():
        if f.endswith(suffixes):
            text = view.read(f) or ""
            if rx.search(text):
                return f
    return None


def _alerts(view: RepoView) -> list[dict]:
    text = view.read(f"{OPS}/alerts.yaml")
    return (yaml.safe_load(text) or {}).get("alerts", []) if text else []


def _instrumented(view, *, component, pack, **_) -> tuple[bool, str]:
    if pack is None:
        return False, f"no language pack for {component.language}"
    problems = pack.verify(view, component)
    return (not problems), ("OpenTelemetry SDK installed and start command wrapped" if not problems
                            else "; ".join(problems))


def _telemetry(signal: str):
    def check(view, **kw):
        ok, evidence = _instrumented(view, **kw)
        if ok:
            return "projected", f"{evidence}; {signal} export configured, arrival checked after deploy"
        found = _grep(view, r"opentelemetry|OTEL_EXPORTER")
        return ("projected", f"OpenTelemetry referenced in {found}") if found else ("fail", f"no {signal} instrumentation")
    return check


def _slo_per_journey(view, *, journeys, **_):
    slos = [f for f in view.files() if f.startswith(f"{OPS}/openslo/") and f.endswith(".yaml")]
    if slos and journeys:
        covered = {yaml.safe_load(view.read(f))["metadata"]["displayName"].split(":")[0] for f in slos}
        return ("pass" if len(covered) >= journeys else "fail"), f"{len(slos)} OpenSLO SLOs covering {len(covered)}/{journeys} journeys"
    found = _grep(view, r"kind:\s*SLO\b|grafana_slo|google_monitoring_slo")
    return ("pass", f"SLO definitions in {found}") if found else ("fail", "no SLOs defined")


def _burn_rate_alerts(view, **_):
    alerts = [a for a in _alerts(view) if a.get("kind") == "burn-rate"]
    if alerts:
        return "pass", f"{len(alerts)} multi-window burn-rate alerts"
    found = _grep(view, r"burn[_ -]?rate")
    return ("pass", f"burn-rate alerting in {found}") if found else ("fail", "no burn-rate alerts")


def _alert_runbooks(view, **_):
    alerts = _alerts(view)
    if not alerts:
        return "fail", "no alerts to check"
    missing = [a["name"] for a in alerts if not view.exists(f"{OPS}/{a['runbook']}")]
    return ("pass" if not missing else "fail"), f"{len(alerts) - len(missing)}/{len(alerts)} alerts have a runbook"


def _dashboard(view, **_):
    found = _grep(view, r'resource\s+"grafana_dashboard"|"panels"\s*:|google_monitoring_dashboard')
    return ("pass", f"dashboard defined in {found}") if found else ("fail", "no dashboard as code")


def _heartbeat(view, **_):
    if any(a.get("kind") == "heartbeat" for a in _alerts(view)):
        return "pass", "not-reporting alert on missing telemetry"
    found = _grep(view, r"absent(_over_time)?\(")
    return ("pass", f"absence alert in {found}") if found else ("fail", "no alert when the service stops reporting")


def _owner(view, **_):
    for f in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"):
        if view.exists(f):
            return "pass", f"{f} present"
    return "fail", "no CODEOWNERS file"


def _health(view, *, health_endpoint, **_):
    if not health_endpoint:
        return "fail", "no health endpoint found in code"
    probes = _grep(view, r"(readiness|liveness|startup)Probe|healthcheck:", suffixes=(".yaml", ".yml"))
    return ("pass", f"{health_endpoint}, probes in {probes}") if probes else ("fail", f"{health_endpoint} exists but no probes")


def _ci(view, *, ci, **_):
    return ("pass", f"{ci} pipelines") if ci else ("fail", "no CI/CD found")


def _alerting_proven(view, **_):
    return "fail", "prove an alert fires end to end with the fault-injection demo"


def _contact_point(view, **_):
    found = _grep(view, r'resource\s+"(grafana_contact_point|google_monitoring_notification_channel)"', suffixes=(".tf",))
    return ("pass", f"contact point in {found}") if found else ("fail", "alerts have nowhere to go")


CHECKS = {
    "traces_exported": _telemetry("traces"),
    "metrics_exported": _telemetry("metrics"),
    "logs_exported": _telemetry("logs"),
    "slo_per_journey": _slo_per_journey,
    "burn_rate_alerts": _burn_rate_alerts,
    "alert_runbooks": _alert_runbooks,
    "dashboard": _dashboard,
    "heartbeat_alert": _heartbeat,
    "owner_recorded": _owner,
    "health_endpoint": _health,
    "ci_cd": _ci,
    "alerting_proven": _alerting_proven,
    "contact_point": _contact_point,
}
