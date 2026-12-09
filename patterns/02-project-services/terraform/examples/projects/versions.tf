terraform {
  required_version = ">= 1.5"

  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = ">= 1.146.0"
    }
  }
}

# Workspace that hosts the model services. Authenticate with a profile, OAuth M2M, or environment
# variables; see https://registry.terraform.io/providers/databricks/databricks/latest/docs.
provider "databricks" {
  alias   = "workspace"
  host    = var.workspace_host
  profile = var.workspace_profile
}

# Account console, for budgets, budget permissions and principal lookups. Needs an account admin
# (or, for an existing budget, a Budget Manager on that budget).
provider "databricks" {
  alias      = "account"
  host       = var.account_host
  account_id = var.account_id
  profile    = var.account_profile
}
