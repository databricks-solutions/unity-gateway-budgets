output "model_services" {
  description = "Model alias => full model service name (<catalog>.<schema>.<service>). Clients call these names."
  value       = { for alias, s in local.services : alias => s.full_name }
}

output "budget_id" {
  description = "Budget configuration ID."
  value       = databricks_budget.this.budget_configuration_id
}

output "budget_display_name" {
  description = "Budget name in the account console."
  value       = databricks_budget.this.display_name
}

output "tags" {
  description = "Tags set on every project model service."
  value       = local.tags
}
