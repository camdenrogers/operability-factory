locals {
  ds = { type = "prometheus", uid = var.prometheus_datasource_uid }

  # 28-day SLI and error budget remaining, computed straight from the raw counters so the
  # dashboard doesn't depend on any vendor's SLO recording rules.
  slo_panels = flatten([
    for i, name in keys(local.slos) : [
      {
        type        = "stat"
        title       = "${name}: SLI, 28d (target ${local.slos[name].target * 100}%)"
        datasource  = local.ds
        gridPos     = { x = i * 8, y = 0, w = 8, h = 4 }
        fieldConfig = { defaults = { unit = "percentunit", decimals = 3 } }
        targets = [{ refId = "A", datasource = local.ds,
        expr = "sum(increase(${local.slos[name].good}[28d])) / sum(increase(${local.slos[name].total}[28d]))" }]
      },
      {
        type       = "stat"
        title      = "${name}: error budget remaining"
        datasource = local.ds
        gridPos    = { x = i * 8, y = 4, w = 8, h = 4 }
        fieldConfig = { defaults = {
          unit = "percentunit", decimals = 1, min = 0, max = 1
          thresholds = { mode = "absolute", steps = [
            { color = "red", value = null }, { color = "orange", value = 0.25 }, { color = "green", value = 0.5 }
          ] }
        } }
        targets = [{ refId = "A", datasource = local.ds,
        expr = "1 - (1 - sum(increase(${local.slos[name].good}[28d])) / sum(increase(${local.slos[name].total}[28d]))) / ${1 - local.slos[name].target}" }]
      },
    ]
  ])

  timeseries = [
    { title = "Traffic: requests/s by route", unit = "reqps", x = 0, y = 9,
    expr = "sum by (http_route) (rate(${local.requests}_count{${local.selector}}[5m]))" },
    { title = "Errors: 5xx ratio by route", unit = "percentunit", x = 12, y = 9,
    expr = "sum by (http_route) (rate(${local.requests}_count{${local.selector},http_response_status_code=~\"5..\"}[5m])) / sum by (http_route) (rate(${local.requests}_count{${local.selector}}[5m]))" },
    { title = "Latency: p95 by route", unit = "s", x = 0, y = 17,
    expr = "histogram_quantile(0.95, sum by (le, http_route) (rate(${local.requests}_bucket{${local.selector}}[5m])))" },
    { title = "Saturation: process CPU (cores) and memory", unit = "short", x = 12, y = 17,
    expr = "sum(rate(process_cpu_time_seconds_total{${local.selector}}[5m]))" },
    { title = "Dependencies: outbound HTTP p95 by host", unit = "s", x = 0, y = 25,
    expr = "histogram_quantile(0.95, sum by (le, server_address) (rate(http_client_request_duration_seconds_bucket{${local.selector}}[5m])))" },
    { title = "Dependencies: outbound HTTP error ratio by host", unit = "percentunit", x = 12, y = 25,
    expr = "sum by (server_address) (rate(http_client_request_duration_seconds_count{${local.selector},http_response_status_code=~\"5..\"}[5m])) / sum by (server_address) (rate(http_client_request_duration_seconds_count{${local.selector}}[5m]))" },
  ]

  dashboard = {
    uid           = "${local.service}-${local.environment}"
    title         = "${local.service} (${local.environment})"
    tags          = ["operability", local.service, local.environment, local.tier]
    schemaVersion = 39
    time          = { from = "now-6h", to = "now" }
    refresh       = "1m"
    panels = concat(
      local.slo_panels,
      [{
        type        = "stat"
        title       = "Heartbeat: instances reporting"
        datasource  = local.ds
        gridPos     = { x = 0, y = 8, w = 24, h = 1 }
        fieldConfig = { defaults = { thresholds = { mode = "absolute", steps = [{ color = "red", value = null }, { color = "green", value = 1 }] } } }
        targets     = [{ refId = "A", datasource = local.ds, expr = "count(target_info{${local.selector}}) or vector(0)" }]
      }],
      [for p in local.timeseries : {
        type        = "timeseries"
        title       = p.title
        datasource  = local.ds
        gridPos     = { x = p.x, y = p.y, w = 12, h = 8 }
        fieldConfig = { defaults = { unit = p.unit } }
        targets     = [{ refId = "A", datasource = local.ds, expr = p.expr }]
      }],
    )
  }
}

resource "grafana_dashboard" "service" {
  folder      = grafana_folder.service.uid
  overwrite   = true
  config_json = jsonencode(local.dashboard)
}

output "dashboard_url" {
  value = grafana_dashboard.service.url
}
