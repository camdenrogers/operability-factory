"""Demo tooling: traffic for a service's journeys, the fault switch, and live alert states.

Talks to the deployed service, the platform secret store and the backend. Changes nothing in any repo.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable
from functools import lru_cache

from .models import FactoryProfile, ServiceIntake

USER_AGENT = "Mozilla/5.0 (compatible; operability-factory-loadgen/1.0)"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


class DemoError(Exception):
    pass


# --- traffic --------------------------------------------------------------------------------------

def probe_plan(intake: ServiceIntake) -> list[list[tuple[str, str]]]:
    """One list of (method, path) steps per journey: its probes, or else its parameter-free GET routes."""
    plans = []
    for j in intake.journeys:
        steps = []
        for p in j.probe or [str(r) for r in j.route_refs() if r.method == "GET" and not re.search(r"[{<]", r.path)]:
            method, _, path = p.partition(" ") if " " in p.strip() else ("GET", "", p)
            steps.append((method.upper(), path.strip()))
        if steps:
            plans.append(steps)
    return plans


def _values(data, name: str) -> list:
    """All values of key `name` anywhere in a JSON document."""
    found = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k == name and isinstance(v, (str, int)):
                found.append(v)
            found += _values(v, name)
    elif isinstance(data, list):
        for item in data:
            found += _values(item, name)
    return found


def fill(path: str, previous) -> str | None:
    """Replace each {name} with a value of `name` (or `id`) from the previous response; distinct where possible."""
    names = PLACEHOLDER.findall(path)
    if not names:
        return path
    used: list = []
    for name in names:
        pool = _values(previous, name) or _values(previous, "id")
        if not pool:
            return None
        choices = [v for v in pool if v not in used] or pool
        used.append(random.choice(choices))
        path = PLACEHOLDER.sub(str(used[-1]), path, count=1)
    return path


def _request(method: str, url: str, timeout: float = 15) -> tuple[int, object]:
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            status = r.status
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError):
        return 0, None
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


def run_traffic(intake: ServiceIntake, minutes: float, rps: float, log: Callable[[str], None] = print,
                should_stop: Callable[[], bool] = lambda: False) -> Counter:
    """Send journey traffic at about `rps` requests per second for `minutes`. Returns counts by status."""
    if not intake.url:
        raise DemoError(f"{intake.name} has no url in its intake, so there's nowhere to send traffic.")
    plans = probe_plan(intake)
    if not plans:
        raise DemoError("No journey has probes or parameter-free GET routes to call.")
    base = intake.url.rstrip("/")
    counts: Counter = Counter()
    deadline, interval, last_report = time.time() + minutes * 60, 1.0 / rps, time.time()
    while time.time() < deadline and not should_stop():
        previous = None
        for method, path in random.choice(plans):
            started = time.time()
            target = fill(path, previous)
            if target is None:
                counts["skipped"] += 1
                break
            status, previous = _request(method, base + target)
            counts[status] += 1
            time.sleep(max(0.0, interval - (time.time() - started)))
        if time.time() - last_report >= 30:
            last_report = time.time()
            log(_summary(counts))
    log(_summary(counts) + " (done)")
    return counts


def _summary(counts: Counter) -> str:
    total = sum(v for k, v in counts.items() if k != "skipped")
    errors = sum(v for k, v in counts.items() if isinstance(k, int) and (k >= 500 or k == 0))
    by_status = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0])))
    return f"{total} requests, {errors} errors ({by_status})"


# --- fault switch ---------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _ingest_key(project: str, secret: str) -> str:
    from .platform_gcp import gcloud_path

    result = subprocess.run([gcloud_path(), "secrets", "versions", "access", "latest", f"--secret={secret}",
                             f"--project={project}"], capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise DemoError(f"Can't read the platform ingest key ({secret}) from project {project}.")
    return result.stdout.strip()


def fault(intake: ServiceIntake, profile: FactoryProfile, action: str, error_rate: float = 0.5,
          latency_ms: int = 0, minutes: float = 10) -> dict:
    """action: start | stop | status. Returns the service's fault state."""
    if not intake.url:
        raise DemoError(f"{intake.name} has no url in its intake.")
    if not intake.faults.enabled:
        raise DemoError(f"Fault injection is disabled for {intake.name} (intake faults.enabled).")
    gcp, d = profile.platform.gcp, profile.platform.collector.deploy
    if gcp is None or d is None or d.target != "cloud-run":
        raise DemoError("The fault switch uses the platform ingest key, which needs the Cloud Run collector.")
    method = {"start": "POST", "stop": "DELETE", "status": "GET"}[action]
    body = json.dumps({"error_rate": error_rate, "latency_ms": latency_ms, "minutes": minutes}).encode() \
        if action == "start" else None
    req = urllib.request.Request(intake.url.rstrip("/") + intake.faults.path, data=body, method=method, headers={
        "Authorization": f"Bearer {_ingest_key(gcp.project, d.ingest_key_secret)}",
        "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        hint = {401: "the service rejected the key", 404: "the fault hook isn't deployed (or not in an allowed "
                "environment)"}.get(exc.code, "")
        raise DemoError(f"Fault control returned {exc.code}" + (f": {hint}" if hint else "")) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise DemoError(f"Can't reach {intake.url}: {exc}") from exc


# --- alerts ---------------------------------------------------------------------------------------

def alert_states(intake: ServiceIntake, profile: FactoryProfile) -> list[dict]:
    """This service's alert rules in this environment, with their live state."""
    from .grafana_api import Grafana
    from .secrets import get_setting

    g = profile.backend.grafana
    client = Grafana(g.url, g.prometheus_datasource_uid,
                     token=get_setting("GRAFANA_SA_TOKEN") or get_setting("GRAFANA_EDITOR_TOKEN"))
    rules = client.get("/api/prometheus/grafana/api/v1/rules")
    out = []
    for group in rules.get("data", {}).get("groups", []):
        for r in group.get("rules", []):
            labels = r.get("labels") or {}
            if r.get("type") != "alerting":  # skip recording rules (e.g. the SLO plugin's grafana_slo_*)
                continue
            if labels.get("service") == intake.name and labels.get("environment") == intake.environment:
                out.append({"name": r["name"], "state": r.get("state"), "severity": labels.get("severity"),
                            "since": (r.get("alerts") or [{}])[0].get("activeAt")})
    return sorted(out, key=lambda a: (a["state"] != "firing", a["state"] != "pending", a["name"]))
