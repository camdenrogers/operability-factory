resource "grafana_folder" "service" {
  uid   = substr("${local.service}-${local.environment}", 0, 40)
  title = local.folder_title
}

# Alerts route here through each rule's notification_settings, so the stack-wide notification
# policy (shared with other teams) is never touched.
resource "grafana_contact_point" "owner" {
  name = "${local.service}-${local.environment}-owner"

  email {
    addresses = [var.contact_point_address]
  }
}

# SLOs are tracked here; their burn-rate alerts are explicit rules in alerts.tf.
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
    window = each.value.window
  }

  destination_datasource {
    uid = local.datasource_uid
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
