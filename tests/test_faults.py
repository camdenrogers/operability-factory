"""The fault hook (templates/packs/python/opfactory_faults.py), run against real apps with real
OpenTelemetry instrumentation in a clean subprocess: inert outside test, key-protected, and its injected
failures are measured under the real route."""
import json
import os
import subprocess
import sys

import pytest

from opfactory import ROOT

MODULE_DIR = ROOT / "templates" / "packs" / "python"
KEY = "test-ingest-key-" + "0" * 16

APPS = {
    "fastapi": '''
from fastapi import FastAPI
app = FastAPI()
@app.get("/items/{item_id}")
def item(item_id: int): return {"ok": True}
''',
    "flask": '''
from flask import Flask
app = Flask(__name__)
@app.get("/items/<int:item_id>")
def item(item_id): return {"ok": True}
''',
}

DRIVER = r'''
import json, os, sys
os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = "http"
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from prometheus_client import generate_latest, REGISTRY
metrics.set_meter_provider(MeterProvider(metric_readers=[PrometheusMetricReader()]))
kind = sys.argv[1]
if kind == "fastapi":
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    FastAPIInstrumentor().instrument()          # as opentelemetry-instrument does, before the app exists
    import opfactory_faults
    from fastapi.testclient import TestClient
    client = TestClient(opfactory_faults.app)
    def call(method, path, auth=None, body=None):
        r = client.request(method, path, headers={"Authorization": auth} if auth else {}, json=body)
        return r.status_code
else:
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    FlaskInstrumentor().instrument()
    import opfactory_faults
    client = opfactory_faults.app.test_client()
    def call(method, path, auth=None, body=None):
        return client.open(path, method=method, headers={"Authorization": auth} if auth else {}, json=body).status_code
key = os.environ["KEY"]
out = {"enabled": opfactory_faults.ENABLED,
       "before": call("GET", "/items/1"),
       "no_key": call("POST", "/__opfactory/faults", body={"error_rate": 1}),
       "wrong_key": call("POST", "/__opfactory/faults", auth="Bearer nope", body={"error_rate": 1})}
if opfactory_faults.ENABLED:
    out["start"] = call("POST", "/__opfactory/faults", auth=f"Bearer {key}", body={"error_rate": 1, "minutes": 5})
    out["during"] = call("GET", "/items/1")
    out["stop"] = call("DELETE", "/__opfactory/faults", auth=f"Bearer {key}")
    out["after"] = call("GET", "/items/1")
out["recorded_503_routes"] = sorted({l.split('http_route="')[1].split('"')[0] for l in generate_latest(REGISTRY).decode().splitlines()
    if l.startswith("http_server_request_duration_seconds_count{") and 'status_code="503"' in l and 'http_route="' in l})
print(json.dumps(out))
'''


def run(kind, tmp_path, environment):
    (tmp_path / "appmod.py").write_text(APPS[kind])
    (tmp_path / "driver.py").write_text(DRIVER)
    env = {**os.environ, "PYTHONPATH": f"{tmp_path}{os.pathsep}{MODULE_DIR}", "OPFACTORY_APP": "appmod:app",
           "OTEL_RESOURCE_ATTRIBUTES": f"deployment.environment.name={environment}",
           "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer%20{KEY}", "KEY": KEY, "PYTHONWARNINGS": "ignore"}
    result = subprocess.run([sys.executable, str(tmp_path / "driver.py"), kind], capture_output=True, text=True,
                            env=env, cwd=tmp_path, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("kind,route", [("fastapi", "/items/{item_id}"), ("flask", "/items/<int:item_id>")])
def test_fault_hook_in_test_is_key_protected_and_measured(kind, route, tmp_path):
    pytest.importorskip(kind)
    r = run(kind, tmp_path, "test")
    assert r["enabled"] and r["before"] == 200
    assert r["no_key"] == 401 and r["wrong_key"] == 401
    assert r["start"] == 200 and r["during"] == 503 and r["stop"] == 200 and r["after"] == 200
    assert r["recorded_503_routes"] == [route]  # injected failures count against the route's SLOs


@pytest.mark.parametrize("kind", ["fastapi", "flask"])
def test_fault_hook_is_inert_outside_test(kind, tmp_path):
    pytest.importorskip(kind)
    r = run(kind, tmp_path, "prod")
    assert not r["enabled"] and r["before"] == 200
    assert r["no_key"] == 404 and r["wrong_key"] == 404  # the control path doesn't even exist
    assert r["recorded_503_routes"] == []
