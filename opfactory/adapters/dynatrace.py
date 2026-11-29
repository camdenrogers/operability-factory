"""Dynatrace adapter (not implemented).

Would compile SLOSpec -> Dynatrace SLO (metric expressions on builtin:service.* or OTel-ingested
http.server.request.duration), AlertSpec -> metric events with burn-rate thresholds, and
DashboardSpec -> a Dynatrace dashboard, via the dynatrace-oss/dynatrace Terraform provider.
"""
from .base import NotImplementedAdapter


class DynatraceAdapter(NotImplementedAdapter):
    name = "dynatrace"
