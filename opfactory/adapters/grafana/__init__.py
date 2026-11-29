"""Grafana Cloud adapter: SLOs, burn-rate alerts, heartbeat, contact point and dashboard as Terraform."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ... import TEMPLATES, WORKSPACE
from ...models.profile import GrafanaBackend, duration_seconds
from ..base import AdapterError, BackendAdapter, CompileInput
from . import promql
from .hcl import to_hcl

TEMPLATE_DIR = TEMPLATES / "terraform" / "grafana"
FILES = ["versions.tf", "variables.tf", "locals.tf", "main.tf", "alerts.tf", "dashboard.tf"]
PROVIDER_VERSION = "~> 4.55"


class GrafanaAdapter(BackendAdapter):
    name = "grafana"
    output_dir = "terraform"
    validation_summary = "terraform fmt and validate pass against the grafana provider"

    def __init__(self, settings: GrafanaBackend):
        self.settings = settings

    def otlp_endpoint(self) -> str:
        return self.settings.otlp_endpoint

    def collector_exporter(self, token_env: str) -> tuple[dict, dict, dict[str, str]]:
        """Grafana Cloud OTLP gateway with Basic auth: user = stack instance ID, password = access policy token."""
        extensions = {"basicauth/backend": {"client_auth": {"username": "${env:BACKEND_USER}",
                                                            "password": "${env:" + token_env + "}"}}}
        exporters = {"otlphttp/backend": {"endpoint": self.settings.otlp_endpoint,
                                          "auth": {"authenticator": "basicauth/backend"}}}
        return extensions, exporters, {"BACKEND_USER": self.settings.otlp_instance_id}

    def compile(self, inp: CompileInput) -> tuple[dict[str, str], list[str]]:
        m, p = inp.manifest, inp.profile
        notes = []
        slos = {}
        for s in inp.slos:
            good, total = promql.good_total(s)
            slos[s.name] = {"journey": s.journey, "description": s.description, "target": s.target,
                            "window": s.window, "good": good, "total": total}
        base = (inp.runbook_base_url or "").rstrip("/")
        burn_alerts, heartbeat = {}, None
        for a in inp.alerts:
            runbook_url = f"{base}/{a.runbook}" if base else a.runbook
            if a.kind == "burn-rate":
                slo = next(s for s in inp.slos if s.name == a.slo)
                burn_alerts[a.name] = {
                    "slo": a.slo, "severity": a.severity, "for_duration": a.for_duration, "factor": a.factor,
                    "long_window": a.long_window, "short_window": a.short_window,
                    "threshold": f"{a.threshold:.4f}", "lookback_seconds": duration_seconds(a.long_window),
                    "summary": a.summary, "runbook_url": runbook_url,
                    "expr": promql.burn_expr(slo, a.long_window, a.short_window, a.threshold),
                }
            else:
                heartbeat = {"for_duration": a.for_duration, "severity": a.severity, "summary": a.summary,
                             "runbook_url": runbook_url, "lookback_seconds": duration_seconds(a.absent_for),
                             "expr": promql.heartbeat_expr(m.name, m.environment, a.absent_for)}
        notes.append(f"Compiled {len(slos)} SLOs and {len(burn_alerts)} burn-rate alerts to PromQL "
                     "(OTel http.server.request.duration -> http_server_request_duration_seconds)")

        backend = None
        if inp.intake.terraform_backend:
            tb = inp.intake.terraform_backend
            config = dict(tb.config)
            key = "prefix" if tb.type == "gcs" else "key"
            suffix = f"{m.name}/{m.environment}" + ("/terraform.tfstate" if key == "key" else "")
            config[key] = f"{config.get(key, 'operability').rstrip('/')}/{suffix}"
            backend = {"type": tb.type, "config": config}
            notes.append(f"Remote state: {tb.type} backend, {key} {config[key]}")
        else:
            notes.append("No terraform_backend in the intake: state would be local to whoever applies. "
                         "Set one before CI applies this.")

        context = {
            "service": m.name, "environment": m.environment, "owner": m.owner, "tier": m.tier,
            "folder_title": p.folder_title(m.name, m.environment),
            "datasource_uid": self.settings.prometheus_datasource_uid,
            "provider_version": PROVIDER_VERSION, "backend": backend,
            "runbook_base_url": inp.runbook_base_url or "",
            "selector": promql.selector(m.name, m.environment),
            "slos": slos, "burn_alerts": burn_alerts, "heartbeat": heartbeat,
            "show_http_client": "http-api" in inp.dashboard.dependency_kinds,
            "dashboard_title": inp.dashboard.title,
        }
        env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), undefined=StrictUndefined,
                          keep_trailing_newline=True, trim_blocks=True, lstrip_blocks=True)
        env.filters["hcl"] = to_hcl
        files = {name: env.get_template(name + ".j2").render(**context) for name in FILES}
        return files, notes

    def format(self, directory: Path) -> None:
        """Canonical formatting, so generated files pass `terraform fmt -check` in CI."""
        _terraform(["fmt", "-list=false", "-no-color"], directory)

    def validate(self, directory: Path) -> tuple[list[str], dict[str, str]]:
        problems, extra = [], {}
        result = _terraform(["fmt", "-check", "-list=true", "-no-color"], directory, check=False)
        if result.returncode != 0:
            problems.append(f"terraform fmt: not formatted: {result.stdout.strip()}")
        # Validate a copy, so .terraform/ never lands in the output. Only the lock file comes back.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "tf"
            shutil.copytree(directory, work)
            init = _terraform(["init", "-backend=false", "-input=false", "-no-color"], work, check=False)
            if init.returncode != 0:
                return problems + [f"terraform init failed: {_last_lines(init.stderr or init.stdout)}"], extra
            val = _terraform(["validate", "-no-color"], work, check=False)
            if val.returncode != 0:
                problems.append(f"terraform validate: {_last_lines(val.stderr or val.stdout, 15)}")
            lock = work / ".terraform.lock.hcl"
            if lock.exists():
                # Commit the lock so CI installs exactly the provider that was validated.
                extra[".terraform.lock.hcl"] = lock.read_text()
        return problems, extra


def _terraform(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    exe = shutil.which("terraform")
    if not exe:
        raise AdapterError("terraform is not installed or not on PATH; generated Terraform can't be validated.")
    cache = WORKSPACE / ".terraform-plugins"
    cache.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TF_PLUGIN_CACHE_DIR": str(cache), "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    result = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if check and result.returncode != 0:
        raise AdapterError(f"terraform {args[0]} failed: {_last_lines(result.stderr or result.stdout)}")
    return result


def _last_lines(text: str, n: int = 6) -> str:
    return " | ".join(line for line in text.strip().splitlines()[-n:] if line.strip())
