"""Demo tooling and verification: probe plans, placeholder filling, traffic against a real (local) server,
and how verification turns projected readiness into verified."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from opfactory.demo import fill, probe_plan, run_traffic
from opfactory.models import ServiceIntake
from opfactory.verify import apply_verification


def intake(**kw):
    data = {"name": "svc", "repo": {"path": "."}, "owner": "o", "criticality": "tier-2", "url": "http://x",
            "journeys": [{"name": "Buy", "routes": ["GET /items", "GET /items/{id}", "POST /orders"],
                          "probe": ["GET /items", "GET /items/{id}"]},
                         {"name": "Browse", "routes": ["GET /catalog", "GET /catalog/{slug}"]}]}
    data.update(kw)
    return ServiceIntake.model_validate(data)


def test_probe_plan_uses_probes_or_parameter_free_get_routes():
    assert probe_plan(intake()) == [[("GET", "/items"), ("GET", "/items/{id}")], [("GET", "/catalog")]]


def test_fill_takes_distinct_values_from_the_previous_response():
    teams = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    path = fill("/predict?a={id}&b={id}", teams)
    a, b = path.split("a=")[1].split("&b=")
    assert {int(a), int(b)} == {1, 2}
    assert fill("/x/{slug}", {"items": [{"id": 7}]}) == "/x/7"  # falls back to id
    assert fill("/x/{id}", None) is None  # nothing to fill from: skip, don't guess


def test_traffic_against_a_local_server():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = json.dumps([{"id": 1}, {"id": 2}] if self.path == "/items" else {"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        svc = intake(url=f"http://127.0.0.1:{server.server_port}")
        counts = run_traffic(svc, minutes=0.02, rps=20, log=lambda _: None)
    finally:
        server.shutdown()
    assert counts[200] >= 3 and counts.get(0, 0) == 0
    assert any(h.startswith("/items/") for h in hits)  # placeholder filled from /items


def test_verification_upgrades_projected_checks():
    after = {"score": 95, "verified_score": 70, "checks": [
        {"name": "metrics_exported", "weight": 10, "state": "projected", "evidence": "configured"},
        {"name": "traces_exported", "weight": 10, "state": "projected", "evidence": "configured"},
        {"name": "alerting_proven", "weight": 5, "state": "fail", "evidence": "not yet"},
        {"name": "dashboard", "weight": 75, "state": "pass", "evidence": "x"}]}
    verified = {"metrics": {"ok": True, "evidence": "seen"}, "traces": {"ok": False, "evidence": "none"},
                "alerting": {"ok": True, "evidence": "fired 1 time"}}
    weights = {c["name"]: c["weight"] for c in after["checks"]}
    out = apply_verification(after, verified, weights)
    states = {c["name"]: c["state"] for c in out["checks"]}
    assert states == {"metrics_exported": "pass", "traces_exported": "projected", "alerting_proven": "pass",
                      "dashboard": "pass"}
    assert out["verified_score"] == 90 and out["score"] == 100
