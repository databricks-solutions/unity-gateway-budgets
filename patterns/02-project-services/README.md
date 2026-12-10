# Pattern 2: Project budgets with per-project model services

**Recommended for project, team or cost-center budgets.** Each project gets its own Unity Gateway
model services, tagged with the project ID, and one budget scoped to that tag. The budget holds the
project total and, optionally, a limit for each person inside the project. Callers keep their own
identity, so spend is attributed to the real user or service principal.

This is the documented pattern for [budgets across many teams](https://docs.databricks.com/aws/en/ai-gateway/operate-budgets),
with a project in place of a team, packaged as a Terraform module plus checks.

```mermaid
flowchart LR
    U1["Project member<br/>(user or SP)"] -->|"calls prj-0421-claude-sonnet"| S1["Model service<br/>tags: project=0421, scope=projects"]
    U1 -->|"calls prj-0421-gpt"| S2["Model service<br/>tags: project=0421, scope=projects"]
    S1 --> P1["system.ai hosted model"]
    S2 --> P2["Model provider service<br/>(external provider, shared)"]
    S1 -. "matched by tag" .-> B["Budget ug-project-0421<br/>shared: $1,000/month (block)<br/>per user: $300/month (block)<br/>override: bob $800"]
    S2 -. "matched by tag" .-> B
    U2["Same person, own work"] -->|"calls claude-sonnet"| S3["Shared model service<br/>tag: scope=personal"]
    S3 -. "matched by tag" .-> BP["Budget ug-personal-tiers<br/>per-user tiers"]
```

## What it covers

| Requirement | How |
|---|---|
| A total per project | Shared threshold on the project budget, with Block |
| A limit per person inside the project | Per-user threshold (monthly and/or daily) on the same budget, with Block |
| Both limits on one request | Yes. Shared and per-user thresholds in one budget both apply to every request |
| Different limits for a few people | Per-user overrides on the project budget (users, groups or service principals; highest wins) |
| Personal limits don't apply inside a project | Personal tiers sit on a separate budget scoped to `scope=personal`, so project calls don't count against them |
| Know who spent what | The caller is always the real person or service principal |
| Only members can charge a project | Only the project group gets `EXECUTE` on the project's services |
| Project owners manage their own budget | Budget Manager role on the project's budget (API; non-admin Budget Managers can't use the Budgets UI) |
| Work on two projects at once | Yes. The project is chosen by service name, not by login or role |

Compared with [pattern 3 (RBAC roles)](../03-project-rbac-roles/README.md), this keeps the person's
identity, so per-user limits inside a project work today. The trade-off is more services
(projects × models), which is why the setup is automated.

## Prerequisites

- **Account admin** to create budgets (later changes can be delegated to Budget Managers).
- The **"External Model Spend in Budgets"** preview enabled in the account console if any service
  routes to an external provider. Without it, external spend isn't counted even when the budget
  includes external providers.
- Unity Catalog permissions for the identity that runs Terraform:
  - `USE CATALOG`, `USE SCHEMA` and `CREATE SERVICE` on the target schema (or ownership).
  - `EXECUTE` on every model provider service and `system.ai` model the routes point to. Model
    services run with the owner's privileges, and the creator becomes the owner.
- The project group is an **account-level** group, assigned to the workspace, with `USE CATALOG`
  and `USE SCHEMA` on the parent catalog and schema.
- Terraform ≥ 1.5 and the Databricks provider **≥ 1.143.0** (`databricks_budget` gained
  `include_external_spend` in 1.141.0 and the `DAY` period in 1.143.0).

## Tag scheme

Budgets match **model-service tags** only. Request tags (`Databricks-Ai-Gateway-Request-Tags`) don't
affect which budget spend counts toward, so keep them for reporting only.

| Services | Tags | Budget filter |
|---|---|---|
| Project services, e.g. `prj-0421-claude-sonnet` | `project=0421`, `scope=projects` | `project IN (0421)` |
| Shared personal services, e.g. `claude-sonnet` | `scope=personal` | `scope IN (personal)` |

Budgets are **additive**: a request counts toward every budget whose scope matches. Never give a
service both a project tag and `scope=personal`. If `project` is a governed tag, add each project ID
to its allowed values first (up to 500 values per governed tag; `ALTER GOVERNED TAG … SET VALUES`
replaces the whole list, so automation must append).

## Set it up with Terraform

```
terraform/
  modules/project-budget/     one project: services, tags, EXECUTE grants, budget, Budget Manager role
  examples/projects/          root module: central route catalog + projects + personal tiers + backstop
```

1. Define each approved route **once** in `model_routes` (destinations, fallbacks, rate limits).
   Projects choose aliases from it, never routing, so a central change (for example a new fallback)
   is made in one place and applied to every project.
2. Add projects to `projects`: group, models, project total, per-user limits, overrides, alert
   emails, Budget Managers and Viewers.
3. Optionally enable `personal` (tags the existing shared services `scope=personal` and creates the
   tier budget) and `backstop` (an account-wide alert budget).

```bash
cd terraform/examples/projects
cp terraform.tfvars.example terraform.tfvars   # edit; terraform.tfvars is gitignored
terraform init
terraform plan
terraform apply
terraform output project_services               # the names clients call
```

The worked example in `terraform.tfvars.example` gives project `0421` $1,000 a month, a $300 limit
for each member, $800 for Bob, an 80% warning email to the owner, and Budget Manager for the owner.

### Module inputs (summary)

| Input | Default | Notes |
|---|---|---|
| `project_id`, `project_group` | required | Tag value and the group that gets `EXECUTE` |
| `catalog`, `schema` | required | Where the project's services are created |
| `models` | required | Alias → route; services are named `prj-<id>-<alias>` (`service_name_prefix`) |
| `project_tag_key`, `service_tags` | `project`, `{scope = "projects"}` | |
| `monthly_limit_usd` | null | Project total (shared, Block) |
| `warning_percentages`, `alert_emails`, `email_on_block` | `[80]`, `[]`, `true` | Warnings are email-only shared thresholds |
| `per_user_monthly_limit_usd`, `per_user_daily_limit_usd` | null | Per-user Block thresholds; daily resets 00:00 UTC |
| `per_user_overrides` | `{}` | `users` / `groups` / `service_principals` → USD; applies to the monthly per-user limit |
| `workspace_ids`, `include_external_spend` | `[]`, `true` | Budget scope. Immutable: changing it **replaces** the budget |
| `budget_managers`, `budget_viewers`, `account_id` | `[]` | `users/<email>`, `groups/<name>`, `servicePrincipals/<app-id>` |

Outputs: `model_services` (alias → full name), `budget_id`, `budget_display_name`, `tags`.

Offline plan tests with mocked providers: `cd terraform/modules/project-budget && terraform init -backend=false && terraform test`.

### Without Terraform

The same steps work in the UI or CLI:

1. **Model services**: `databricks ai-gateway create-model-service schemas/<catalog>.<schema> prj-<id>-<model> --json @route.json`.
2. **Tags**: tag each service `project=<id>` and `scope=projects` (Catalog Explorer, or the entity tag
   assignments API with `entity_type = model-services`).
3. **Access**: grant the project group `EXECUTE` on each service.
4. **Budget**: account console **Usage > Budgets > Create budget** (or, in a workspace,
   **Unity Gateway > Govern > Budgets**). Choose resource type Unity Gateway, then workspaces, then the
   tag `project=<id>`, and select **Include external model providers**. Add the shared threshold
   with Block, optional warning thresholds, and per-user thresholds.
5. **Delegate**: grant Budget Manager on the budget to the project owner (`databricks account
   access-control` on `accounts/<account-id>/budgets/<budget-id>/ruleSets/default`, role
   `roles/budget.manager`). The rule set update replaces the whole `grant_rules` list.

## How clients pick a project

They call the project's model service by name: `"model": "<catalog>.<schema>.prj-0421-claude-sonnet"`.
For coding agents, put the project's service names in the agent's configuration in place of the
shared ones. Applications and service principals use the names directly. There's no re-login or role
switch.

## Verify

### Static checks

`checks/check_setup.py` is read-only. It reads services, tags and effective grants from the
workspace and budgets from the account, then reports:

| Code | Meaning |
|---|---|
| `UNBUDGETED` | A service tagged with a project matches no Unity Gateway budget |
| `OVERLAP` | A service matches several tag-filtered budgets (spend counts twice) |
| `EXTERNAL_MISSED` | An external route sits under a budget created without external spend |
| `NO_BLOCK` | A project budget only alerts |
| `BROAD_EXECUTE` | `account users` (or an inherited schema/catalog grant) can call a project service |
| `PROVIDER_BYPASS` | Someone outside the allow-list can call a provider service directly |
| `ORPHAN_BUDGET` | A project budget matches no scanned service |

```bash
pip install databricks-sdk
python checks/check_setup.py --profile <workspace-profile> --account-profile <account-profile> \
  --schema <catalog>.<projects-schema> --provider-schema <catalog>.<providers-schema> \
  --allow-provider-principal <platform-admins-group>
```

It exits 1 on any warning, so it can run as a scheduled job. Offline tests:
`pytest checks/test_check_setup.py`.

### Pilot tests

Use a test project with tiny limits (for example a $0.02 project total and a $0.01 per-user limit),
then run `checks/probe.py --profile <identity> --service <service> --calls 10` as each identity:

| # | Who | Calls | Expect |
|---|---|---|---|
| 1 | Member | Project service (hosted model) | 200 |
| 2 | Member | Project service (external model) | 200, and the spend shows in the project budget (confirms the external-spend preview) |
| 3 | Member A, over the per-user limit | Project service | Blocked; member B still gets 200 |
| 4 | Any member, after the project total | Project service | Blocked for everyone in the project |
| 5 | Member with a personal tier | Project service, then shared service | Project calls don't move the personal budget |
| 6 | Non-member | Project service | Denied |
| 7 | Member | The provider service directly | Denied |
| 8 | Member | A service with guardrails, rate limits or an inference table | 200 |

Budgets aren't hard caps: enforcement uses a near-real-time estimate, so a few calls may pass after a
limit, and calls already running finish.

A service principal used as a test identity needs the `workspace-access` entitlement in the workspace
(an account-level assignment alone doesn't give it), plus USE CATALOG / USE SCHEMA on the parents.

For test 7, call the provider service with the `Databricks-Model-Provider-Service:
<catalog>.<schema>.<provider-service>` header (for Claude on Bedrock:
`POST <workspace>/ai-gateway/anthropic/v1/messages`). Give the member USE SCHEMA on the provider
schema for the test, so the denial shows that the missing `EXECUTE` is what stops them.

## Monitor

`sql/monitoring.sql` has month-to-date usage per project and model, per person inside a project,
failed calls, untagged services that look like project services, direct calls to provider
services, and external-provider spend per project and person. For a budget's own status, use the
account console or the
[Get budget spend status API](https://docs.databricks.com/api/budgets/v1/get-budget-spend-status).
That API returns the **caller's own** spend against the per-user thresholds (and only a percentage
for the shared threshold); there is no parameter for another user. Developers can call it, or run
`ug usage --all` ([Unity Gateway CLI](https://docs.databricks.com/aws/en/ai-gateway/coding-agent-ug-cli))
to see every limit that applies to them. For another person's external-provider
spend, use `system.ai_gateway.external_model_spend` (query 6).

## Things to know

- **Scope is immutable.** A budget's workspaces, tag filter and "Include external model providers"
  can't be changed after creation. The module replaces the budget when any of them change. Get the
  tag scheme right before creating production budgets.
- **Only the highest shared threshold can block.** Lower shared thresholds alert. Per-user
  thresholds block per period (daily resets 00:00 UTC; monthly resets 00:00 UTC on the 1st).
- **Overrides** apply to per-user thresholds only, never lift the shared project total, and don't
  expire. Temporary increases need your own cleanup job.
- **Limits:** 4 shared thresholds per period, 100 per-user overrides per budget, 1,000 budgets per
  account ([docs](https://docs.databricks.com/aws/en/ai-gateway/budgets)). Plan one budget per
  project; ask your account team if you expect more than 1,000.
- **Custom model providers aren't priced**, so their spend doesn't count toward budgets
  ([cost observability](https://docs.databricks.com/aws/en/ai-gateway/cost-observability)). Gate
  them separately (restricted `EXECUTE`, per-user token rate limits).
- **Per-service settings repeat.** Guardrails, rate limits and inference tables set on model services
  must be set on each project's services (the route catalog does this). Settings on the shared
  provider services are set once.
- **Keep provider services closed.** Anyone with `EXECUTE` on a model provider service can call it
  directly and bypass every model-service budget. In testing, a member with `EXECUTE` on the provider
  got 200, and that spend didn't count toward the project budget; it showed in
  `external_model_spend` without a project tag. Put provider services in their own schema and
  grant `EXECUTE` only to the identity that owns the model services.
- **Genie and AI Functions.** Genie spend counts toward budgets without a tag filter (or a
  `databricks-product: genie` budget), not toward project budgets.
- **Override amounts are rounded to cents.** Thresholds keep fractions of a cent (0.005), but a
  per-user override of 0.015 is stored as 0.02 and returned as "0.02". The module sends overrides in
  that form; use whole cents.
- **Changes take a few minutes to apply.** In testing, a raised threshold applied after about
  3 minutes and a new group membership (for `EXECUTE` through the project group) after about 7.
  A direct `EXECUTE` grant to an existing group applied after about 25 seconds, and its revocation
  within a minute.
- **New workspaces need a few minutes.** Right after a workspace is created, Unity Gateway calls can
  return `404 METASTORE_DOES_NOT_EXIST` even though Unity Catalog works. It cleared after about
  10 minutes in testing.
- **Older CLI versions don't show `include_external_spend`** on `databricks account budgets get`.
  Read the budget through the API (or the account console) to confirm it.

### External providers (Amazon Bedrock)

Tested with Claude Haiku 4.5 on the Amazon Bedrock (`bedrock-runtime`) provider type, authenticated
with a Unity Catalog service credential.

- **Target API type.** For Claude, set `native_api_types = ["anthropic/v1/messages"]` on the provider
  service target and the route. Bedrock Converse and InvokeModel aren't managed API types: they only
  work as passthrough (`forward_unmanaged_paths`), which isn't tracked or counted toward budgets.
  Leave it off.
- **Use inference profile IDs as the target model** (for example
  `us.anthropic.claude-haiku-4-5-20251001-v1:0`). Spend is priced by the exact model ID; an ID
  without a price doesn't count toward budgets, so check the provider service's pricing in Catalog
  Explorer. Regional profiles are priced at the regional rate: the `us.` Haiku 4.5 profile was
  priced at $1.10 / $5.50 per million input / output tokens.
- **The IAM role** needs `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the
  inference profile and on the foundation model in every region the profile routes to, and must be
  self-assuming ([service credentials](https://docs.databricks.com/aws/en/connect/unity-catalog/cloud-services/service-credentials)).
  Validation failed for about 2 minutes after the trust policy was updated, then passed.
- **The provider service owner needs `ACCESS` on the service credential** for as long as the
  provider is in use. Callers need nothing on the credential.

### Terraform specifics

- `databricks_budget` matches `alert_configurations` by position. Don't reorder them in place; the
  module always emits warnings, project total, per-user monthly, per-user daily.
- **Changing a threshold amount reorders the alerts.** The API gives the changed alert a new ID and
  moves it to the end of the list. Because the provider matches alerts by position, the next plan
  shows changes to every alert and the apply fails with `Alert time period cannot be updated` (or
  similar). Changing an override doesn't do this, and neither does changing the last alert in the
  list. Recreating the budget clears the problem, but **a recreated budget starts from $0**, not the
  month-to-date spend. Until the API or the provider is fixed:
  - Give individual users or groups more (or less) through **overrides**; they update in place.
  - Change threshold amounts **at the start of a month** with `recreate_on_threshold_change = true`
    (`recreate_budgets_on_threshold_change` in the example). The module then recreates the budget,
    creating the new one before deleting the old, so limits stay enforced. Changing the setting
    itself also recreates the budget once.
  - If a threshold has to change mid-month with the setting off, the change itself applies, but
    later applies of that budget fail. Recreate it then and accept the reset
    (`terraform apply -replace='module.project["<project-id>"].databricks_budget.this'`), or wait and
    recreate it at the start of the next month.
- **Manage inference tables in the route** (`inference_table` on a `models` entry). The module owns
  the whole service config, so an inference table added outside Terraform is removed on the next
  apply.
- Service policies (guardrails attached in the UI) aren't in the model service schema. Check that an
  apply leaves them in place on your provider version.
- The model service is owned by the identity that creates it. Run Terraform as a service principal
  that keeps `EXECUTE` on the provider services.
- `databricks_access_control_rule_set` is authoritative: it overwrites the budget's rule set.

## Verification status

| Item | Status |
|---|---|
| Design (per-project services + per-project budget, per-user limits keep identity) | Confirmed by Unity Gateway engineering |
| Module and example: `terraform fmt`, `terraform validate` | Pass (Terraform 1.10, provider 1.145.0) |
| Module plan logic: `terraform test` with mocked providers (`modules/project-budget/tests/`) | Pass: names, tags, grants, alert order, overrides, daily period, preconditions |
| Live `terraform apply` of the example (one project, personal tiers) | Pass (AWS, provider 1.146.0, December 2026): 9 resources created; a second plan is clean except for override rounding (see Things to know) |
| `include_external_spend` and `time_period = "DAY"` in Terraform | Pass: the budget API reads back `include_external_spend: true` and the `DAY` threshold |
| Budget Manager via `databricks_access_control_rule_set` on a budget | Pass: the rule set reads back `roles/budget.manager` |
| Email and Block actions on the same threshold | Pass: the API accepts and stores both actions on the project-total threshold |
| `check_setup.py` against real resources | Pass: no `UNBUDGETED` or `OVERLAP` for the project and personal services. With `--provider-schema`, `PROVIDER_BYPASS` named the only principal with `EXECUTE` on the provider (its owner), and there was no `EXTERNAL_MISSED` |
| Pilot test 1 (member, hosted model) | Pass: 200 |
| Pilot test 2 (member, external model) | Pass (Amazon Bedrock, Claude Haiku 4.5 through the `us.` inference profile, Unity Catalog service credential): 200, and the spend appeared in the project budget within a minute. The member's own spend status ($0.0166683) matched `external_model_spend` exactly |
| Pilot test 3 (per-user block) | Pass: a member was blocked at the per-user limit (`403 PERMISSION_DENIED`, naming the budget and the limit) while another member still got 200 |
| Pilot test 4 (project total) | Pass: a member whose own limit was higher was blocked at the project total |
| Pilot test 5 (scopes don't overlap) | Pass for one identity: while blocked on the project service, the same user still got 200 on the shared (personal-tier) service |
| Pilot test 6 (non-member) | Pass: `403` "does not have permission to use model service", even with USE CATALOG / USE SCHEMA |
| Pilot test 7 (provider service directly) | Pass: `403 PERMISSION_DENIED` on the managed Anthropic path and on Converse, also with USE CATALOG / USE SCHEMA on the provider schema. Control: with `EXECUTE`, the member got 200, and that spend didn't count toward the project budget |
| Pilot test 8 (rate limits, inference table) | Pass: members get 200 from a project service with a per-user rate limit and an inference table. Guardrails not tested |
| Changing limits with Terraform | Override changes update in place. Changing a threshold amount breaks the next update, and a recreated budget starts from $0 (checked with the spend-status API); see Terraform specifics |
| External spend in system tables (`sql/monitoring.sql` query 6) | Pass: hourly rows appeared about 10 minutes after the hour. Calls through a project service carry its tags in `custom_tags.endpoint_tags`; direct provider calls have none |
| Spend-status API per user | Returns the caller's own spend only: an admin saw $0 while the member saw their $0.0166683 |
