# Offline plan tests with mocked providers (no workspace or account needed):
#   cd terraform/modules/project-budget && terraform init -backend=false && terraform test

mock_provider "databricks" {
  alias = "workspace"
}

mock_provider "databricks" {
  alias = "account"

  mock_data "databricks_user" {
    defaults = { id = "1001" }
  }
  mock_data "databricks_group" {
    defaults = { id = "2002" }
  }
  mock_data "databricks_service_principal" {
    defaults = { id = "3003" }
  }
}

variables {
  project_id    = "0421"
  project_group = "project-0421-members"
  catalog       = "main"
  schema        = "ai_projects"
  models = {
    "claude-sonnet" = {
      destinations = [{
        name                 = "primary"
        destination_type     = "DESTINATION_TYPE_PAY_PER_TOKEN_FOUNDATION_MODEL"
        pay_per_token_config = { model = "models/system.ai.example-model" }
      }]
    }
    "gpt" = {
      destinations = [{
        name             = "primary"
        destination_type = "DESTINATION_TYPE_EXTERNAL_FOUNDATION_MODEL"
        external_model_config = {
          model_provider_service = "model-provider-services/main.providers.openai"
          target                 = { model = "example-provider-model" }
        }
      }]
      fallback_destinations = [{
        name                 = "fallback"
        destination_type     = "DESTINATION_TYPE_PAY_PER_TOKEN_FOUNDATION_MODEL"
        pay_per_token_config = { model = "models/system.ai.example-model" }
      }]
    }
  }
  monthly_limit_usd          = 1000
  warning_percentages        = [90, 50, 80]
  alert_emails               = ["owner@example.com"]
  per_user_monthly_limit_usd = 300
  per_user_daily_limit_usd   = 25
  per_user_overrides         = { users = { "bob@example.com" = 800 } }
  account_id                 = "00000000-0000-0000-0000-000000000000"
  budget_managers            = ["users/owner@example.com"]
}

run "full_project" {
  command = plan

  providers = {
    databricks.workspace = databricks.workspace
    databricks.account   = databricks.account
  }

  assert {
    condition     = output.model_services == { "claude-sonnet" = "main.ai_projects.prj-0421-claude-sonnet", "gpt" = "main.ai_projects.prj-0421-gpt" }
    error_message = "Service names should be <catalog>.<schema>.prj-<id>-<alias>."
  }

  assert {
    condition     = length(databricks_entity_tag_assignment.service) == 4
    error_message = "Each of the 2 services should get 2 tags (project, scope)."
  }

  assert {
    condition     = databricks_entity_tag_assignment.service["gpt/project"].tag_value == "0421"
    error_message = "The project tag should carry the project ID."
  }

  assert {
    condition     = length(databricks_grant.service) == 2 && alltrue([for g in databricks_grant.service : g.principal == "project-0421-members" && g.privileges == toset(["EXECUTE"])])
    error_message = "The project group should get EXECUTE on each service."
  }

  assert {
    condition     = [for a in databricks_budget.this.alert_configurations : a.quantity_threshold] == ["500", "800", "900", "1000", "300", "25"]
    error_message = "Alerts should be: warnings ascending, project total, per-user monthly, per-user daily."
  }

  assert {
    condition     = [for a in databricks_budget.this.alert_configurations : a.scope_type] == ["ALERT_CONFIGURATION_SCOPE_TYPE_SHARED", "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED", "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED", "ALERT_CONFIGURATION_SCOPE_TYPE_SHARED", "ALERT_CONFIGURATION_SCOPE_TYPE_PER_USER", "ALERT_CONFIGURATION_SCOPE_TYPE_PER_USER"]
    error_message = "Scope types are in the wrong order."
  }

  assert {
    condition     = databricks_budget.this.alert_configurations[5].time_period == "DAY"
    error_message = "The per-user daily limit should use time_period DAY."
  }

  assert {
    condition     = [for o in databricks_budget.this.alert_configurations[4].principal_overrides : o.override_threshold] == ["800.00"]
    error_message = "Bob's override should sit on the per-user monthly alert."
  }

  assert {
    condition     = databricks_budget.this.include_external_spend == true && databricks_budget.this.resource_type == "BUDGET_RESOURCE_TYPE_UNITY_AI_GATEWAY"
    error_message = "The budget should be a Unity Gateway budget that includes external spend."
  }

  assert {
    condition     = length(databricks_access_control_rule_set.budget) == 1
    error_message = "Budget Manager rule set should be created when budget_managers is set."
  }
}

run "no_limits_fails" {
  command = plan

  providers = {
    databricks.workspace = databricks.workspace
    databricks.account   = databricks.account
  }

  variables {
    monthly_limit_usd          = null
    per_user_monthly_limit_usd = null
    per_user_daily_limit_usd   = null
    per_user_overrides         = {}
  }

  expect_failures = [databricks_budget.this]
}

run "warnings_need_emails" {
  command = plan

  providers = {
    databricks.workspace = databricks.workspace
    databricks.account   = databricks.account
  }

  variables {
    alert_emails             = []
    per_user_daily_limit_usd = null
    per_user_overrides       = {}
    budget_managers          = []
  }

  assert {
    condition     = [for a in databricks_budget.this.alert_configurations : a.quantity_threshold] == ["1000", "300"]
    error_message = "Without alert emails there should be no warning thresholds."
  }

  assert {
    condition     = length(databricks_access_control_rule_set.budget) == 0
    error_message = "No rule set without managers or viewers."
  }
}
