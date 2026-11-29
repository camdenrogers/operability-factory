import shutil
from pathlib import Path

import pytest

from opfactory import ROOT
from opfactory.models import FactoryProfile, ServiceIntake

# The first test service, pinned so its tests are reproducible. Bump deliberately.
FIRST_SERVICE_REF = "064f3e8b10c2"

FAKE_STACK = {
    "GRAFANA_URL": "https://example-stack.grafana.net/",
    "GRAFANA_OTLP_ENDPOINT": "https://otlp-gateway-prod-example.grafana.net/otlp",
    "GRAFANA_OTLP_INSTANCE_ID": "123456",
}


@pytest.fixture
def profile(monkeypatch) -> FactoryProfile:
    """The real default profile, with fake (non-secret) stack settings so tests never need .env."""
    for k, v in FAKE_STACK.items():
        monkeypatch.setenv(k, v)
    loaded = FactoryProfile.load(ROOT / "profiles" / "default.yaml")
    # As if `opfactory platform bootstrap-gcp` had run (fake identifiers; nothing real).
    data = loaded.model_dump()
    data["platform"]["gcp"].update(
        project_number="123456789", deployer_service_account="platform-deployer@p.iam.gserviceaccount.com",
        apply_service_account="operability-apply@p.iam.gserviceaccount.com",
        workload_identity_provider="projects/123456789/locations/global/workloadIdentityPools/github/providers/github")
    data["platform"]["collector"]["endpoint"] = None
    return FactoryProfile.model_validate(data)


@pytest.fixture
def direct_profile(profile) -> FactoryProfile:
    """The default profile with no central collector: services export straight to the backend."""
    from opfactory.models.profile import PlatformSettings
    return profile.model_copy(update={"platform": PlatformSettings()})


@pytest.fixture
def k8s_profile(profile) -> FactoryProfile:
    """The default profile with an in-cluster collector (GitOps deploy) instead of Cloud Run."""
    data = profile.model_dump()
    data["platform"]["collector"] = {"mode": "deploy", "deploy": {
        "target": "kubernetes", "repo": "https://github.com/example/platform", "path": "deploy/observability",
        "secret_store": "gcp-secret-manager", "token_secret": "grafana-otlp-token"}}
    return FactoryProfile.model_validate(data)


@pytest.fixture
def bookshelf_intake() -> ServiceIntake:
    return ServiceIntake.load(ROOT / "services" / "bookshelf" / "intake.yaml")


@pytest.fixture
def first_service_intake() -> ServiceIntake:
    intake = ServiceIntake.load(ROOT / "services" / "pcfb" / "intake.yaml")
    return intake.model_copy(update={"repo": intake.repo.model_copy(update={"ref": FIRST_SERVICE_REF})})


@pytest.fixture
def local_intake(tmp_path):
    """Build an intake for a copy of some directory, so tests can modify the repo freely."""
    def make(src: Path, **overrides) -> ServiceIntake:
        repo = tmp_path / "src"
        shutil.copytree(src, repo)
        data = {"name": "svc", "repo": {"path": str(repo)}, "owner": "team-a", "criticality": "tier-2",
                "journeys": [{"name": "Read", "routes": ["GET /books"]}]}
        data.update(overrides)
        return ServiceIntake.model_validate(data)
    return make


needs_terraform = pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform not installed")
