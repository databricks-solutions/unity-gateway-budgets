# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

variable "workspace_host" {
  description = "Workspace URL, for example https://<workspace>.cloud.databricks.com."
  type        = string
}

variable "workspace_profile" {
  description = "Optional ~/.databrickscfg profile for the workspace."
  type        = string
  default     = null
}

variable "account_host" {
  description = "Account console host: https://accounts.cloud.databricks.com (AWS), https://accounts.azuredatabricks.net (Azure) or https://accounts.gcp.databricks.com (GCP)."
  type        = string
}

variable "account_id" {
  description = "Databricks account ID."
  type        = string
}

variable "account_profile" {
  description = "Optional ~/.databrickscfg profile for the account console."
  type        = string
  default     = null
}

# ---------------------------------------------------------------------------
# Where project services live and how budgets are scoped
# ---------------------------------------------------------------------------

variable "catalog" {
  description = "Catalog for project model services."
  type        = string
}

variable "schema" {
  description = "Schema for project model services."
  type        = string
}

variable "workspace_ids" {
  description = "Workspace IDs every budget is limited to. Empty means all workspaces."
  type        = list(number)
  default     = []
}

variable "include_external_spend" {
  description = "Count external-provider spend in every budget. Needs the \"External Model Spend in Budgets\" account preview. Immutable per budget."
  type        = bool
  default     = true
}

variable "recreate_budgets_on_threshold_change" {
  description = "Recreate a budget when a threshold amount changes instead of updating it in place (see the project-budget module). The new budget starts from $0 month-to-date, so set this for changes made at the start of a month. Changing this setting itself recreates the budgets once."
  type        = bool
  default     = false
}

# ---------------------------------------------------------------------------
# Central catalog of approved model routes
# ---------------------------------------------------------------------------

variable "model_routes" {
  description = "Approved routes, keyed by model alias. Each value has the shape of one entry of the project-budget module's `models` input. Projects pick aliases from here, so routing is defined once."
  type        = any
}

# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

variable "projects" {
  description = "Projects keyed by project ID."
  type = map(object({
    group                      = string
    models                     = list(string)
    monthly_limit_usd          = optional(number)
    warning_percentages        = optional(list(number), [80])
    per_user_monthly_limit_usd = optional(number)
    per_user_daily_limit_usd   = optional(number)
    per_user_overrides = optional(object({
      users              = optional(map(number), {})
      groups             = optional(map(number), {})
      service_principals = optional(map(number), {})
    }), {})
    alert_emails    = optional(list(string), [])
    budget_managers = optional(list(string), [])
    budget_viewers  = optional(list(string), [])
  }))
  default = {}
}

# ---------------------------------------------------------------------------
# Personal tiers (optional) and account-wide backstop (optional)
# ---------------------------------------------------------------------------

variable "personal" {
  description = <<-EOT
    Optional personal-tier budget. `services` are the existing shared ("personal") model services
    (full names); they get the tag scope=personal and the budget filters on it, so project services
    (scope=projects) never count against personal tiers. `tier_groups` maps an account group to its
    monthly per-user limit; the highest applies.
  EOT
  type = object({
    services               = list(string)
    base_monthly_limit_usd = number
    daily_limit_usd        = optional(number)
    tier_groups            = optional(map(number), {})
    budget_managers        = optional(list(string), [])
  })
  default = null
}

variable "backstop" {
  description = "Optional account-wide Unity Gateway budget with no workspace or tag filter. Counts all Unity Gateway spend, including Genie, so set it well above the sum of the other budgets. Email only."
  type = object({
    monthly_usd  = number
    alert_emails = list(string)
  })
  default = null
}
