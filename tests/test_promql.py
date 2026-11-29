from opfactory.adapters.grafana import promql
from opfactory.adapters.grafana.hcl import to_hcl
from opfactory.models.intake import RouteRef
from opfactory.models.specs import SLOSpec


def slo(kind="availability", routes=("GET /a",), threshold=None):
    return SLOSpec(name="j-" + kind, service="svc", environment="test", journey="J", kind=kind, description="d",
                   target=0.995, window="28d", routes=[RouteRef.parse(r) for r in routes],
                   latency_threshold_seconds=threshold)


def test_single_route_is_an_exact_match():
    good, total = promql.good_total(slo())
    assert total == ('http_server_request_duration_seconds_count{job="svc",deployment_environment_name="test",'
                     'http_request_method="GET",http_route="/a"}')
    assert good.endswith(',http_response_status_code!~"5.."}')


def test_several_routes_become_an_escaped_regex():
    _, total = promql.good_total(slo(routes=("GET /items/{id}", "GET /items")))
    assert r'http_route=~"/items|/items/\\{id\\}"' in total


def test_latency_uses_the_bucket_label_as_grafana_cloud_writes_it():
    good, _ = promql.good_total(slo("latency", threshold=1.0))
    assert 'le="1"}' in good
    assert promql.bucket_label(0.5) == "0.5" and promql.bucket_label(2.5) == "2.5"


def test_burn_expression_needs_both_windows():
    expr = promql.burn_expr(slo(), "1h", "5m", 0.072)
    assert "[1h]" in expr and "[5m]" in expr and expr.count("> 0.072") == 2 and "\nand\n" in expr


def test_hcl_escapes_templates_and_quotes_reserved_keys():
    out = to_hcl({"for": "${x}", "ok_key": 1.5})
    assert '"for" = "$${x}"' in out and "ok_key = 1.5" in out
