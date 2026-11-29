import pytest
import yaml

from opfactory.deploy import ADAPTERS, EnvSetting
from opfactory.deploy.base import DeployError
from opfactory.discovery import DeployTarget, Repo

ENV = [EnvSetting("OTEL_SERVICE_NAME", "svc"), EnvSetting("OTEL_EXPORTER_OTLP_HEADERS", secret="otlp-headers")]

MANIFEST = """\
# keep this comment
apiVersion: apps/v1
kind: Deployment
metadata:
  name: svc
spec:
  template:
    spec:
      containers:
        - name: app
          image: x
"""


def inject(tmp_path, kind, name, text, workload="svc", component="."):
    (tmp_path / name).write_text(text)
    return ADAPTERS[kind].inject(Repo(tmp_path), DeployTarget(kind, name), workload, component, ENV)


def test_kubernetes_adds_env_and_secret_ref_keeping_comments(tmp_path):
    result = inject(tmp_path, "kubernetes", "deploy.yaml", MANIFEST)
    text = result.edits[0].content
    assert text.startswith("# keep this comment")
    env = yaml.safe_load(text)["spec"]["template"]["spec"]["containers"][0]["env"]
    assert {"name": "OTEL_SERVICE_NAME", "value": "svc"} in env
    assert {"name": "OTEL_EXPORTER_OTLP_HEADERS",
            "valueFrom": {"secretKeyRef": {"name": "otlp-headers", "key": "OTEL_EXPORTER_OTLP_HEADERS",
                                                    "optional": True}}} in env
    assert result.manual_steps  # the secret must be created by a human


def test_kubernetes_is_idempotent(tmp_path):
    first = inject(tmp_path, "kubernetes", "deploy.yaml", MANIFEST).edits[0].content
    assert inject(tmp_path, "kubernetes", "deploy.yaml", first).edits == []


def test_kubernetes_refuses_to_guess_between_workloads(tmp_path):
    two = MANIFEST + "---\n" + MANIFEST.replace("name: svc", "name: other").replace("# keep this comment\n", "")
    with pytest.raises(DeployError, match="Can't tell which workload"):
        inject(tmp_path, "kubernetes", "deploy.yaml", two.replace("name: svc", "name: worker"))


@pytest.mark.parametrize("env_block", ["    environment:\n      - A=1\n", "    environment:\n      A: '1'\n", ""])
def test_compose_matches_service_by_build_context(tmp_path, env_block):
    text = f"services:\n  web:\n    build: ./api\n{env_block}  db:\n    image: postgres\n"
    result = inject(tmp_path, "compose", "compose.yaml", text, workload="svc", component="api")
    web = yaml.safe_load(result.edits[0].content)["services"]["web"]["environment"]
    flat = web if isinstance(web, dict) else dict(e.split("=", 1) for e in web)
    assert flat["OTEL_SERVICE_NAME"] == "svc" and flat["OTEL_EXPORTER_OTLP_HEADERS"] == "${OTEL_EXPORTER_OTLP_HEADERS:-}"


def test_helm_is_a_manual_step_not_an_edit(tmp_path):
    (tmp_path / "chart").mkdir()
    result = ADAPTERS["helm"].inject(Repo(tmp_path), DeployTarget("helm", "chart"), "svc", ".", ENV)
    assert not result.complete and result.edits == [] and "OTEL_SERVICE_NAME" in result.manual_steps[0]
