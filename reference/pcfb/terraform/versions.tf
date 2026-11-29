# Applied only by the target repo's CI after a human merges the PR. Never applied locally.
terraform {
  required_version = ">= 1.6"

  required_providers {
    grafana = {
      source  = "grafana/grafana"
      version = "~> 4.55"
    }
  }

  # State lives next to the service's other state. Prefix is per service + environment.
  backend "gcs" {
    bucket = "pcfb-platform-tfstate"
    prefix = "operability/pcfb-backend/test"
  }
}

# GRAFANA_URL and GRAFANA_AUTH come from CI environment variables (read from the
# service's secret store), never from files.
provider "grafana" {}
