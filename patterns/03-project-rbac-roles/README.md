# Pattern 3: Project budgets with RBAC roles

> **Fallback pattern.** Prefer [pattern 2 (per-project model services)](../02-project-services/README.md):
> it keeps each caller's identity, so you can limit each person inside a project. Use roles when you
> can't create services per project, and a shared project pool is enough.

## The problem

Unity Gateway budgets are per user by default. A user's month-to-date spend follows them
everywhere, and putting them in a higher override group only raises their personal ceiling. It
does not give them a new allowance. So you can't say "this spend belongs to Project A and comes
out of Project A's budget."

## The idea

Make each project a **role**. In Databricks RBAC a role is backed by an account group. A user
assumes the role for a session, and while they hold it they act **as the role**: the role's
permissions replace their own.

Unity Gateway treats the assumed role as the caller:

- The budget applies the **role's** threshold, not the user's.
- Spend under the role counts toward the **role's** total, and **everyone** who assumes the role
  draws from that same pool.
- The same person can have several separate allowances: their own, Project A's, and Project B's.
  Which one applies depends only on the role they assume.

## How it works

| Piece | What it is |
|---|---|
| Project role | An **account group** per project, for example `project_alpha` |
| Who can use it | Users and service principals given the **Assume** permission on the group. They should **not** be members of it (see the rules below) |
| Access | The group is granted `USE CATALOG`, `USE SCHEMA` and `EXECUTE` on the model service |
| Project budget | A Unity Gateway budget scoped by a model-service tag, with a **per-user override for the project group** set to the project's monthly allowance |
| Personal budget | The budget's per-user default threshold. It applies whenever someone calls **without** a role |
| Enforcement | The budget's native block. When the project's pool is used up, every caller in that role gets HTTP 403 `Budget "<name>" has reached its limit of $<project amount>` |

## Setup

1. **Enable RBAC:** an account admin turns on the RBAC preview, then a workspace admin turns it on
   for the workspace.
2. **Create the project role:** create an account group per project and assign it to the workspace.
3. **Let people assume it:** on the group's Permissions page, grant **Assume**
   (`roles/group.assumer`) to the project's users, an existing team group, or service principals.
4. **Grant model access to the role:** on the catalog, schema and model service, grant
   `USE CATALOG`, `USE SCHEMA` and `EXECUTE` to the project group.
5. **Tag the model service:** for example `budget_scope=projects`. Budget filters match
   **model-service tags**; request tags don't count.
6. **Create the budget:** resource type Unity Gateway, filtered on that tag:
   - Per-user default: the personal allowance outside any project (it can be `$0`).
   - Per-user override per project group: the project's monthly allowance, with Block on.
   - Optional shared threshold: a ceiling across all projects.

## How users call it

- **CLI or SDK (as the user):** run `databricks auth login --host <workspace> -p <profile>`, pick
  the role in the browser, then use that profile's token as normal. The token carries the group in
  its `ag` claim.
- **Service principal (M2M):** add `assume_group=<group-id>` to the workspace token request:
  `POST <workspace>/oidc/v1/token` with `grant_type=client_credentials`, `scope=all-apis` and
  `assume_group=<group-id>` (the numeric group ID). This works only for workspace-level tokens.
  The service principal needs to be assigned to the workspace with an entitlement such as
  **Consumer access**. After a new Assume grant, allow a few minutes: until it applies, the token
  is issued without the `ag` claim and the call is made as the service principal itself.
- **Gateway call:** unchanged, for example
  `POST <workspace>/ai-gateway/mlflow/v1/chat/completions` with `"model": "<catalog>.<schema>.<model-service>"`.

## Tracking spend

| Question | Where to look |
|---|---|
| Project spend | `system.ai_gateway.usage`: `requester = '<project group>'` and `requester_type = 'USER_GROUP'` |
| Who spent it | `system.access.audit`: events with `service_name = 'ai-gateway'` and `action_name = 'queryModel'`. `identity_metadata.run_by` is the actual person, `identity_metadata.run_as` the role |
| Live view of calls | The unified trace table (`<catalog>.<schema>.unity_gateway_otel_spans`): `attributes:['enduser.id']` is the role, `attributes:['databricks.request_id']` the request. Beta: an account admin turns on the **Enhanced Unity Gateway** preview, a metastore admin picks the catalog and schema under **Configure tracing**, and only the table owner can read it until access is granted ([docs](https://docs.databricks.com/aws/en/ai-gateway/unified-trace-table)) |
| Live budget status | Account console, Budgets, the budget, **Per user spend** tab. The project group shows up as a "user" |

The usage table and the trace table record **only the role**. The person is on the audit log's
`queryModel` event, which carries the **same `request_id`** as the usage row and the trace span.
Join usage to audit on `request_id` for an exact per-person breakdown of a project's spend:
[sql/monitoring.sql](sql/monitoring.sql), query 7. This works the same for people and for
service principals that assume the role (`run_by` is then the service principal's application ID).
Traces arrive in near real time; the audit log from about 15 minutes to over an hour later, and not
always in order; usage from about 20 minutes to a few hours later.

> **Observed, not yet documented.** The `ai-gateway` / `queryModel` audit event isn't in the public
> [audit log reference](https://docs.databricks.com/aws/en/admin/account-settings/audit-logs) yet
> (only Insights and routing actions are listed under `ai-gateway`). Its name, fields or the shared
> `request_id` may change, so check query 7 still matches your usage rows before relying on it for
> chargeback. Rows labelled `<no audit match>` are the signal that something changed.

## Rules and caveats

- **Assume, don't join.** If a user is a **member** of the project group, the project's override
  becomes their personal ceiling as well (the highest override applies), and their own spend no
  longer stays separate from the project's. Give project users Assume through a separate group,
  not membership.
- **One role per session.** A user picks the project at login. Moving to another project means a
  different profile or token.
- **Access goes only through the role.** While a user holds a role they lose their own
  permissions, and someone with no direct grant can reach the service only through the role.
- **Grants take a few minutes to apply.** A new grant to a role can return 404 "does not exist"
  until it propagates.
- **Budgets are near-real-time, not hard caps.** A small overspend can get through, and requests
  already running are not stopped.
- **Limits:** a budget can have at most 100 per-user overrides, so about 100 projects per budget;
  spread more projects over several budgets (for example one per business unit). An account can
  have at most 1,000 budgets ([docs](https://docs.databricks.com/aws/en/ai-gateway/budgets)).
- **No per-user limit inside a project.** The role replaces the person's identity, so every caller in
  a project draws from one pool and a per-user threshold applies to the role as a whole. If you need
  a limit per person inside a project, use [pattern 2](../02-project-services/README.md).
- **Budget alert emails** were not observed to fire for a role in testing. Verify alerting before
  relying on it.
- **Check each model service with a role first.** In testing, a model service with a guardrail
  policy, rate limits and an inference table rejected role callers with `400 Invoker principal
  not found: <group>`, while a plain routing-only service worked. Make a test call as a role on
  every service before rolling it out.

## Validated behaviour

| Caller | Role assumed | Result |
|---|---|---|
| User (not a member of either project group) | none | 403 at the `$0` personal default |
| Same user | Project A (override `$0.01`, exhausted) | 403 at `$0.01` |
| Same user | Project B (override `$2`) | 200 |
| Service principal with no spend of its own | Project A | **403 at `$0.01`**: the pool is shared with everyone in the role |
| Same service principal | Project B | 200 |
