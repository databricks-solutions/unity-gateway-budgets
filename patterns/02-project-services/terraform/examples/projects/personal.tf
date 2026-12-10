# Personal tiers: one budget over the shared services, separate from every project budget.
# Budgets are additive. Tagging shared services scope=personal and project services scope=projects
# keeps the two scopes from overlapping, so a project call never counts against a personal tier.

resource "databricks_entity_tag_assignment" "personal_scope" {
  provider = databricks.workspace
  for_each = var.personal == null ? toset([]) : toset(var.personal.services)

  entity_type = "model-services"
  entity_name = each.value
  tag_key     = "scope"
  tag_value   = "personal"
}

data "databricks_group" "tier" {
  provider     = databricks.account
  for_each     = var.personal == null ? {} : var.personal.tier_groups
  display_name = each.key
}

# Scope can't change in place, so a scope change always recreates the budget. Threshold changes do
# so only with recreate_budgets_on_threshold_change (see the project-budget module for why, and for
# the month-to-date reset this causes). Tier-group overrides always update in place.
resource "terraform_data" "personal_scope" {
  count = var.personal == null ? 0 : 1
  input = {
    include_external_spend = var.include_external_spend
    workspace_ids          = sort(var.workspace_ids)
  }
}

resource "terraform_data" "personal_alerts" {
  count = var.personal == null ? 0 : 1
  input = !var.recreate_budgets_on_threshold_change ? null : {
    base_monthly_limit_usd = tostring(var.personal.base_monthly_limit_usd)
    daily_limit_usd        = try(tostring(var.personal.daily_limit_usd), null)
  }
}

resource "databricks_budget" "personal" {
  provider = databricks.account
  count    = var.personal == null ? 0 : 1

  display_name           = "ug-personal-tiers"
  resource_type          = "BUDGET_RESOURCE_TYPE_UNITY_AI_GATEWAY"
  include_external_spend = var.include_external_spend

  filter {
    dynamic "workspace_id" {
      for_each = length(var.workspace_ids) > 0 ? [1] : []
      content {
        operator = "IN"
        values   = var.workspace_ids
      }
    }
    tags {
      key = "scope"
      value {
        operator = "IN"
        values   = ["personal"]
      }
    }
  }

  # Base tier for everyone; tier groups raise it (the highest override applies).
  alert_configurations {
    time_period        = "MONTH"
    trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
    quantity_type      = "LIST_PRICE_DOLLARS_USD"
    quantity_threshold = tostring(var.personal.base_monthly_limit_usd)
    scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_PER_USER"

    dynamic "principal_overrides" {
      for_each = var.personal.tier_groups
      content {
        principal_id       = data.databricks_group.tier[principal_overrides.key].id
        override_threshold = format("%.2f", principal_overrides.value)
      }
    }

    action_configurations {
      action_type = "BLOCK_USAGE"
    }
  }

  dynamic "alert_configurations" {
    for_each = try(var.personal.daily_limit_usd, null) == null ? [] : [tostring(var.personal.daily_limit_usd)]
    content {
      time_period        = "DAY"
      trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
      quantity_type      = "LIST_PRICE_DOLLARS_USD"
      quantity_threshold = alert_configurations.value
      scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_PER_USER"
      action_configurations {
        action_type = "BLOCK_USAGE"
      }
    }
  }

  depends_on = [databricks_entity_tag_assignment.personal_scope]

  lifecycle {
    replace_triggered_by  = [terraform_data.personal_scope, terraform_data.personal_alerts]
    create_before_destroy = true
  }
}

resource "databricks_access_control_rule_set" "personal" {
  provider = databricks.account
  count    = var.personal == null ? 0 : (length(var.personal.budget_managers) > 0 ? 1 : 0)

  name = "accounts/${var.account_id}/budgets/${databricks_budget.personal[0].budget_configuration_id}/ruleSets/default"
  grant_rules {
    principals = var.personal.budget_managers
    role       = "roles/budget.manager"
  }
}

# Safety net across everything (projects, personal, Genie). Alerts only.
resource "databricks_budget" "backstop" {
  provider = databricks.account
  count    = var.backstop == null ? 0 : 1

  display_name           = "ug-account-backstop"
  resource_type          = "BUDGET_RESOURCE_TYPE_UNITY_AI_GATEWAY"
  include_external_spend = var.include_external_spend

  # An explicit empty filter avoids a perpetual diff on budgets without filters.
  filter {}

  alert_configurations {
    time_period        = "MONTH"
    trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
    quantity_type      = "LIST_PRICE_DOLLARS_USD"
    quantity_threshold = tostring(var.backstop.monthly_usd)
    scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED"

    dynamic "action_configurations" {
      for_each = var.backstop.alert_emails
      content {
        action_type = "EMAIL_NOTIFICATION"
        target      = action_configurations.value
      }
    }
  }
}
