# Unity Gateway budgets: patterns for governing AI spend

Reusable patterns, Terraform and tooling for controlling AI spend with
[Unity Gateway budgets](https://docs.databricks.com/aws/en/ai-gateway/budgets) (formerly Unity AI
Gateway). Every pattern relies on the gateway's native budget enforcement: a request over a limit is
blocked by the gateway itself, and nothing sits in the request path.

| Pattern | Use it for | What you deploy |
|---|---|---|
| [1. Tiered per-user budgets with governed elevation](patterns/01-tiered-elevation/README.md) | Personal limits (for example Base / Pro / Max), with a request-and-approve flow to move up a tier | A Databricks App, a reconcile job and Delta tables |
| [2. Project budgets with per-project model services](patterns/02-project-services/README.md) **(recommended for projects)** | A total per project, team or cost center, plus a limit per person inside it | A Terraform module and read-only checks |
| [3. Project budgets with RBAC roles](patterns/03-project-rbac-roles/README.md) (fallback) | A shared pool per project when you can't create services per project | Configuration only |

## Which pattern do I need?

| You want to... | Use |
|---|---|
| Cap each person's spend, with an approval flow to raise it | Pattern 1 |
| Give each project one total that its members draw from | Pattern 2 |
| Also limit each person *inside* a project | Pattern 2 (pattern 3 can't: the role replaces the person's identity) |
| Keep someone's personal spend separate from their project spend | Pattern 2, with personal and project services tagged differently |
| Let a person work on two projects at the same time | Pattern 2 (pattern 3 allows one role per session) |
| Avoid creating services per project | Pattern 3 |
| Personal tiers *and* project budgets | Pattern 1 (or the personal budget in pattern 2's example) for shared services, plus pattern 2 for project services |

## How Unity Gateway budgets work

The patterns build on these rules. Check the [budgets documentation](https://docs.databricks.com/aws/en/ai-gateway/budgets)
for the current state.

- **Scope.** A budget with resource type Unity Gateway is scoped by workspaces and by **model-service
  tags**. Request tags (`Databricks-Ai-Gateway-Request-Tags`) don't affect which budget a request
  counts toward. A budget with no filter counts everything, including Genie.
- **Budgets are additive.** A request counts toward every budget whose scope matches, and each
  budget enforces its own thresholds. Keep scopes that shouldn't overlap on different tags.
- **Thresholds.** Up to 4 shared thresholds per period; only the highest shared threshold can block,
  the others alert. Per-user thresholds apply to each caller and can be daily (reset 00:00 UTC)
  and/or monthly (reset 00:00 UTC on the 1st). Shared and per-user thresholds in one budget both
  apply to every request.
- **Overrides.** Per-user thresholds can be overridden for users, groups or service principals; if
  several apply, the highest wins. Overrides don't expire and never lift a shared threshold. Up to
  100 per budget.
- **External providers.** Spend on external model providers counts only if the budget was created
  with "Include external model providers" **and** an account admin enabled the "External Model Spend
  in Budgets" preview. Custom providers have no list price, so their spend doesn't count
  ([cost observability](https://docs.databricks.com/aws/en/ai-gateway/cost-observability)).
- **Not a hard cap.** Enforcement uses a near-real-time cost estimate, so a small overspend is
  possible and requests already running finish.
- **Scope is immutable.** Workspaces, tags and the external-providers option can't be changed after a
  budget is created.
- **Delegation.** Budget Manager and Budget Viewer can be granted per budget
  ([budget permissions](https://docs.databricks.com/aws/en/admin/account-settings/budget-permissions)).
  Budget Managers who aren't account admins use the Budget API.
- **Limits.** 1,000 budgets per account.
- **At scale.** See [Manage Unity Gateway budgets at scale](https://docs.databricks.com/aws/en/ai-gateway/operate-budgets).

## Repository layout

```
patterns/
  01-tiered-elevation/     Databricks App + reconcile job for tiered per-user budgets
  02-project-services/     Terraform module, example, checks and monitoring SQL
  03-project-rbac-roles/   Setup guide and monitoring SQL for role-based project budgets
```

## Requirements

- A Databricks account with Unity Catalog and Unity Gateway.
- **Account admin** to create budgets and account groups.
- Python 3.10+ and the [Databricks CLI](https://docs.databricks.com/aws/en/dev-tools/cli/) for the
  scripts; Terraform ≥ 1.5 with the Databricks provider ≥ 1.143.0 for pattern 2.

## Tests

```bash
python -m venv .venv && .venv/bin/pip install databricks-sdk pyyaml pytest fastapi httpx
(cd patterns/01-tiered-elevation && TIERS_CONFIG=config/tiers.example.yaml ../../.venv/bin/python -m pytest -q tests)
(cd patterns/02-project-services/checks && ../../../.venv/bin/python -m pytest -q)
(cd patterns/02-project-services/terraform/examples/projects && terraform init -backend=false && terraform validate)
(cd patterns/02-project-services/terraform/modules/project-budget && terraform init -backend=false && terraform test)
```

## Authors

Karthik Subbarao and Javier Poveda Panter, Databricks.

## License and disclaimer

© 2026 Databricks, Inc. All rights reserved. Use is subject to the [Databricks License](LICENSE.md).
See [NOTICE.md](NOTICE.md) for third-party components and support.

- This code is provided to help you get started and may not be production-ready. It comes with no
  warranty or support. Use it at your own risk, and test it in a non-production account first.
- This repository contains AI-generated elements.
