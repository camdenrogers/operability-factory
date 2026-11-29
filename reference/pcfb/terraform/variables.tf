variable "alert_email" {
  description = "Where alerts are sent. Passed in by CI from the secret store so it never appears in the repo."
  type        = string
  sensitive   = true
}

variable "prometheus_datasource_uid" {
  description = "Grafana Cloud's Prometheus (Mimir) data source."
  type        = string
  default     = "grafanacloud-prom"
}

locals {
  service     = "pcfb-backend"
  environment = "test"
  owner       = "camdenrogers"
  tier        = "tier-2"

  runbook_base_url = "https://github.com/camdenrogers/pcfb/blob/main/operability/runbooks"

  # Every series for this service in this environment.
  selector = "job=\"${local.service}\",deployment_environment_name=\"${local.environment}\""
  requests = "http_server_request_duration_seconds"

  # One entry per SLO (one per journey + signal). WINDOW is replaced by each alert's windows.
  slos = {
    predict-availability = {
      journey     = "Get a matchup prediction"
      description = "Share of /api/predict requests that don't fail with a 5xx."
      target      = 0.995
      good        = "${local.requests}_count{${local.selector},http_route=\"/api/predict\",http_response_status_code!~\"5..\"}"
      total       = "${local.requests}_count{${local.selector},http_route=\"/api/predict\"}"
      error_ratio = <<-EOT
        sum(rate(${local.requests}_count{${local.selector},http_route="/api/predict",http_response_status_code=~"5.."}[WINDOW]))
        /
        sum(rate(${local.requests}_count{${local.selector},http_route="/api/predict"}[WINDOW]))
      EOT
    }
    predict-latency = {
      journey     = "Get a matchup prediction"
      description = "Share of /api/predict requests served in under 500 ms (p95 < 500 ms)."
      target      = 0.95
      good        = "${local.requests}_bucket{${local.selector},http_route=\"/api/predict\",le=\"0.5\"}"
      total       = "${local.requests}_count{${local.selector},http_route=\"/api/predict\"}"
      error_ratio = <<-EOT
        1 - (
          sum(rate(${local.requests}_bucket{${local.selector},http_route="/api/predict",le="0.5"}[WINDOW]))
          /
          sum(rate(${local.requests}_count{${local.selector},http_route="/api/predict"}[WINDOW]))
        )
      EOT
    }
    browse-availability = {
      journey     = "Browse power ratings"
      description = "Share of ratings/teams/model requests that don't fail with a 5xx."
      target      = 0.995
      good        = "${local.requests}_count{${local.selector},http_route=~\"/api/(rankings|teams|model)\",http_response_status_code!~\"5..\"}"
      total       = "${local.requests}_count{${local.selector},http_route=~\"/api/(rankings|teams|model)\"}"
      error_ratio = <<-EOT
        sum(rate(${local.requests}_count{${local.selector},http_route=~"/api/(rankings|teams|model)",http_response_status_code=~"5.."}[WINDOW]))
        /
        sum(rate(${local.requests}_count{${local.selector},http_route=~"/api/(rankings|teams|model)"}[WINDOW]))
      EOT
    }
  }

  # Multi-window, multi-burn-rate (Google SRE workbook). Fires only if both windows burn.
  burn_rates = {
    fast-burn = { factor = 14.4, long = "1h", short = "5m", severity = "page", for = "2m" }
    slow-burn = { factor = 6, long = "6h", short = "30m", severity = "page", for = "15m" }
  }

  burn_alerts = {
    for pair in setproduct(keys(local.slos), keys(local.burn_rates)) :
    "${pair[0]}-${pair[1]}" => {
      slo       = pair[0]
      burn      = local.burn_rates[pair[1]]
      threshold = format("%.4f", local.burn_rates[pair[1]].factor * (1 - local.slos[pair[0]].target))
    }
  }
}
