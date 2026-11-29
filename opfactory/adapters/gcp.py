"""Google Cloud Monitoring adapter (not implemented).

Would compile SLOSpec -> google_monitoring_slo (request-based, on the OTel metric ingested through
Google Managed Prometheus), AlertSpec -> google_monitoring_alert_policy with select_slo_burn_rate,
and DashboardSpec -> google_monitoring_dashboard, via the google Terraform provider.
"""
from .base import NotImplementedAdapter


class GcpAdapter(NotImplementedAdapter):
    name = "gcp"
