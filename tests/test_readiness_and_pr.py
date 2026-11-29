"""Milestone 4: readiness score, CODEOWNERS, generated CI workflow, PR description and PR guards."""
import json
import re

import pytest
import yaml

from opfactory import ROOT
from opfactory.pipeline import run_pipeline
from opfactory.pr import PRError, _load_run, open_pr, render_description
from opfactory.readiness import RepoView

from .conftest import needs_terraform


def test_repo_view_reads_files_as_they_were(tmp_path):
    (tmp_path / "a.txt").write_text("new")
    (tmp_path / "b.txt").write_text("added")
    view = RepoView(tmp_path, {"a.txt": "old", "b.txt": None})
    assert view.read("a.txt") == "old" and not view.exists("b.txt") and view.files() == ["a.txt"]


@needs_terraform
def test_flask_sample_readiness(profile, bookshelf_intake, tmp_path):
    ctx = run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "out")
    r = json.loads((tmp_path / "out" / "run.json").read_text())["readiness"]
    states = {c["name"]: c["state"] for c in r["after"]["checks"]}
    assert r["before"]["score"] == 5  # health endpoint with a readiness probe; nothing else
    assert r["after"]["score"] == 85  # no CODEOWNERS handles, no CI, alerting not yet proven
    assert states["traces_exported"] == "projected" and states["owner_recorded"] == "fail"
    assert r["after"]["verified_score"] == 60
    assert ".github/workflows/operability.yml" not in ctx.changes  # repo has no GitHub Actions


@pytest.mark.network
@needs_terraform
def test_first_service_codeowners_ci_and_readiness(profile, first_service_intake, tmp_path):
    ctx = run_pipeline(profile, first_service_intake, out_dir=tmp_path / "out")
    assert all(s.status == "done" for s in ctx.results), [s.error for s in ctx.results if s.error]
    assert ctx.changes[".github/CODEOWNERS"].after.endswith("/operability/ @camdenrogers\n")
    workflow = ctx.changes[".github/workflows/operability.yml"].after
    jobs = yaml.safe_load(workflow)["jobs"]
    assert set(jobs) == {"validate", "plan", "apply"}
    # Plan and apply call the platform's central workflow; no credential steps in the service repo.
    central = "camdenrogers/operability-factory/.github/workflows/operability-apply.yml@main"
    assert jobs["plan"]["uses"] == central and jobs["apply"]["uses"] == central
    step_uses = [s["uses"] for s in jobs["validate"]["steps"] if "uses" in s]
    assert step_uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in step_uses), "actions must be pinned to SHAs"
    assert "secrets" not in workflow and "gcloud" not in workflow
    assert "workflow_dispatch" in workflow and "workflow_dispatch" in jobs["apply"]["if"]  # manual re-apply
    versions = ctx.changes["operability/terraform/versions.tf"].after
    assert 'retry_status_codes = ["429", "5xx", "403"]' in versions  # Grafana read-after-create lag
    readiness = ctx.state["readiness"]
    assert (readiness["before"]["score"], readiness["after"]["score"]) == (10, 95)  # as the reference predicted


@needs_terraform
def test_pr_description_summarises_and_mentions_nobody(profile, bookshelf_intake, tmp_path):
    run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "out")
    body = render_description(profile, bookshelf_intake, tmp_path / "out", _load_run(tmp_path / "out"))
    assert "| Score | **5** | **85** | 60 |" in body
    assert "platform ingest key" in body  # the one thing the service team stores
    assert not re.search(r"(?<![\w.`])@[A-Za-z0-9-]", body), "a bare @handle would notify someone"


@needs_terraform
def test_pr_refuses_a_local_repo(profile, bookshelf_intake, tmp_path):
    run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "out")
    with pytest.raises(PRError, match="only be opened for GitHub repos"):
        open_pr(profile, bookshelf_intake, tmp_path / "out")


def test_pr_refuses_a_failed_run(profile, local_intake, tmp_path):
    intake = local_intake(ROOT / "tests" / "fixtures" / "node-express", journeys=[])
    run_pipeline(profile, intake, out_dir=tmp_path / "out")
    with pytest.raises(PRError, match="last run failed at Instrument"):
        open_pr(profile, intake, tmp_path / "out")


@needs_terraform
def test_pr_pushes_only_the_files_the_run_recorded(profile, bookshelf_intake, tmp_path):
    from opfactory.pr import _changed_files
    run_pipeline(profile, bookshelf_intake, out_dir=tmp_path / "out")
    # e.g. a conflicted copy created by a synced folder (iCloud names them "file 2.ext")
    (tmp_path / "out" / "changes" / "operability" / "terraform" / "versions 2.tf").write_text("terraform {}")
    files = _changed_files(tmp_path / "out", _load_run(tmp_path / "out"))
    assert "operability/terraform/versions 2.tf" not in files
    assert "operability/terraform/versions.tf" in files
