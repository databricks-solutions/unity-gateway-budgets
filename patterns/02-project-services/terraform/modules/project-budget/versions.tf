terraform {
  required_version = ">= 1.5"

  required_providers {
    databricks = {
      source = "databricks/databricks"
      # 1.146.0 is the first release whose databricks_budget schema has
      # include_external_spend and time_period = "DAY".
      version               = ">= 1.146.0"
      configuration_aliases = [databricks.workspace, databricks.account]
    }
  }
}
