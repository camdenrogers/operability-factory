"""End-to-end: run the whole pipeline on both sample services, and on repos it must refuse cleanly."""
import json
import pathlib
import shutil

import pytest
import yaml

from opfactory import ROOT
from opfactory.pipeline import run_pipeline

from .conftest import needs_terraform


def container_env(manifest_text: str) -> dict:
    deployment = next(d for d in yaml.safe_load_all(manifest_text) if d and d["kind"] == "Deployment")
    return {e["name"]: e for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}


def statuses(ctx):
    return {r.key: r.status for r in ctx.results}


def files(out_dir):
    root = out_dir / "changes"
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


# --- both sample services, full run ------------------------------------------------------------

@needs_terraform
def test_flask_sample_end_to_end(profile, bookshelf_intake, tmp_path):
    ctx = run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "out")
    assert all(s == "done" for s in statuses(ctx).values()), [r.error for r in ctx.results if r.error]
    out = files(tmp_path / "out")
    assert {"Dockerfile", "requirements.txt", "k8s/deployment.yaml", "operability/service.yaml",
            "operability/alerts.yaml", "operability/terraform/locals.tf",
            "operability/terraform/.terraform.lock.hcl", "operability/runbooks/not-reporting.md"} <= set(out)
    assert len([f for f in out if f.startswith("operability/openslo/")]) == 3
    assert len([f for f in out if f.startswith("operability/runbooks/")]) == 7  # 3 SLOs x 2 burn rates + heartbeat
    run = json.loads((tmp_path / "out" / "run.json").read_text())
    assert run["ok"]
    names = container_env(out["k8s/deployment.yaml"])
    # Central collector on Cloud Run: the service sends to it with the platform ingest key, not a backend credential.
    assert names["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"] == "https://otel-gateway-123456789.us-central1.run.app"
    assert names["OTEL_EXPORTER_OTLP_HEADERS"]["valueFrom"]["secretKeyRef"]["optional"] is True
    assert run["manual_steps"] and "platform ingest key" in run["manual_steps"][0]


@needs_terraform
def test_in_cluster_collector_needs_no_service_secret(k8s_profile, bookshelf_intake, tmp_path):
    ctx = run_pipeline(k8s_profile, bookshelf_intake, out_dir=tmp_path / "out")
    names = container_env(ctx.changes["k8s/deployment.yaml"].after)
    assert names["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"] == "http://otel-gateway.observability.svc.cluster.local:4318"
    assert "OTEL_EXPORTER_OTLP_HEADERS" not in names and ctx.manual_steps == []


@needs_terraform
def test_direct_export_mode_gives_each_service_a_credential(direct_profile, bookshelf_intake, tmp_path):
    ctx = run_pipeline(direct_profile, bookshelf_intake, out_dir=tmp_path / "out")
    names = container_env(ctx.changes["k8s/deployment.yaml"].after)
    assert names["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"].startswith("https://otlp-gateway-prod-example")
    assert names["OTEL_EXPORTER_OTLP_HEADERS"]["valueFrom"]["secretKeyRef"]["optional"] is True
    assert any("OTEL_EXPORTER_OTLP_HEADERS" in s for s in ctx.manual_steps)


@pytest.mark.network
@needs_terraform
def test_first_service_end_to_end_matches_reference(profile, first_service_intake, tmp_path):
    ctx = run_pipeline(profile, first_service_intake, out_dir=tmp_path / "out")
    assert all(s == "done" for s in statuses(ctx).values()), [r.error for r in ctx.results if r.error]
    out = files(tmp_path / "out")
    manifest = yaml.safe_load(out["operability/service.yaml"])
    assert manifest["runtime"]["framework"] == "fastapi" and manifest["deploy"]["target"] == "helm"
    assert {d["name"] for d in manifest["dependencies"]} == {"postgres", "api.collegefootballdata.com"}
    locals_tf = out["operability/terraform/locals.tf"]
    # Same SLIs and thresholds as the hand-written reference (reference/pcfb/terraform).
    assert 'http_route=\\"/api/predict\\",le=\\"0.5\\"' in locals_tf
    assert 'threshold        = "0.0720"' in locals_tf and 'threshold        = "0.0300"' in locals_tf
    versions = out["operability/terraform/versions.tf"]
    assert 'bucket = "operability-factory-tfstate"' in versions  # the platform's bucket, not the service's
    assert 'prefix = "operability/pcfb-backend/test"' in versions
    # Helm templates aren't edited yet (milestone 3); the env block is a manual step instead.
    assert "backend/Dockerfile" in out and not any(f.startswith("deploy/") for f in out)
    assert any("deploy/charts/pcfb/templates" in s for s in ctx.manual_steps)


# --- idempotency -------------------------------------------------------------------------------

@needs_terraform
def test_rerun_produces_identical_output(profile, bookshelf_intake, tmp_path):
    run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "a")
    run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "b")
    assert files(tmp_path / "a") == files(tmp_path / "b")
    assert (tmp_path / "a" / "changes.diff").read_text() == (tmp_path / "b" / "changes.diff").read_text()


def merge(ctx, intake):
    """Simulate merging the factory's PR: the source repo becomes the onboarded working copy."""
    src = intake.repo.path
    shutil.rmtree(src)
    shutil.copytree(ctx.repo_dir, src)


@needs_terraform
def test_running_on_already_onboarded_repo_changes_nothing(profile, local_intake, tmp_path):
    intake = local_intake(ROOT / "examples" / "bookshelf", name="bookshelf")
    merge(run_pipeline(profile, intake, out_dir=tmp_path / "first"), intake)
    second = run_pipeline(profile, intake, out_dir=tmp_path / "second")
    assert all(s == "done" for s in statuses(second).values())
    assert second.changes == {}, sorted(second.changes)


@needs_terraform
def test_pr_description_renders_for_an_update_run(profile, local_intake, tmp_path):
    from opfactory.pr import _load_run, render_description
    intake = local_intake(ROOT / "examples" / "bookshelf", name="bookshelf")
    merge(run_pipeline(profile, intake, out_dir=tmp_path / "first"), intake)
    # Drift: someone removes the OpenTelemetry packages (the app's own dependencies stay).
    original = (ROOT / "examples" / "bookshelf" / "requirements.txt").read_text()
    (pathlib.Path(intake.repo.path) / "requirements.txt").write_text(original)
    second = run_pipeline(profile, intake, out_dir=tmp_path / "second")
    assert set(second.changes) == {"requirements.txt"}  # only the drift is repaired
    body = render_description(profile, intake, tmp_path / "second", _load_run(tmp_path / "second"))
    assert "multi-window burn-rate alerts" in body


@needs_terraform
def test_human_runbook_notes_survive_a_rerun(profile, local_intake, tmp_path):
    intake = local_intake(ROOT / "examples" / "bookshelf", name="bookshelf")
    merge(run_pipeline(profile, intake, out_dir=tmp_path / "first"), intake)
    runbook = f"{intake.repo.path}/operability/runbooks/not-reporting.md"
    with open(runbook, "a") as f:
        f.write("\nCall the pricing team if their API is down.\n")
    second = run_pipeline(profile, intake, out_dir=tmp_path / "second")
    assert "Call the pricing team" in (second.repo_dir / "operability/runbooks/not-reporting.md").read_text()
    assert second.changes == {}


# --- clean failures ----------------------------------------------------------------------------

def test_unsupported_language_fails_at_instrument_with_a_clear_message(profile, local_intake, tmp_path):
    intake = local_intake(ROOT / "tests" / "fixtures" / "node-express", journeys=[])
    ctx = run_pipeline(profile, intake, out_dir=tmp_path / "out")
    s = statuses(ctx)
    assert s["intake"] == s["manifest"] == "done"
    assert s["instrument"] == "failed" and s["validate"] == "skipped"
    error = next(r.error for r in ctx.results if r.key == "instrument")
    assert "No language pack for 'javascript'" in error and "python" in error
    assert "Internal error" not in error


def test_repo_without_deploy_config_fails_cleanly(profile, local_intake, tmp_path):
    src = tmp_path / "nodeploy"
    shutil.copytree(ROOT / "examples" / "bookshelf", src, ignore=shutil.ignore_patterns("k8s"))
    ctx = run_pipeline(profile, local_intake(src), out_dir=tmp_path / "out")
    error = next(r.error for r in ctx.results if r.key == "instrument")
    assert error.startswith("No deploy config found")


def test_unimplemented_backend_fails_cleanly(profile, bookshelf_intake, tmp_path):
    other = profile.model_copy(update={"backend": profile.backend.model_copy(update={"type": "dynatrace"})})
    ctx = run_pipeline(other, bookshelf_intake, out_dir=tmp_path / "out")
    error = next(r.error for r in ctx.results if r.key == "instrument")
    assert "'dynatrace' backend adapter is not implemented yet" in error


def test_missing_journeys_fail_at_slos(profile, local_intake, tmp_path):
    ctx = run_pipeline(profile, local_intake(ROOT / "examples" / "bookshelf", journeys=[]), out_dir=tmp_path / "out")
    assert statuses(ctx)["slos"] == "failed"
    assert "No critical user journeys" in next(r.error for r in ctx.results if r.key == "slos")


def test_unmeasurable_latency_threshold_is_rejected(profile, local_intake, tmp_path):
    journeys = [{"name": "Read", "routes": ["GET /books"], "latency_threshold_seconds": 0.3}]
    ctx = run_pipeline(profile, local_intake(ROOT / "examples" / "bookshelf", journeys=journeys), out_dir=tmp_path / "o")
    assert "isn't a histogram bucket boundary" in next(r.error for r in ctx.results if r.key == "slos")


def test_ambiguous_component_asks_for_a_choice(profile, local_intake, tmp_path):
    src = tmp_path / "mono"
    shutil.copytree(ROOT / "examples" / "bookshelf", src / "api")
    shutil.copytree(ROOT / "tests" / "fixtures" / "node-express", src / "web")
    ctx = run_pipeline(profile, local_intake(src), out_dir=tmp_path / "out")
    assert "Set repo.component" in next(r.error for r in ctx.results if r.key == "intake")
