resource "grafana_rule_group" "burn_rate" {
  name             = "${local.service}-${local.environment}-slo-burn"
  folder_uid       = grafana_folder.service.uid
  interval_seconds = 60

  dynamic "rule" {
    for_each = local.burn_alerts
    content {
      name      = rule.key
      condition = "B"
      for       = rule.value.burn.for
      # Quiet periods have no requests, so no data is normal, not an outage.
      # Outages are caught by the heartbeat rule below.
      no_data_state  = "OK"
      exec_err_state = "Error"

      labels = {
        service     = local.service
        environment = local.environment
        slo         = rule.value.slo
        severity    = rule.value.burn.severity
      }

      annotations = {
        summary     = "${local.service} ${rule.value.slo} is burning error budget ${rule.value.burn.factor}x too fast (${local.environment})"
        description = "Error ratio is above ${rule.value.threshold} over both ${rule.value.burn.long} and ${rule.value.burn.short}."
        runbook_url = "${local.runbook_base_url}/${rule.key}.md"
      }

      notification_settings {
        contact_point = grafana_contact_point.owner.name
      }

      data {
        ref_id         = "A"
        datasource_uid = var.prometheus_datasource_uid
        relative_time_range {
          from = 21600
          to   = 0
        }
        model = jsonencode({
          refId   = "A"
          instant = true
          expr = format("(%s) > %s\nand\n(%s) > %s",
            replace(local.slos[rule.value.slo].error_ratio, "WINDOW", rule.value.burn.long), rule.value.threshold,
          replace(local.slos[rule.value.slo].error_ratio, "WINDOW", rule.value.burn.short), rule.value.threshold)
        })
      }

      data {
        ref_id         = "B"
        datasource_uid = "__expr__"
        relative_time_range {
          from = 0
          to   = 0
        }
        model = jsonencode({
          refId      = "B"
          type       = "threshold"
          expression = "A"
          conditions = [{ evaluator = { type = "gt", params = [0] } }]
        })
      }
    }
  }
}

# Server health: the SDK exports metrics every 60 s even with no traffic, so missing
# target_info means the process is down (e.g. a preempted node), not idle.
resource "grafana_rule_group" "heartbeat" {
  name             = "${local.service}-${local.environment}-heartbeat"
  folder_uid       = grafana_folder.service.uid
  interval_seconds = 60

  rule {
    name           = "not-reporting"
    condition      = "B"
    for            = "5m"
    no_data_state  = "OK" # absent_over_time returns nothing while healthy
    exec_err_state = "Error"

    labels = {
      service     = local.service
      environment = local.environment
      severity    = "page"
    }

    annotations = {
      summary     = "${local.service} has sent no telemetry for 10 minutes (${local.environment})"
      runbook_url = "${local.runbook_base_url}/not-reporting.md"
    }

    notification_settings {
      contact_point = grafana_contact_point.owner.name
    }

    data {
      ref_id         = "A"
      datasource_uid = var.prometheus_datasource_uid
      relative_time_range {
        from = 600
        to   = 0
      }
      model = jsonencode({
        refId   = "A"
        instant = true
        expr    = "absent_over_time(target_info{${local.selector}}[10m])"
      })
    }

    data {
      ref_id         = "B"
      datasource_uid = "__expr__"
      relative_time_range {
        from = 0
        to   = 0
      }
      model = jsonencode({
        refId      = "B"
        type       = "threshold"
        expression = "A"
        conditions = [{ evaluator = { type = "gt", params = [0] } }]
      })
    }
  }
}
