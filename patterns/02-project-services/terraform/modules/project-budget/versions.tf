terraform {
  required_version = ">= 1.5"

  required_providers {
    databricks = {
      source = "databricks/databricks"
      # 1.143.0: first release whose databricks_budget has include_external_spend (1.141.0)
      # and the DAY time period (1.143.0).
      version               = ">= 1.143.0"
      configuration_aliases = [databricks.workspace, databricks.account]
    }
  }
}
