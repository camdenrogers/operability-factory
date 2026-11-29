import os
import subprocess
import sys

import pytest

from opfactory import ROOT
from opfactory.discovery import Repo, discover
from opfactory.packs.python import PythonPack, _add_requirements, _wrap_start

PACK = PythonPack()


@pytest.mark.parametrize("before,after", [
    ('CMD ["uvicorn", "app:app"]\n', 'CMD ["opentelemetry-instrument", "uvicorn", "app:app"]\n'),
    ("CMD gunicorn app:app -w 2\n", 'CMD ["opentelemetry-instrument", "gunicorn", "app:app", "-w", "2"]\n'),
    ('ENTRYPOINT ["python", "-m", "svc"]\nCMD ["--port", "80"]\n',
     'ENTRYPOINT ["opentelemetry-instrument", "python", "-m", "svc"]\nCMD ["--port", "80"]\n'),
    ('CMD ["uvicorn", \\\n     "app:app"]\n', 'CMD ["opentelemetry-instrument", "uvicorn", "app:app"]\n'),
])
def test_wrap_start(before, after):
    assert _wrap_start("FROM python:3.12\n" + before) == "FROM python:3.12\n" + after


def test_wrap_start_is_idempotent():
    once = _wrap_start('FROM python\nCMD ["uvicorn", "app:app"]\n')
    assert _wrap_start(once) is None


def test_add_requirements_only_adds_missing_and_is_idempotent():
    pkgs = {"opentelemetry-distro": "1", "opentelemetry-instrumentation-flask": "1"}
    first = _add_requirements("flask==3\nOpenTelemetry_Distro>=0\n", pkgs)
    assert "opentelemetry-instrumentation-flask==1" in first and "opentelemetry-distro==1" not in first
    assert _add_requirements(first, pkgs) is None


def test_detects_the_flask_sample():
    repo = Repo(ROOT / "examples" / "bookshelf")
    component = discover(repo).components[0]
    d = PACK.detect(repo, component)
    assert (d.framework, d.server, d.entry_point, d.language_version) == ("flask", "gunicorn", "app:app", "3.13")
    assert {"GET /books", "GET /books/<int:book_id>", "POST /books", "POST /orders"} <= set(d.routes)
    assert d.health_endpoint == "/healthz"
    assert {(x.name, x.kind) for x in d.dependencies} == {("sql database", "database"),
                                                           ("pricing.bookshelf-demo.net", "http-api")}


def test_instrumentation_packages_follow_dependencies():
    pkgs = PACK.packages_for({"fastapi", "starlette", "httpx", "psycopg"})
    assert "opentelemetry-instrumentation-fastapi" in pkgs and "opentelemetry-instrumentation-starlette" not in pkgs
    assert {"opentelemetry-instrumentation-httpx", "opentelemetry-instrumentation-psycopg",
            "opentelemetry-instrumentation-system-metrics"} <= set(pkgs)


# --- metric contract ----------------------------------------------------------------------------
# The Grafana adapter's queries assume these metric names, labels and buckets. Prove them against the
# real SDK and instrumentations, translated to Prometheus names, for each supported framework.

PROBE = r'''
import os, sys
os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = "http"
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from prometheus_client import generate_latest, REGISTRY
metrics.set_meter_provider(MeterProvider(metric_readers=[PrometheusMetricReader()]))
if sys.argv[1] == "fastapi":
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    app = FastAPI()
    @app.get("/items/{item_id}")
    def item(item_id: int): return {}
    @app.get("/boom")
    def boom(): raise RuntimeError()
    FastAPIInstrumentor.instrument_app(app)
    client, path = TestClient(app, raise_server_exceptions=False), "/items/1"
else:
    import logging; logging.disable(logging.CRITICAL)
    from flask import Flask
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    app = Flask(__name__)
    @app.get("/items/<int:item_id>")
    def item(item_id): return {}
    @app.get("/boom")
    def boom(): raise RuntimeError()
    FlaskInstrumentor().instrument_app(app)
    client, path = app.test_client(), "/items/1"
client.get(path); client.get("/boom")
print(generate_latest(REGISTRY).decode())
'''


@pytest.mark.parametrize("framework,route", [("fastapi", "/items/{item_id}"), ("flask", "/items/<int:item_id>")])
def test_metric_contract(framework, route):
    pytest.importorskip(framework)
    pytest.importorskip("opentelemetry.exporter.prometheus")
    out = subprocess.run([sys.executable, "-c", PROBE, framework], capture_output=True, text=True,
                         env={**os.environ, "PYTHONWARNINGS": "ignore"}, timeout=60).stdout
    count = [line for line in out.splitlines() if line.startswith("http_server_request_duration_seconds_count{")]
    assert any(f'http_route="{route}"' in line and 'http_response_status_code="200"' in line
               and 'http_request_method="GET"' in line for line in count)
    assert any('http_route="/boom"' in line and 'http_response_status_code="500"' in line for line in count)
    assert any(line.startswith("http_server_request_duration_seconds_bucket{") and 'le="0.5"' in line
               for line in out.splitlines()), "the 0.5 s latency threshold must be a bucket boundary"
    assert "target_info{" in out
