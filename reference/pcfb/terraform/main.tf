resource "grafana_folder" "service" {
  uid   = "${local.service}-${local.environment}"
  title = "${local.service} (${local.environment})"
}

# Alerts route to this contact point via each rule's notification_settings, so the
# stack-wide notification policy (a singleton other teams may own) is never touched.
resource "grafana_contact_point" "owner" {
  name = "${local.service}-${local.environment}-owner"

  email {
    addresses = [var.alert_email]
  }
}

# --- SLOs (tracking only; burn-rate alerts are explicit rules in alerts.tf) ---------------

resource "grafana_slo" "this" {
  for_each = local.slos

  name        = "${local.service} ${each.key} (${local.environment})"
  description = "${each.value.journey}: ${each.value.description}"
  folder_uid  = grafana_folder.service.uid

  query {
    type = "ratio"
    ratio {
      success_metric = each.value.good
      total_metric   = each.value.total
    }
  }

  objectives {
    value  = each.value.target
    window = "28d"
  }

  destination_datasource {
    uid = var.prometheus_datasource_uid
  }

  label {
    key   = "service"
    value = local.service
  }
  label {
    key   = "environment"
    value = local.environment
  }
  label {
    key   = "tier"
    value = local.tier
  }
}
