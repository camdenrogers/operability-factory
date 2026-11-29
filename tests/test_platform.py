"""Central collector: platform settings, bundle generation and validation, linking an existing collector."""
import shutil

import pytest
import yaml
from pydantic import ValidationError

from opfactory import ROOT
from opfactory.models import FactoryProfile
from opfactory.models.profile import CollectorSettings
from opfactory.platform import build_bundle, collector_config, link_collector, validate_bundle

needs_otelcol = pytest.mark.skipif(shutil.which("otelcol-contrib") is None, reason="otelcol-contrib not installed")


def test_mode_settings_must_be_complete():
    with pytest.raises(ValidationError, match="no endpoint"):
        CollectorSettings(mode="existing")
    with pytest.raises(ValidationError, match="deploy is missing"):
        CollectorSettings(mode="deploy")


def test_deploy_mode_derives_the_in_cluster_endpoint(k8s_profile):
    assert k8s_profile.platform.collector.endpoint == "http://otel-gateway.observability.svc.cluster.local:4318"


def test_bundle_holds_the_only_credential_by_reference(k8s_profile):
    bundle = build_bundle(k8s_profile)
    assert sorted(f.rsplit("/", 1)[-1] for f in bundle.files) == [
        "otel-gateway-networkpolicy.yaml", "otel-gateway-secret.yaml", "otel-gateway.yaml"]
    docs = [d for text in bundle.files.values() for d in yaml.safe_load_all(text) if d]
    kinds = sorted(d["kind"] for d in docs)
    assert kinds == ["ConfigMap", "Deployment", "ExternalSecret", "NetworkPolicy", "NetworkPolicy", "Service"]
    deployment = next(d for d in docs if d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    token = next(e for e in container["env"] if e["name"] == "BACKEND_TOKEN")
    assert token["valueFrom"]["secretKeyRef"] == {"name": "otel-gateway-backend", "key": "token"}
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert "*id" not in bundle.files["deploy/observability/otel-gateway.yaml"]  # no YAML aliases
    assert any("grafana-otlp-token" in s for s in bundle.admin_steps)


def test_backend_exporter_comes_from_the_backend_adapter(k8s_profile):
    config = collector_config(k8s_profile, k8s_profile.platform.collector.deploy)
    assert config["exporters"]["otlphttp/backend"]["endpoint"] == "https://otlp-gateway-prod-example.grafana.net/otlp"
    assert set(config["service"]["pipelines"]) == {"traces", "metrics", "logs"}


@needs_otelcol
def test_bundle_config_is_valid_for_the_real_collector(k8s_profile):
    assert validate_bundle(k8s_profile, build_bundle(k8s_profile)) == []


def test_link_existing_collector_keeps_profile_comments(profile, tmp_path):
    path = tmp_path / "profile.yaml"
    shutil.copy(ROOT / "profiles" / "default.yaml", path)
    link_collector(path, "http://collector.platform.svc:4318")
    text = path.read_text()
    assert "# Factory profile" in text and "mode: existing" in text
    linked = FactoryProfile.load(path)
    assert linked.platform.collector.endpoint == "http://collector.platform.svc:4318"
    with pytest.raises(ValueError, match="OTLP/HTTP URL"):
        link_collector(path, "collector:4318")


STORE = """# shared store
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: gcp-secret-manager
spec:
  conditions:
    - namespaces: [app-a, app-b]
  provider: {gcpsm: {projectID: p}}
"""


def test_restricted_secret_store_gets_the_collector_namespace(k8s_profile, tmp_path):
    from opfactory.platform import allow_namespace_in_secret_store
    (tmp_path / "store.yaml").write_text(STORE)
    (tmp_path / "chart.yaml").write_text("labels: {{- include \"x\" . }}\nstore: gcp-secret-manager ClusterSecretStore\n")
    d = k8s_profile.platform.collector.deploy
    files, notes = allow_namespace_in_secret_store(tmp_path, d)
    assert "- namespaces: [app-a, app-b, observability]" in files["store.yaml"]
    assert files["store.yaml"].startswith("# shared store")  # comments kept
    (tmp_path / "store.yaml").write_text(files["store.yaml"])
    assert allow_namespace_in_secret_store(tmp_path, d)[0] == {}  # idempotent


def test_unrestricted_secret_store_needs_no_edit(k8s_profile, tmp_path):
    from opfactory.platform import allow_namespace_in_secret_store
    (tmp_path / "store.yaml").write_text(STORE.replace("  conditions:\n    - namespaces: [app-a, app-b]\n", ""))
    files, notes = allow_namespace_in_secret_store(tmp_path, k8s_profile.platform.collector.deploy)
    assert files == {} and "already serves" in notes[0]


# --- Cloud Run collector in the factory's own project -------------------------------------------

def test_cloud_run_endpoint_is_derived_after_bootstrap(profile):
    assert profile.platform.collector.endpoint == "https://otel-gateway-123456789.us-central1.run.app"
    assert profile.platform.collector.ingest_key_required


def test_cloud_run_deploy_refuses_before_bootstrap(profile):
    data = profile.model_dump()
    data["platform"]["gcp"]["project_number"] = None
    data["platform"]["collector"]["endpoint"] = None
    with pytest.raises(ValueError, match="bootstrap-gcp"):
        build_bundle(FactoryProfile.model_validate(data))


def test_cloud_run_collector_rejects_anonymous_requests(profile):
    config = collector_config(profile, profile.platform.collector.deploy)
    http = config["receivers"]["otlp"]["protocols"]["http"]
    assert http["auth"] == {"authenticator": "bearertokenauth/ingest"}
    assert "grpc" not in config["receivers"]["otlp"]["protocols"]  # Cloud Run exposes one HTTP port
    assert config["exporters"]["otlphttp/backend"]["sending_queue"] == {"enabled": False}  # no work after replying
    assert "batch" not in config["processors"]


def test_cloud_run_bundle(profile):
    bundle = build_bundle(profile)
    assert set(bundle.files) == {"platform/gcp/main.tf", ".github/workflows/platform.yml",
                                 ".github/workflows/operability-apply.yml"}
    tf = bundle.files["platform/gcp/main.tf"]
    assert 'bucket = "operability-factory-mvp-tfstate"' in tf and "min_instance_count = 0" in tf
    assert "$${env:INGEST_KEY}" in tf  # collector placeholders escaped from Terraform interpolation
    apply = yaml.safe_load(bundle.files[".github/workflows/operability-apply.yml"])
    assert "workflow_call" in apply[True]  # YAML 1.1 reads the `on:` key as True
    assert "operability-apply@p.iam.gserviceaccount.com" in bundle.files[".github/workflows/operability-apply.yml"]


@needs_otelcol
def test_cloud_run_bundle_validates(profile):
    if shutil.which("terraform") is None:
        pytest.skip("terraform not installed")
    assert validate_bundle(profile, build_bundle(profile)) == []
