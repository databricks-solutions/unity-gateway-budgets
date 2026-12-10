module "project" {
  source   = "../../modules/project-budget"
  for_each = var.projects

  providers = {
    databricks.workspace = databricks.workspace
    databricks.account   = databricks.account
  }

  project_id    = each.key
  project_group = each.value.group
  catalog       = var.catalog
  schema        = var.schema

  # Only approved routes: a project chooses models, never routing.
  models = { for alias in each.value.models : alias => var.model_routes[alias] }

  workspace_ids          = var.workspace_ids
  include_external_spend = var.include_external_spend

  recreate_on_threshold_change = var.recreate_budgets_on_threshold_change

  monthly_limit_usd          = each.value.monthly_limit_usd
  warning_percentages        = each.value.warning_percentages
  alert_emails               = each.value.alert_emails
  per_user_monthly_limit_usd = each.value.per_user_monthly_limit_usd
  per_user_daily_limit_usd   = each.value.per_user_daily_limit_usd
  per_user_overrides         = each.value.per_user_overrides

  account_id      = var.account_id
  budget_managers = each.value.budget_managers
  budget_viewers  = each.value.budget_viewers
}

output "project_services" {
  description = "Project ID => { model alias => model service name }. Give these names to clients (for example in the coding-agent configuration)."
  value       = { for id, p in module.project : id => p.model_services }
}

output "project_budgets" {
  description = "Project ID => budget ID."
  value       = { for id, p in module.project : id => p.budget_id }
}
