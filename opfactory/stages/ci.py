"""CI: a workflow in the target repo that validates operability/ on every PR and, when credentials are
configured in the intake, plans on PRs and applies after merge. The factory itself never applies."""
from __future__ import annotations

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .. import TEMPLATES
from ..pipeline import RunContext, StageFailed

WORKFLOW = ".github/workflows/operability.yml"
TERRAFORM_VERSION = "1.17.2"
# Pinned to commit SHAs (supply-chain safety); the comment is the tag the SHA was taken from.
ACTIONS = {
    "checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1",
    "setup_terraform": "dfe3c3f87815947d99a8997f908cb6525fc44e9e  # v4.0.1",
    "gcp_auth": "7c6bc770dae815cd3e89ee6cdf493a5fab2cc093  # v3",
    "setup_gcloud": "aa5489c8933f4cc7a4f7d45035b3b1440c9c10db  # v3.0.1",
}


def run(ctx: RunContext) -> None:
    facts = ctx.state["facts"]
    if facts.ci != "github-actions":
        ctx.warn(f"No workflow generated: the repo's CI is {facts.ci or 'not detected'}; only GitHub Actions "
                 "is supported. Validate operability/terraform in your pipeline with terraform validate.")
        return
    if ctx.profile.backend.type != "grafana":
        ctx.warn("CI workflow is only generated for the grafana backend.")
        return
    env = Environment(loader=FileSystemLoader(TEMPLATES / "ci" / "github-actions"), undefined=StrictUndefined,
                      variable_start_string="[[", variable_end_string="]]",
                      block_start_string="[%", block_end_string="%]",
                      trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    ci = ctx.intake.ci
    gcp = ctx.profile.platform.gcp
    central_workflow = None
    if ci and ci.auth == "central":
        if gcp is None:
            raise StageFailed("ci.auth is central, but the profile has no platform.gcp (the factory's project).")
        from ..platform_gcp import APPLY_WORKFLOW
        from ..pr import github_slug
        central_workflow = f"{github_slug(gcp.repo)}/{APPLY_WORKFLOW}@main"
    text = env.get_template("operability.yml.j2").render(
        ci=ci, actions=ACTIONS, terraform_version=TERRAFORM_VERSION, central_workflow=central_workflow,
        default_branch=ctx.state.get("default_branch", "main"),
        grafana_url=ctx.profile.backend.grafana.url.rstrip("/"),
    )
    ctx.write(WORKFLOW, text, "validates operability/ on PRs" + ("; plans on PRs and applies after merge" if ci else ""))
    if ci and ci.auth == "central":
        ctx.log(f"{WORKFLOW}: validate here; plan and apply in the platform's central workflow",
                f"Calls {central_workflow}: the service repo holds no backend credentials")
    elif ci:
        ctx.log(f"{WORKFLOW}: validate + plan on PRs ({ci.auth}), apply after merge",
                "The factory never applies; CI does, after a human approves and merges")
        how = (f"Secret Manager in project {ci.gcp.secret_project}" if ci.gcp else "GitHub Actions secrets")
        ctx.manual_steps.append(
            f"Before CI can plan or apply: store the backend API token as `{ci.grafana_token_secret}` and the alert "
            f"address as `{ci.contact_point_secret}` in {how}"
            + (f", and allow {ci.gcp.planner_service_account} and {ci.gcp.deployer_service_account} to read them "
               "and the Terraform state bucket" if ci.gcp else "") + ".")
    else:
        ctx.log(f"{WORKFLOW}: validate only", "No ci settings in the intake, so CI has no credentials to plan or apply")
