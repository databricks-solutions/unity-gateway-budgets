# Pattern 1: Tiered per-user budgets with governed elevation

Per-user AI spend tiers with a governed elevation workflow on Unity Gateway,
built on Unity Gateway per-group budget overrides.

A single Unity Gateway budget can carry a default per-user limit plus higher limits ("overrides")
for specific groups. If a user belongs to several override groups, the highest one applies.
This kit turns that into tiers: everyone shares one budgeted model endpoint, and "getting
more budget" means being added to the next override group, which raises that user's ceiling
on the same endpoint. A user who exhausts a tier is elevated through an approval, not simply
blocked.

Enforcement is the budget's native block (a hard 403 at the user's ceiling). Elevation is
add-only Unity Catalog account-group membership; the highest override a user holds wins, so
nothing is ever removed to enforce a limit. A separate, unbudgeted base endpoint granted to
everyone is the floor that keeps people working while a request is pending. Nothing sits in
the request path, so model calls are never slowed down.

Three tiers with escalating ceilings. Every elevation is user-initiated and steward-approved:
a user who hits their ceiling is notified in the app (with an optional Slack mirror), sees
their usage and a link, requests more budget, and a steward approves or denies. The user is
notified of the decision. The app has a user view and an approver view.

## How it works

| Layer | Mechanism | Owner |
|---|---|---|
| Effective ceiling | one Unity Gateway budget with a default limit plus per-group overrides; a 403 block fires at the user's ceiling | Unity Gateway (native) |
| Which tier you are in | UC account-group membership in the budget's override groups (highest applies) | Unity Catalog |
| Never fully cut off | a separate base endpoint (unbudgeted) granted to all users | Unity Catalog |
| Notify | on a block the user is notified in the app inbox (Slack mirror optional), with usage and a link | this kit |
| Elevation workflow | user requests in the app, a steward approves, the user is added to the next override group, and is notified of the decision | this kit |
| Self-healing | a scheduled reconcile job notifies over-budget users and clears stale state | this kit |

## Architecture

```mermaid
flowchart TB
    subgraph client["Caller (agent / app / user)"]
        C["Databricks OAuth identity only"]
    end

    subgraph gw["Unity Gateway"]
        direction TB
        B["ONE budget<br/>default $1, override $2 (power), override $4 (super)"]
        MS["common_tier_model_service<br/>(granted to ALL users)"]
        MSb["base_model_service<br/>(unbudgeted, ALL users, fallback)"]
    end

    subgraph uc["Unity Catalog (account)"]
        G2["group power_users -> $2"]
        G3["group super_users -> $4"]
        GS["group budget_stewards<br/>(approvers)"]
    end

    subgraph kit["Budget Elevation Kit"]
        APP["FastAPI app<br/>/events/budget-hit, approval console"]
        JOB["Reconcile job (backstop)"]
        T["Delta: user_tier, approvals, tier_audit, notifications"]
    end

    C -->|"mlflow/v1/chat/completions"| MS
    C -.->|"pending approval, still works"| MSb
    B -. blocks at the user's ceiling .-> MS
    G2 -. raises ceiling .-> B
    G3 -. raises ceiling .-> B

    APP -->|"add to next override group (account SCIM)"| G2 & G3
    APP -->|"steward check"| GS
    APP <--> T
    JOB -->|"backstop converge"| G2 & G3
    JOB <--> T
```

Key points:

- One endpoint, one budget. All users call `common_tier_model_service`; one budget scopes it
  with a default limit and per-group overrides.
- Add-only elevation. Elevation adds the user to the next override group; the highest override
  they hold is their ceiling, so nothing is removed to enforce.
- Account SCIM. Override groups are account groups (UC grants only recognize account-level
  principals), so membership is changed through the account API using a dedicated account
  service principal. Workspace SCIM is refused for account groups.

## Elevation flow (user-initiated, steward-approved)

```mermaid
flowchart TD
    start(["User calls the common endpoint"]) --> block{"Hit their ceiling?<br/>(native 403 block)"}
    block -- no --> ok["Call succeeds"]
    block -- yes --> hit["Client reports it (POST /api/events/budget-hit).<br/>Kit computes usage and notifies the user in the app<br/>(Slack optional) with a link. User falls back to the base model."]
    hit --> open["User opens the app (user view):<br/>spend vs ceiling, usage by model, notifications"]
    open --> req{"User clicks<br/>Request more budget"}
    req -- "at top tier" --> top["No higher tier. Stays until the budget resets."]
    req -- "request" --> pend["Approval request created (pending).<br/>Approver sees it in the approver view (optional Slack ping)."]
    pend --> dec{"Steward decision<br/>(approver view, SSO)"}
    dec -- "approve" --> grant["Add user to next override group.<br/>Ceiling raised (for example $1 to $2).<br/>Audit recorded. User notified."]
    dec -- "deny" --> deny["Ceiling unchanged. User notified."]
    grant --> done(["Retry succeeds at the new ceiling"])
```

There is no spend re-verification. The native block is the authoritative "you hit your
ceiling" event, and each higher tier is itself block-enforced, so approving only lets the
user reach the next capped ceiling.

## Two views (one app, role-aware)

The app decides the view on the client side from `/api/home` (`me.is_steward` is true for
members of the stewards group). Both are served from `app/static/index.html`, a single file with
no build step that follows the system light or dark theme:

- User view: month-to-date spend against the limit (a large figure and a meter with a labelled
  status: within limit, near limit at 80%, limit reached), tier and usage tiles, usage by model
  with each model's share of spend, a notification inbox, a Request more budget button, and the
  user's request history.
- Approver view (stewards only): the pending-request queue with each requester's month-to-date
  spend and top models, plus Approve and Deny (with an optional reason). Approvers also keep
  their own user view.

JSON APIs: `/api/home`, `/api/me`, `/api/usage`, `/api/notifications` (plus `/read`),
`/api/requests`, `/api/request-elevation`, `/api/approvals`, `/api/approvals/{id}`,
`/api/events/budget-hit`.

Page load is one call. `/api/home` runs its reads (group checks, the kit tables) in parallel and
includes usage only when it is already cached; otherwise the page fetches `/api/usage` after
rendering everything else, because the usage system table is the slowest read. Usage results are
cached for 2 minutes per user (the table trails real time by 20 minutes or more, so nothing is
lost), the approver queue reads all requesters' usage in one statement, and the app looks up its
account credentials and group IDs at start-up rather than on the first visit. The page refreshes
every 60 seconds while it is visible.
Identity on every call is the verified `X-Forwarded-Email` (a user's email, or a service
principal's application ID); request bodies never name a principal. A steward can't approve or
deny their own request, and the approver view shows no buttons for it. If two stewards decide
the same request at once, only the first decision takes effect; the second gets a 409.

Stewards are the **direct** members of the stewards group. Members of a nested group (for
example an IdP-synced group added inside it) are not recognised, so add people or service
principals to the stewards group itself. This fails closed: a nested member simply can't approve.

## Example deployment values

The kit is config-driven. The names below are examples; put your own in `config/tiers.yaml`
(gitignored) and `app.yaml`.

| Thing | Example value |
|---|---|
| Shared endpoint | `main.shared.common_tier_model_service` (Claude Opus 4.8, all users) |
| Base endpoint | `main.shared.base_model_service` (unbudgeted, all users, fallback) |
| Budget | `ai_tier_budget`: default $1, override $2 (`power_users`), $4 (`super_users`) |
| Override groups | `power_users` (tier-2), `super_users` (tier-3) |
| Approver group | `budget_stewards` |
| Kit Delta tables | `main.budget_override.{user_tier, approvals, tier_audit, notifications}` |
| App | `uag-budget-governance-common` (FastAPI, binds `$DATABRICKS_APP_PORT`) |
| Account SP for SCIM | a dedicated account service principal, group-manager on the override groups |
| Reconcile job | `uag-budget-reconcile-common` |
| SQL warehouse | a small serverless warehouse |
| Secret scope | `uag-budget` (holds the account SP client id and secret) |
| Spend basis (reconcile) | `usage_tokens` times a price map, per tier, month to date |

Account id, workspace host, app URL, warehouse id, and service-principal client ids are
deployment-specific. Set them in `app.yaml` and `config/tiers.yaml`; do not commit them.

## Components

| Path | What it is |
|---|---|
| `app/serve.py` | FastAPI: role-aware UI plus JSON APIs (me, usage, notifications, requests, approvals, budget-hit) |
| `app/static/index.html` | the single-page UI (user view and approver view), vanilla JS |
| `app/budget/config.py` | config loader (tiers, per-tier override group, thresholds, stewards group, spend source) |
| `app/budget/escalation.py` | state machine: record budget hit, request, steward decision, add override group |
| `app/budget/groups.py` | account-SCIM membership add plus steward and tier `is_member` checks |
| `app/budget/approvals.py` | Delta store: approvals, tier_audit, user_tier, notifications inbox |
| `app/budget/notify.py` | `Notifier`: in-app inbox (always) plus Slack (optional, degrades to logging) |
| `app/budget/verifier.py` | spend estimate for the reconcile backstop |
| `app/core/account.py` | builds the account-scoped `AccountClient` from scope credentials |
| `app/core/systables.py` | `system.ai_gateway.usage` reader: per-model usage and estimated cost |
| `app/core/auth.py` | verified caller identity (Databricks Apps `X-Forwarded-Email`) |
| `jobs/reconcile_tiers.py` | scheduled backstop (notify over-budget users once, clear stale state) |
| `config/tiers.yaml` | the single configuration surface (see `tiers.example.yaml`) |
| `demo/elevating_client.py` | client that reports a 403 block to the app (no auto-elevate) |
| `demo/breach_tier.py` | spends just past the caller's ceiling, to set up the demo |
| `demo/README.md` | end-to-end demo runbook |
| `sql/01_model_services_and_budget.sql` | model service, budget and override setup notes (account admin) |
| `sql/02_kit_tables.sql` | Delta table DDL |
| `sql/03_usage_by_model.sql` | the query behind the usage-by-model view |
| `tests/` | offline tests: escalation flow, parameterized SQL, group checks, API, reconcile |

## Prerequisites

- A Databricks workspace with Unity Gateway and Unity Catalog.
- **Account admin** to create budgets and account groups (and, for pattern 1, the account
  service principal that manages override-group membership).
- **Workspace admin** to assign groups and service principals to the workspace.
- A catalog or schema where you can create model services and grant on them.
- Python 3.10+ and the Databricks CLI (OAuth login: `databricks auth login`).

## Quick start

Use an account profile (`<acct-profile>`) and a workspace profile (`<profile>`), both OAuth.

**1. Account groups (account console or `databricks account groups create`).** Keep access and
spend limits in separate groups:

| Group | Purpose | Gets |
|---|---|---|
| `<users-group>` | Who may use the kit | Workspace assignment, model access, app access (steps 4 and 7) |
| `<tier-2-group>`, `<tier-3-group>` | Higher spend limits only | Nothing but a budget override. Not assigned to the workspace, no grants; approvals fill them |
| `<stewards-group>` | Who may approve | Membership only; the app checks it |

Because tier groups carry no grants, an approval can only raise a spend limit, never widen access.

**2. Model services and tag.** Create a budgeted shared service and an unbudgeted base service
in `<catalog>.<schema>`, then tag only the shared one (for example `budget_kit_scope=tiered`):

```bash
databricks api post "/api/2.1/unity-catalog/model-services?parent=schemas/<catalog>.<schema>&model_service_id=<shared-service>" \
  --json '{"config":{"routing":{"destinations":[{"name":"primary","destination_type":"DESTINATION_TYPE_PAY_PER_TOKEN_FOUNDATION_MODEL","traffic_percentage":100,"pay_per_token_config":{"model":"models/system.ai.<model>"}}]}}}' -p <profile>
databricks api post /api/2.1/unity-catalog/entity-tag-assignments -p <profile> \
  --json '{"entity_type":"model-services","entity_name":"<catalog>.<schema>.<shared-service>","tag_key":"<tag-key>","tag_value":"<tag-value>"}'
```

Pick a tag no other budget filters on, and check that the new service has no tags that an
existing budget already matches.

**3. Budget (account level).** Unity Gateway budget filtered on the workspace and the tag:
a per-user alert with `BLOCK_USAGE` at the tier-1 amount, and `principal_overrides` for the
tier groups (their account group IDs). A `BLOCK_USAGE` action must not have a `target`.

**4. User access.** Assign `<users-group>` to the workspace with the **User** permission and the
**Consumer access** entitlement (`workspace-consume`). Grant it `USE CATALOG`, `USE SCHEMA` and
`EXECUTE` on both services. Onboarding a user is then a single step: add them to `<users-group>`.

**5. Account service principal for group membership.** Create an account SP, give it the
**Group manager** role on the tier groups only (not account admin), create an OAuth secret,
and store `account_sp_client_id` and `account_sp_client_secret` in a workspace secret scope.

**6. Tables.** Run `sql/02_kit_tables.sql` with `{{catalog}}` and `{{schema}}` filled in.

**7. App.** Create the app with a SQL warehouse resource (`CAN_USE`), then grant the app's
service principal:

| On | Privileges |
|---|---|
| `<catalog>` / `<catalog>.<schema>` | `USE CATALOG` / `USE SCHEMA` |
| The four kit tables | `SELECT`, `MODIFY` |
| `system` / `system.ai_gateway` / `system.ai_gateway.usage` | `USE CATALOG` / `USE SCHEMA` / `SELECT` |
| The secret scope | `READ` |

Give `<users-group>` `CAN_USE` on the app. Fill in `config/tiers.yaml` (from
`config/tiers.example.yaml`) and the placeholders in `app.yaml`, then upload and deploy:

```bash
databricks workspace import-dir <local-dir> <workspace-path> --overwrite -p <profile>
databricks apps deploy <app-name> --source-code-path <workspace-path> -p <profile>
```

`config/tiers.yaml` is gitignored, and `databricks sync` skips gitignored files, so upload
with `import-dir` (or the deployed app has no config).

**8. Reconcile job (optional).** A serverless `spark_python_task` running
`jobs/reconcile_tiers.py` with `--warehouse-id`, `--config`, `--account-id`,
`--account-secret-scope` and `--account-host`. Create it paused for demos.

Then follow the end-to-end walkthrough in [demo/README.md](demo/README.md).

## Tests

```bash
cd patterns/01-tiered-elevation
pip install -r requirements.txt pytest httpx
TIERS_CONFIG=config/tiers.example.yaml python -m pytest -q tests
```

## Configuration (`config/tiers.yaml`)

```yaml
catalog: main
schema:  budget_override
spend:
  source: usage_tokens
  price_map: { "*opus*": { input: 5.00, output: 25.00 } }   # list price, USD per 1M tokens (see the example config)
stewards_group: budget_stewards
tiers:
  - { name: tier-1, group: "",           service: ...common_tier_model_service, threshold_usd: 1, escalation: approval, notify: steward }
  - { name: tier-2, group: power_users,  service: ...common_tier_model_service, threshold_usd: 2, escalation: approval, notify: steward }
  - { name: tier-3, group: super_users,  service: ...common_tier_model_service, threshold_usd: 4, escalation: none,     notify: steward }
```

Keep `threshold_usd` in sync with the budget's default and override amounts so the kit's
detection matches the native block.

## Notes learned building this on a live workspace

- Per-group budget overrides let one budget carry a default plus higher per-group limits
  (highest applies). That is what lets one endpoint and one budget serve tiers, and it is the
  documented fix to Unity Gateway's earlier "uniform per-user only" limitation.
- The native budget block works and returns a clean 403 that names the budget, which makes it
  a good real-time elevation trigger (the client catches the 403).
- `external_model_spend` covers external (BYOK) providers only. Databricks-hosted pay-per-token
  foundation models are not in it, so there is no per-user USD system table for those. The only
  per-user signal is token counts in `system.ai_gateway.usage`, multiplied by a price map.
- Budgets count spend at list price, so the price map uses list prices: the DBU per 1M tokens
  from the [pricing page](https://www.databricks.com/product/pricing/proprietary-foundation-model-serving)
  times your list price per DBU ($0.07 in the base region; look up your SKU in
  `system.billing.list_prices`), plus 10% for regional (in-geo) processing on most models.
  This feeds only the reconcile backstop and the usage view; the 403 trigger needs no spend math.
- Tier groups are account groups, so membership is managed through the account SCIM API with a
  dedicated account service principal. Workspace SCIM is refused for account groups.
- On Databricks Apps, bind the port to `$DATABRICKS_APP_PORT` (substituted at runtime), not a
  fixed number. A mismatch gives a persistent 502 even while the process is healthy.
- HTML form fields need FastAPI `Form(...)` (and `python-multipart`). Read as plain params they
  arrive empty and silently deny every approval.
- Notifications are in-app by default; Slack is an optional, admin-gated mirror. The `Notifier`
  always writes the in-app inbox and posts to Slack only when a bot token and channels are set,
  otherwise it logs. Enabling Slack needs admin action (a Slack app or bot token, or a Workflow
  Builder webhook trigger). The managed `system.ai.slack` MCP is read-only, so it cannot send.

## Operate

- Run the demo: see `demo/README.md`.
- Approve or deny: open the app root (SSO), pending requests, review, Approve or Deny (stewards
  only, and never their own request).
- Audit trail: `SELECT * FROM main.budget_override.tier_audit ORDER BY changed_at DESC`.
- Change thresholds: update the budget's default and override amounts and the `threshold_usd`
  values in `config/tiers.yaml`, then redeploy.
- Pause or resume automation: pause or unpause the reconcile job schedule.
