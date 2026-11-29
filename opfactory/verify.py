"""Verify an onboarded service in the backend and turn "projected" readiness into "verified".

Checks that metrics, traces and logs are arriving for the service in its environment, and whether one of
its alerts has fired (the end-to-end proof). Results are saved next to the run as verify.json.
"""
from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path

from .grafana_api import Grafana, GrafanaError
from .models import FactoryProfile, ServiceIntake
from .secrets import get_setting

LOGS_UID, TRACES_UID, STATE_HISTORY_UID = "grafanacloud-logs", "grafanacloud-traces", "grafanacloud-alert-state-history"
TELEMETRY_CHECKS = {"metrics_exported": "metrics", "traces_exported": "traces", "logs_exported": "logs"}


def verify(profile: FactoryProfile, intake: ServiceIntake, run_dir: Path) -> dict:
    g = profile.backend.grafana
    client = Grafana(g.url, g.prometheus_datasource_uid,
                     token=get_setting("GRAFANA_SA_TOKEN") or get_setting("GRAFANA_EDITOR_TOKEN"))
    svc, env = intake.name, intake.environment
    result: dict = {"checked_at": int(time.time())}

    def check(name: str, fn) -> None:
        try:
            ok, evidence = fn()
        except (GrafanaError, KeyError, ValueError, IndexError) as exc:
            ok, evidence = False, f"couldn't check: {exc}"
        result[name] = {"ok": ok, "evidence": evidence}

    def metrics():
        series = client.query(f'count(last_over_time(target_info{{job="{svc}",deployment_environment_name="{env}"}}[30m]))')
        return bool(series), "service metrics seen in the last 30 minutes" if series else "no metrics in 30 minutes"

    def traces():
        q = urllib.parse.urlencode({"tags": f"service.name={svc}", "limit": 1, "start": int(time.time()) - 86400,
                                    "end": int(time.time())})
        found = client.get(f"/api/datasources/proxy/uid/{TRACES_UID}/api/search?{q}").get("traces", [])
        return bool(found), f"traces in the last 24h (e.g. {found[0].get('rootTraceName')})" if found else "no traces in 24h"

    def logs():
        q = urllib.parse.urlencode({"query": f'sum(count_over_time({{service_name="{svc}"}}[24h]))'})
        data = client.get(f"/api/datasources/proxy/uid/{LOGS_UID}/loki/api/v1/query?{q}")["data"]["result"]
        n = int(float(data[0]["value"][1])) if data else 0
        return n > 0, f"{n} log lines in the last 24h"

    def alerting():
        # Grafana records every alert state change; any transition to Alerting for this service proves the chain.
        selector = f'{{from="state-history"}} |= `"service":"{svc}"` |= `"environment":"{env}"` |= `"current":"Alerting"`'
        q = urllib.parse.urlencode({"query": f"sum(count_over_time({selector}[7d]))"})
        data = client.get(f"/api/datasources/proxy/uid/{STATE_HISTORY_UID}/loki/api/v1/query?{q}")["data"]["result"]
        n = int(float(data[0]["value"][1])) if data else 0
        return n > 0, f"alerts fired {n} time(s) in the last 7 days" if n else "no alert has fired yet"

    check("metrics", metrics)
    check("traces", traces)
    check("logs", logs)
    check("alerting", alerting)
    (run_dir / "verify.json").write_text(json.dumps(result, indent=2))
    return result


def apply_verification(readiness_after: dict, verification: dict | None, weights: dict[str, int]) -> dict:
    """Readiness "after", with checks proven by verification marked pass (or fail if the signal is missing)."""
    if not verification:
        return readiness_after
    checks = []
    for c in readiness_after["checks"]:
        c = dict(c)
        signal = TELEMETRY_CHECKS.get(c["name"])
        if signal and c["state"] == "projected":
            v = verification.get(signal, {})
            c["state"], c["evidence"] = ("pass" if v.get("ok") else "projected"), v.get("evidence", c["evidence"])
        if c["name"] == "alerting_proven" and verification.get("alerting", {}).get("ok"):
            c["state"], c["evidence"] = "pass", verification["alerting"]["evidence"]
        checks.append(c)
    total = sum(weights.values()) or 1
    return {"score": round(100 * sum(c["weight"] for c in checks if c["state"] in ("pass", "projected")) / total),
            "verified_score": round(100 * sum(c["weight"] for c in checks if c["state"] == "pass") / total),
            "checks": checks}
