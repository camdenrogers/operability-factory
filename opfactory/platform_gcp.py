"""One-time bootstrap of the factory's own GCP project (platform admin action).

Creates what the platform Terraform and CI can't create for themselves:
  project + billing link, APIs, Terraform state bucket,
  GitHub OIDC (workload identity) with two identities:
    platform-deployer   the platform repo's CI: applies the collector Terraform
    operability-apply   the central apply workflow that service repos call (only that workflow file may use it)
  secrets: backend ingest token, platform ingest key (generated), backend API token, alert address.
Then records the project number and identities in the profile.

Idempotent: every step checks before it creates. Secret values go to gcloud on stdin only, are never
printed, and come from the environment or .env (or are generated, for the ingest key).
"""
from __future__ import annotations

import secrets as pysecrets
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path


from .deploy.base import round_trip_yaml
from .models.profile import FactoryProfile
from .pr import github_slug
from .secrets import get_setting, redact

APIS = ["run.googleapis.com", "secretmanager.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com",
        "sts.googleapis.com", "storage.googleapis.com", "cloudresourcemanager.googleapis.com"]
DEPLOYER_ROLES = ["roles/run.admin", "roles/iam.serviceAccountAdmin", "roles/iam.serviceAccountUser",
                  "roles/secretmanager.admin"]
POOL = "github"
APPLY_WORKFLOW = ".github/workflows/operability-apply.yml"


class BootstrapError(Exception):
    pass


def gcloud_path() -> str:
    found = shutil.which("gcloud") or str(Path.home() / "google-cloud-sdk" / "bin" / "gcloud")
    if not Path(found).exists():
        raise BootstrapError("gcloud is not installed (or not on PATH).")
    return found


def bootstrap_gcp(profile_path: Path, log: Callable[[str], None] = print) -> list[str]:
    """Returns the follow-up items a human still has to do (missing secret values)."""
    profile = FactoryProfile.load(profile_path)
    gcp, collector = profile.platform.gcp, profile.platform.collector
    if gcp is None:
        raise BootstrapError("The profile has no platform.gcp section.")
    exe = gcloud_path()
    project, owner_repo = gcp.project, github_slug(gcp.repo)
    owner = owner_repo.split("/")[0]

    def g(*args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run([exe, *args, "--quiet"], input=stdin, capture_output=True, text=True, timeout=300)
        if check and result.returncode != 0:
            raise BootstrapError(redact(f"gcloud {' '.join(args[:3])} failed: {result.stderr.strip()[-500:]}"))
        return result

    def exists(*args: str) -> bool:
        return g(*args, check=False).returncode == 0

    # 1. Project and billing
    if exists("projects", "describe", project):
        log(f"✓ project {project} exists")
    else:
        created = g("projects", "create", project, "--name", "Operability Factory", check=False)
        if created.returncode != 0:
            raise BootstrapError(f"Couldn't create project {project!r} (the ID may be taken; IDs are global). "
                                 "Choose another platform.gcp.project in the profile.")
        log(f"+ created project {project}")
    number = g("projects", "describe", project, "--format=value(projectNumber)").stdout.strip()
    if g("billing", "projects", "describe", project, "--format=value(billingEnabled)").stdout.strip() != "True":
        accounts = g("billing", "accounts", "list", "--filter=open=true", "--format=value(name)").stdout.split()
        if not accounts:
            raise BootstrapError("No open billing account to link. Cloud Run's free tier still needs one.")
        # A brand-new project can take a few minutes before billing can see it; the API reports that as
        # "no permission (or it may not exist)". Wait and retry before giving up.
        for attempt in range(1, 7):
            linked = g("billing", "projects", "link", project, "--billing-account", accounts[0], check=False)
            if linked.returncode == 0:
                break
            if attempt == 6:
                raise BootstrapError(
                    f"Couldn't link billing to {project} after several tries. If the project is only minutes old, "
                    "wait a few minutes and re-run; otherwise link it in the Cloud Console (Billing → Account "
                    "management → Link a project) and re-run.")
            log(f"… billing can't see the new project yet; retrying in 30s ({attempt}/5)")
            time.sleep(30)
        log("+ linked billing")
    else:
        log("✓ billing linked")

    # 2. APIs and state bucket
    g("services", "enable", *APIS, "--project", project)
    log(f"✓ APIs enabled ({len(APIS)})")
    bucket = f"gs://{gcp.state_bucket}"
    if not exists("storage", "buckets", "describe", bucket, "--project", project):
        g("storage", "buckets", "create", bucket, "--project", project, "--location", gcp.region,
          "--uniform-bucket-level-access", "--public-access-prevention")
        g("storage", "buckets", "update", bucket, "--versioning")
        log(f"+ created state bucket {bucket} (versioned)")
    else:
        log(f"✓ state bucket {bucket}")

    # 3. GitHub OIDC: only workflows from this GitHub owner can even attempt to sign in
    if not exists("iam", "workload-identity-pools", "describe", POOL, "--location", "global", "--project", project):
        g("iam", "workload-identity-pools", "create", POOL, "--location", "global", "--project", project,
          "--display-name", "GitHub Actions")
        log("+ created workload identity pool")
    if not exists("iam", "workload-identity-pools", "providers", "describe", POOL, "--workload-identity-pool", POOL,
                  "--location", "global", "--project", project):
        g("iam", "workload-identity-pools", "providers", "create-oidc", POOL, "--workload-identity-pool", POOL,
          "--location", "global", "--project", project, "--issuer-uri", "https://token.actions.githubusercontent.com",
          "--attribute-mapping", "google.subject=assertion.sub,attribute.repository=assertion.repository,"
          "attribute.repository_owner=assertion.repository_owner,attribute.job_workflow_ref=assertion.job_workflow_ref",
          "--attribute-condition", f"assertion.repository_owner == '{owner}'")
        log(f"+ created GitHub OIDC provider (owner {owner} only)")
    else:
        log("✓ GitHub OIDC provider")
    principal = f"principalSet://iam.googleapis.com/projects/{number}/locations/global/workloadIdentityPools/{POOL}"

    # 4. Identities
    deployer = f"platform-deployer@{project}.iam.gserviceaccount.com"
    applier = f"operability-apply@{project}.iam.gserviceaccount.com"
    for sa, title in [(deployer, "Platform repo CI (collector Terraform)"),
                      (applier, "Central apply workflow (service Grafana config)")]:
        if not exists("iam", "service-accounts", "describe", sa, "--project", project):
            g("iam", "service-accounts", "create", sa.split("@")[0], "--project", project, "--display-name", title)
            log(f"+ created {sa.split('@')[0]}")
    for role in DEPLOYER_ROLES:
        g("projects", "add-iam-policy-binding", project, "--member", f"serviceAccount:{deployer}", "--role", role,
          "--condition=None", "--format=none")
    for sa in (deployer, applier):
        g("storage", "buckets", "add-iam-policy-binding", bucket, "--member", f"serviceAccount:{sa}",
          "--role", "roles/storage.objectAdmin", "--format=none")
    g("iam", "service-accounts", "add-iam-policy-binding", deployer, "--project", project,
      "--role", "roles/iam.workloadIdentityUser", "--member", f"{principal}/attribute.repository/{owner_repo}",
      "--format=none")
    workflow_ref = f"{owner_repo}/{APPLY_WORKFLOW}@refs/heads/main"
    g("iam", "service-accounts", "add-iam-policy-binding", applier, "--project", project,
      "--role", "roles/iam.workloadIdentityUser", "--member", f"{principal}/attribute.job_workflow_ref/{workflow_ref}",
      "--format=none")
    log(f"✓ identities: platform-deployer (this repo's CI), operability-apply (only {APPLY_WORKFLOW} on main)")

    # 5. Secrets: containers always; values from the environment/.env, or generated (ingest key)
    d = collector.deploy
    wanted = {
        d.backend_token_secret: ("GRAFANA_OTLP_TOKEN", None),
        d.ingest_key_secret: (None, lambda: pysecrets.token_urlsafe(32)),
        gcp.grafana_token_secret: ("GRAFANA_EDITOR_TOKEN", None),
        gcp.contact_point_secret: ("ALERT_EMAIL", None),
    }
    pending = []
    for name, (env_key, generate) in wanted.items():
        if not exists("secrets", "describe", name, "--project", project):
            g("secrets", "create", name, "--project", project, "--replication-policy", "automatic")
        has_value = bool(g("secrets", "versions", "list", name, "--project", project, "--limit", "1",
                           "--filter", "state=enabled", "--format=value(name)").stdout.strip())
        if has_value:
            log(f"✓ secret {name} has a value")
            continue
        value = generate() if generate else (get_setting(env_key) if env_key else None)
        if value:
            g("secrets", "versions", "add", name, "--project", project, "--data-file=-", stdin=value)
            log(f"+ stored {name}" + (" (generated)" if generate else f" (from {env_key})"))
        else:
            pending.append(f"Set {env_key} in .env (or the environment) and re-run, to store secret `{name}`.")
            log(f"! secret {name} has no value yet")
    for name in (gcp.grafana_token_secret, gcp.contact_point_secret):
        g("secrets", "add-iam-policy-binding", name, "--project", project, "--member", f"serviceAccount:{applier}",
          "--role", "roles/secretmanager.secretAccessor", "--format=none")

    # 6. Record what CI needs in the profile (keeps comments)
    provider = f"projects/{number}/locations/global/workloadIdentityPools/{POOL}/providers/{POOL}"
    y = round_trip_yaml()  # keeps comments, indentation and line length
    data = y.load(profile_path.read_text())
    node = data["platform"]["gcp"]
    node["project_number"] = number
    node["workload_identity_provider"] = provider
    node["deployer_service_account"] = deployer
    node["apply_service_account"] = applier
    with profile_path.open("w") as f:
        y.dump(data, f)
    log(f"✓ profile updated; collector endpoint will be {FactoryProfile.load(profile_path).platform.collector.endpoint}")
    return pending
