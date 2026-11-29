"""Translate vendor-neutral SLIs (OpenTelemetry metric + attributes) into PromQL for Grafana Cloud.

Name mapping is Grafana Cloud's OTLP -> Prometheus translation:
  http.server.request.duration (unit s, histogram) -> http_server_request_duration_seconds_{bucket,count}
  attribute dots -> underscores; resource service.name -> job; deployment.environment.name promoted.
"""
from __future__ import annotations

import re

from ...models.intake import RouteRef
from ...models.specs import SLOSpec

METRICS = {"http.server.request.duration": "http_server_request_duration_seconds"}


def quote(value: str) -> str:
    """A PromQL string literal."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def regex_escape(value: str) -> str:
    """Escape RE2 metacharacters so a route template matches literally."""
    return re.sub(r"([\\.^$|?*+()\[\]{}])", r"\\\1", value)


def selector(service: str, environment: str) -> str:
    return f"job={quote(service)},deployment_environment_name={quote(environment)}"


def route_matchers(routes: list[RouteRef]) -> str:
    methods = sorted({r.method for r in routes})
    paths = sorted({r.path for r in routes})
    method = f"http_request_method={quote(methods[0])}" if len(methods) == 1 else \
        f"http_request_method=~{quote('|'.join(methods))}"
    path = f"http_route={quote(paths[0])}" if len(paths) == 1 else \
        f"http_route=~{quote('|'.join(regex_escape(p) for p in paths))}"
    return f"{method},{path}"


def bucket_label(seconds: float) -> str:
    """`le` label value as Grafana Cloud's OTLP ingestion writes it (Go's shortest float format: 0.5, 1, 2.5).

    Note the Python Prometheus exporter writes 1.0 instead; it agrees only on non-integer bounds.
    """
    return format(float(seconds), "f").rstrip("0").rstrip(".") or "0"


def good_total(slo: SLOSpec) -> tuple[str, str]:
    """Counter selectors for good and total events (grafana_slo ratio queries take raw counters)."""
    metric = METRICS[slo.metric]
    base = f"{selector(slo.service, slo.environment)},{route_matchers(slo.routes)}"
    total = f"{metric}_count{{{base}}}"
    if slo.kind == "availability":
        good = f'{metric}_count{{{base},http_response_status_code!~"5.."}}'
    else:
        good = f"{metric}_bucket{{{base},le={quote(bucket_label(slo.latency_threshold_seconds))}}}"
    return good, total


def error_ratio(slo: SLOSpec, window: str) -> str:
    """Share of bad events over `window`."""
    good, total = good_total(slo)
    return f"(1 - (sum(rate({good}[{window}])) / sum(rate({total}[{window}]))))"


def burn_expr(slo: SLOSpec, long_window: str, short_window: str, threshold: float) -> str:
    """Multi-window burn-rate condition: returns a series only while both windows are over the threshold."""
    t = f"{threshold:.6g}"
    return f"{error_ratio(slo, long_window)} > {t}\nand\n{error_ratio(slo, short_window)} > {t}"


def heartbeat_expr(service: str, environment: str, absent_for: str) -> str:
    return f"absent_over_time(target_info{{{selector(service, environment)}}}[{absent_for}])"
