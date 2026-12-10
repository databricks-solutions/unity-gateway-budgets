# One project = its own model services (tagged with the project ID) + one budget scoped to that tag.
#
# Workspace-level resources (model services, tags, grants) use the `databricks.workspace` provider.
# Account-level resources (budget, budget permissions, principal lookups) use `databricks.account`.

locals {
  prefix      = coalesce(var.service_name_prefix, "prj-${var.project_id}-")
  budget_name = coalesce(var.budget_display_name, "ug-project-${var.project_id}")

  # Tags on every project service. The project tag is set last so it cannot be overridden.
  tags = merge(var.service_tags, { (var.project_tag_key) = var.project_id })

  services = {
    for alias, m in var.models : alias => {
      id        = lower("${local.prefix}${alias}")
      full_name = lower("${var.catalog}.${var.schema}.${local.prefix}${alias}")
      model     = m
    }
  }

  service_tags = merge([
    for alias, s in local.services : {
      for k, v in local.tags : "${alias}/${k}" => { service = s.full_name, key = k, value = v }
    }
  ]...)

  grantees = distinct(concat([var.project_group], var.additional_principals))
  service_grants = merge([
    for alias, s in local.services : {
      for p in local.grantees : "${alias}/${p}" => { service = s.full_name, principal = p }
    }
  ]...)

  # Thresholds are strings in the API. tostring() avoids "250.00" vs "250" diffs.
  # sort() is lexical, so sort zero-padded strings and convert back to get ascending numeric order.
  warning_thresholds = var.monthly_limit_usd == null || length(var.alert_emails) == 0 ? [] : [
    for k in sort([for p in distinct(var.warning_percentages) : format("%020.4f", var.monthly_limit_usd * p / 100)]) :
    tostring(tonumber(k))
  ]

  block_actions = concat(
    [{ action_type = "BLOCK_USAGE", target = null }],
    var.email_on_block ? [for e in var.alert_emails : { action_type = "EMAIL_NOTIFICATION", target = e }] : []
  )

  # Budget scope is immutable in the API. Any change here replaces the budget (see terraform_data below).
  budget_scope = {
    resource_type          = "BUDGET_RESOURCE_TYPE_UNITY_AI_GATEWAY"
    include_external_spend = var.include_external_spend
    workspace_ids          = sort(var.workspace_ids)
    tag_key                = var.project_tag_key
    tag_value              = var.project_id
  }

  manage_permissions = length(var.budget_managers) + length(var.budget_viewers) > 0
}

# ---------------------------------------------------------------------------
# Model services
# ---------------------------------------------------------------------------

resource "databricks_ai_gateway_model_service" "this" {
  provider = databricks.workspace
  for_each = local.services

  parent           = "schemas/${var.catalog}.${var.schema}"
  model_service_id = each.value.id
  comment          = coalesce(each.value.model.comment, "Project ${var.project_id}: ${each.key}. Managed by Terraform.")

  config = {
    routing = {
      destinations = each.value.model.destinations
      fallback = length(each.value.model.fallback_destinations) > 0 ? {
        destinations = each.value.model.fallback_destinations
      } : null
    }
    rate_limits     = length(each.value.model.rate_limits) > 0 ? each.value.model.rate_limits : null
    inference_table = each.value.model.inference_table
  }
}

resource "databricks_entity_tag_assignment" "service" {
  provider = databricks.workspace
  for_each = local.service_tags

  entity_type = "model-services"
  entity_name = each.value.service
  tag_key     = each.value.key
  tag_value   = each.value.value

  depends_on = [databricks_ai_gateway_model_service.this]
}

# databricks_grant (singular) manages only this principal's privileges on the service, so grants
# made outside this module (for example MANAGE for the platform team) are left alone.
resource "databricks_grant" "service" {
  provider = databricks.workspace
  for_each = local.service_grants

  model_service = each.value.service
  principal     = each.value.principal
  privileges    = ["EXECUTE"]

  depends_on = [databricks_ai_gateway_model_service.this]
}

# ---------------------------------------------------------------------------
# Principal lookups for per-user overrides (account-level IDs)
# ---------------------------------------------------------------------------

data "databricks_user" "override" {
  provider  = databricks.account
  for_each  = var.per_user_overrides.users
  user_name = each.key
}

data "databricks_group" "override" {
  provider     = databricks.account
  for_each     = var.per_user_overrides.groups
  display_name = each.key
}

data "databricks_service_principal" "override" {
  provider       = databricks.account
  for_each       = var.per_user_overrides.service_principals
  application_id = each.key
}

# The API stores overrides rounded to cents and returns them as "800.00", so send the same form
# (tostring(800) would show a diff on every plan).
locals {
  principal_overrides = concat(
    [for k, v in var.per_user_overrides.users : { principal_id = data.databricks_user.override[k].id, override_threshold = format("%.2f", v) }],
    [for k, v in var.per_user_overrides.groups : { principal_id = data.databricks_group.override[k].id, override_threshold = format("%.2f", v) }],
    [for k, v in var.per_user_overrides.service_principals : { principal_id = data.databricks_service_principal.override[k].id, override_threshold = format("%.2f", v) }],
  )
}

# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

resource "terraform_data" "budget_scope" {
  input = local.budget_scope
}

# Alert thresholds and actions (not overrides). When a threshold changes, the budgets API gives that
# alert a new ID and moves it to the end of the list, while the provider matches alerts by position,
# so the next update fails ("Alert time period cannot be updated"). With
# recreate_on_threshold_change = true, a change here recreates the budget instead. The new budget
# starts from $0, not the month-to-date spend, so use it at the start of a month. Override changes
# keep the alert's ID and position and always update in place. (The resource always exists because
# replace_triggered_by can't point at zero instances; with the option off its input is null.)
resource "terraform_data" "budget_alerts" {
  input = !var.recreate_on_threshold_change ? null : {
    warning_thresholds         = local.warning_thresholds
    monthly_limit_usd          = var.monthly_limit_usd == null ? null : tostring(var.monthly_limit_usd)
    per_user_monthly_limit_usd = var.per_user_monthly_limit_usd == null ? null : tostring(var.per_user_monthly_limit_usd)
    per_user_daily_limit_usd   = var.per_user_daily_limit_usd == null ? null : tostring(var.per_user_daily_limit_usd)
    alert_emails               = var.alert_emails
    email_on_block             = var.email_on_block
  }
}

resource "databricks_budget" "this" {
  provider = databricks.account

  display_name           = local.budget_name
  resource_type          = local.budget_scope.resource_type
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
      key = var.project_tag_key
      value {
        operator = "IN"
        values   = [var.project_id]
      }
    }
  }

  # Order matters: Terraform matches alert_configurations by position.
  # 1) Shared warnings (email only), ascending.
  dynamic "alert_configurations" {
    for_each = local.warning_thresholds
    content {
      time_period        = "MONTH"
      trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
      quantity_type      = "LIST_PRICE_DOLLARS_USD"
      quantity_threshold = alert_configurations.value
      scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED"

      dynamic "action_configurations" {
        for_each = var.alert_emails
        content {
          action_type = "EMAIL_NOTIFICATION"
          target      = action_configurations.value
        }
      }
    }
  }

  # 2) Project total: the highest shared threshold, the only shared one that can block.
  dynamic "alert_configurations" {
    for_each = var.monthly_limit_usd == null ? [] : [tostring(var.monthly_limit_usd)]
    content {
      time_period        = "MONTH"
      trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
      quantity_type      = "LIST_PRICE_DOLLARS_USD"
      quantity_threshold = alert_configurations.value
      scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED"

      dynamic "action_configurations" {
        for_each = local.block_actions
        content {
          action_type = action_configurations.value.action_type
          target      = action_configurations.value.target
        }
      }
    }
  }

  # 3) Per user inside the project, per calendar month, with optional overrides.
  dynamic "alert_configurations" {
    for_each = var.per_user_monthly_limit_usd == null ? [] : [tostring(var.per_user_monthly_limit_usd)]
    content {
      time_period        = "MONTH"
      trigger_type       = "CUMULATIVE_SPENDING_EXCEEDED"
      quantity_type      = "LIST_PRICE_DOLLARS_USD"
      quantity_threshold = alert_configurations.value
      scope_type         = "ALERT_CONFIGURATION_SCOPE_TYPE_PER_USER"

      dynamic "principal_overrides" {
        for_each = local.principal_overrides
        content {
          principal_id       = principal_overrides.value.principal_id
          override_threshold = principal_overrides.value.override_threshold
        }
      }

      action_configurations {
        action_type = "BLOCK_USAGE"
      }
    }
  }

  # 4) Per user inside the project, per UTC day.
  dynamic "alert_configurations" {
    for_each = var.per_user_daily_limit_usd == null ? [] : [tostring(var.per_user_daily_limit_usd)]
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

  lifecycle {
    # The API rejects in-place changes to filter, resource_type and include_external_spend, and
    # threshold changes reorder the alerts (see terraform_data.budget_alerts). Create the new budget
    # before deleting the old one so limits stay enforced during the swap.
    replace_triggered_by  = [terraform_data.budget_scope, terraform_data.budget_alerts]
    create_before_destroy = true

    precondition {
      condition     = var.monthly_limit_usd != null || var.per_user_monthly_limit_usd != null || var.per_user_daily_limit_usd != null
      error_message = "Set at least one of monthly_limit_usd, per_user_monthly_limit_usd or per_user_daily_limit_usd."
    }
    precondition {
      condition     = length(local.principal_overrides) == 0 || var.per_user_monthly_limit_usd != null
      error_message = "per_user_overrides needs per_user_monthly_limit_usd."
    }
    precondition {
      condition     = length(local.principal_overrides) <= 100
      error_message = "A budget allows at most 100 per-user overrides. Use group overrides instead of individual ones."
    }
  }

  depends_on = [databricks_entity_tag_assignment.service]
}

# ---------------------------------------------------------------------------
# Delegation: Budget Manager / Budget Viewer on this budget
# ---------------------------------------------------------------------------

resource "databricks_access_control_rule_set" "budget" {
  provider = databricks.account
  count    = local.manage_permissions ? 1 : 0

  name = "accounts/${var.account_id}/budgets/${databricks_budget.this.budget_configuration_id}/ruleSets/default"

  dynamic "grant_rules" {
    for_each = length(var.budget_managers) > 0 ? [1] : []
    content {
      principals = var.budget_managers
      role       = "roles/budget.manager"
    }
  }

  dynamic "grant_rules" {
    for_each = length(var.budget_viewers) > 0 ? [1] : []
    content {
      principals = var.budget_viewers
      role       = "roles/budget.viewer"
    }
  }

  lifecycle {
    precondition {
      condition     = var.account_id != null
      error_message = "account_id is required when budget_managers or budget_viewers is set."
    }
  }
}
