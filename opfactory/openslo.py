"""SLOSpec <-> OpenSLO v1 documents.

The SLI is described with OpenTelemetry semantic conventions (`metricSource.type: OpenTelemetry`),
so the document stays vendor-neutral. Each backend adapter turns it into its own query language.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .models.specs import SLOSpec

DNS_LABEL = r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$"


def to_openslo(slo: SLOSpec) -> dict:
    attrs = {"service.name": slo.service, "deployment.environment.name": slo.environment}
    routes = [f"{r.method} {r.path}" for r in slo.routes]
    good_condition = ("http.response.status_code < 500" if slo.kind == "availability"
                      else f"duration <= {slo.latency_threshold_seconds}s")
    source = {"metric": slo.metric, "attributes": attrs, "routes": routes}
    return {
        "apiVersion": "openslo/v1",
        "kind": "SLO",
        "metadata": {
            "name": f"{slo.service}-{slo.name}"[:63].rstrip("-"),
            "displayName": f"{slo.journey}: {slo.kind}",
            "labels": {"service": slo.service, "environment": slo.environment},
        },
        "spec": {
            "service": slo.service,
            "description": slo.description,
            "budgetingMethod": "Occurrences",
            "timeWindow": [{"duration": slo.window, "isRolling": True}],
            "objectives": [{"target": slo.target}],
            "indicator": {
                "metadata": {"name": f"{slo.service}-{slo.name}"[:63].rstrip("-")},
                "spec": {"ratioMetric": {
                    "counter": True,
                    "good": {"metricSource": {"type": "OpenTelemetry", "spec": {**source, "condition": good_condition}}},
                    "total": {"metricSource": {"type": "OpenTelemetry", "spec": source}},
                }},
            },
        },
    }


# --- structural validation (the subset of OpenSLO v1 the factory emits) ---------------------------

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Metadata(_Strict):
    name: str = Field(pattern=DNS_LABEL)
    displayName: str | None = None
    labels: dict[str, str] = {}


class _Objective(_Strict):
    target: float = Field(gt=0, lt=1)


class _TimeWindow(_Strict):
    duration: str = Field(pattern=r"^\d+[mhdwMQY]$")
    isRolling: bool


class _MetricSource(_Strict):
    type: str
    spec: dict


class _Metric(_Strict):
    metricSource: _MetricSource


class _Ratio(_Strict):
    counter: bool
    good: _Metric
    total: _Metric


class _IndicatorSpec(_Strict):
    ratioMetric: _Ratio


class _Indicator(_Strict):
    metadata: _Metadata
    spec: _IndicatorSpec


class _Spec(_Strict):
    service: str
    description: str | None = Field(default=None, max_length=1050)
    budgetingMethod: Literal["Occurrences", "Timeslices", "RatioTimeslices"]
    timeWindow: list[_TimeWindow] = Field(min_length=1, max_length=1)
    objectives: list[_Objective] = Field(min_length=1)
    indicator: _Indicator


class OpenSLODocument(_Strict):
    apiVersion: Literal["openslo/v1"]
    kind: Literal["SLO"]
    metadata: _Metadata
    spec: _Spec
