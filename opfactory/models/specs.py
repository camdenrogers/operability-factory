"""Vendor-neutral intermediate specs. Stages produce these; backend adapters compile them.

SLIs are described by OpenTelemetry semantic conventions (metric + attributes), not by any
vendor's query language. That is what keeps the Dynatrace and GCP adapters possible.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .intake import RouteRef

# The one metric every SLI uses today (stable HTTP semantic conventions).
HTTP_SERVER_DURATION = "http.server.request.duration"


class SLOSpec(BaseModel):
    name: str  # unique within the service, e.g. "checkout-availability"
    service: str
    environment: str
    journey: str
    kind: Literal["availability", "latency"]
    description: str
    target: float
    window: str
    routes: list[RouteRef]
    latency_threshold_seconds: float | None = None
    metric: str = HTTP_SERVER_DURATION


class DashboardSpec(BaseModel):
    """One service dashboard: SLO status on top, then golden signals, then dependencies."""

    title: str
    service: str
    environment: str
    slos: list[str]
    # Which dependency rows to show, from the manifest. The layout itself is fixed by the template.
    dependency_kinds: list[str] = []


class AlertSpec(BaseModel):
    name: str
    service: str
    environment: str
    kind: Literal["burn-rate", "heartbeat"]
    severity: str
    for_duration: str
    summary: str
    runbook: str  # path of the runbook, relative to the operability directory
    slo: str | None = None
    factor: float | None = None
    long_window: str | None = None
    short_window: str | None = None
    threshold: float | None = None  # error ratio that fires, factor * (1 - target)
    absent_for: str | None = None
