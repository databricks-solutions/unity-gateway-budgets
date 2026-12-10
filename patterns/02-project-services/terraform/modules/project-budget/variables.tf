# ---------------------------------------------------------------------------
# Project identity
# ---------------------------------------------------------------------------

variable "project_id" {
  description = "Project identifier. Used as the project tag value on every model service and in default names. Keep it stable: changing it recreates the services and the budget."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_-]+$", var.project_id))
    error_message = "project_id may only contain letters, digits, '-' and '_'."
  }
}

variable "project_group" {
  description = "Account-level group whose members (users and service principals) may call the project's model services. Members get EXECUTE on each service. Grant USE CATALOG / USE SCHEMA on the parent catalog and schema separately."
  type        = string
}

variable "additional_principals" {
  description = "Optional extra principals (user emails, group names, service principal application IDs) that also get EXECUTE on the project's services."
  type        = list(string)
  default     = []
}

# ---------------------------------------------------------------------------
# Model services
# ---------------------------------------------------------------------------

variable "catalog" {
  description = "Catalog that holds the project's model services."
  type        = string
}

variable "schema" {
  description = "Schema that holds the project's model services. The identity running Terraform needs CREATE SERVICE (or ownership) on it, plus EXECUTE on every model provider service and system.ai model the routing points to."
  type        = string
}

variable "service_name_prefix" {
  description = "Prefix for model service names. Defaults to \"prj-<project_id>-\", giving names such as prj-0421-claude-sonnet."
  type        = string
  default     = null
}

variable "models" {
  description = <<-EOT
    Model services to create for this project, keyed by a short model alias (for example
    "claude-sonnet"). Each value is the routing for that model, usually taken from a central
    catalog of approved routes so that routing is defined once and reused by every project.
    Destination objects follow the databricks_ai_gateway_model_service schema.
  EOT

  type = map(object({
    comment = optional(string)
    destinations = list(object({
      name               = string
      destination_type   = string
      traffic_percentage = optional(number)
      pay_per_token_config = optional(object({
        model = string
      }))
      external_model_config = optional(object({
        model_provider_service = string
        target = object({
          model            = string
          native_api_types = optional(list(string))
        })
      }))
      provisioned_throughput_config = optional(object({
        model_serving_endpoint = string
      }))
    }))
    fallback_destinations = optional(list(object({
      name             = string
      destination_type = string
      pay_per_token_config = optional(object({
        model = string
      }))
      external_model_config = optional(object({
        model_provider_service = string
        target = object({
          model            = string
          native_api_types = optional(list(string))
        })
      }))
      provisioned_throughput_config = optional(object({
        model_serving_endpoint = string
      }))
    })), [])
    rate_limits = optional(list(object({
      key            = string
      renewal_period = string
      principal      = optional(string)
      requests       = optional(number)
      tokens         = optional(number)
    })), [])
    # Payload logging. Manage it here: the module owns the whole service config, so an inference
    # table added outside Terraform is removed on the next apply. Parent and prefix are immutable.
    inference_table = optional(object({
      parent            = string
      table_name_prefix = string
    }))
  }))

  validation {
    condition     = length(var.models) > 0
    error_message = "A project needs at least one model service."
  }
}

# ---------------------------------------------------------------------------
# Tags (these drive budget matching)
# ---------------------------------------------------------------------------

variable "project_tag_key" {
  description = "Tag key that carries the project ID on each model service. The project budget filters on <project_tag_key> = <project_id>. If the key is a governed tag, the project ID must be one of its allowed values."
  type        = string
  default     = "project"
}

variable "service_tags" {
  description = "Additional tags for every project model service. The default scope=projects tag keeps project services out of any personal-tier budget that filters on a different scope value."
  type        = map(string)
  default     = { scope = "projects" }
}

# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

variable "budget_display_name" {
  description = "Budget name in the account console. Defaults to \"ug-project-<project_id>\". Max 128 characters."
  type        = string
  default     = null
}

variable "workspace_ids" {
  description = "Workspace IDs the budget is limited to. Empty means all workspaces in the account. The budget scope cannot be changed in place: changing this (or the tag filter or include_external_spend) replaces the budget."
  type        = list(number)
  default     = []
}

variable "include_external_spend" {
  description = "Count spend on external model providers (for example Amazon Bedrock, Azure OpenAI, Vertex AI) in this budget. Also needs the account-level \"External Model Spend in Budgets\" preview. Immutable: changing it replaces the budget."
  type        = bool
  default     = true
}

variable "monthly_limit_usd" {
  description = "Project total per calendar month, in list-price USD. Creates a shared threshold with BLOCK_USAGE. Null means no project-wide block."
  type        = number
  default     = null

  validation {
    condition     = var.monthly_limit_usd == null || try(var.monthly_limit_usd > 0, false)
    error_message = "monthly_limit_usd must be greater than 0."
  }
}

variable "warning_percentages" {
  description = "Shared warning thresholds as a percentage of monthly_limit_usd (email only). At most 3, because a budget allows 4 shared thresholds per period and the block takes one."
  type        = list(number)
  default     = [80]

  validation {
    condition     = length(var.warning_percentages) <= 3 && alltrue([for p in var.warning_percentages : p > 0 && p < 100])
    error_message = "Use at most 3 warning percentages, each between 0 and 100 (exclusive)."
  }
}

variable "alert_emails" {
  description = "Email addresses notified at each warning threshold and, if email_on_block is true, when the project total blocks."
  type        = list(string)
  default     = []
}

variable "email_on_block" {
  description = "Also email alert_emails when the project-total threshold blocks."
  type        = bool
  default     = true
}

variable "per_user_monthly_limit_usd" {
  description = "Limit for each caller inside the project per calendar month (USD, BLOCK_USAGE). Null means no per-user monthly limit."
  type        = number
  default     = null
}

variable "per_user_daily_limit_usd" {
  description = "Limit for each caller inside the project per UTC day (USD, BLOCK_USAGE). Null means no per-user daily limit."
  type        = number
  default     = null
}

variable "recreate_on_threshold_change" {
  description = <<-EOT
    Recreate the budget when a threshold amount, warning percentage or alert email changes, instead
    of updating it in place. Works around an API behavior: an updated threshold gets a new alert ID
    and moves to the end of the list, which breaks the provider's positional matching on the next
    apply. The recreated budget starts from $0 rather than the month-to-date spend, so turn this on
    for changes made at the start of a month. Changing this setting itself also recreates the
    budget once. Override changes always update in place.
  EOT
  type        = bool
  default     = false
}

variable "per_user_overrides" {
  description = <<-EOT
    Per-principal exceptions to per_user_monthly_limit_usd, in USD. If a principal matches several
    overrides (for example two groups), the highest applies. Overrides have no expiry.
      users              = { "alice@example.com" = 500 }
      groups             = { "project-0421-leads" = 800 }
      service_principals = { "<application-id>" = 200 }
  EOT
  type = object({
    users              = optional(map(number), {})
    groups             = optional(map(number), {})
    service_principals = optional(map(number), {})
  })
  default = {}
}

# ---------------------------------------------------------------------------
# Delegation
# ---------------------------------------------------------------------------

variable "account_id" {
  description = "Databricks account ID. Needed only when budget_managers or budget_viewers is set."
  type        = string
  default     = null
}

variable "budget_managers" {
  description = "Principals given the Budget Manager role on this budget, so they can change thresholds and overrides without being account admins. Format: \"users/<email>\", \"groups/<name>\" or \"servicePrincipals/<application-id>\". Terraform manages this rule set authoritatively."
  type        = list(string)
  default     = []
}

variable "budget_viewers" {
  description = "Principals given the Budget Viewer role on this budget (same format as budget_managers)."
  type        = list(string)
  default     = []
}
