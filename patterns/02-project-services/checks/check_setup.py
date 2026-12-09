"""Read-only checks for the project-services budget pattern.

Finds the gaps that let spend escape a project budget or count against the wrong one:

  UNBUDGETED        a service tagged with a project has no Unity Gateway budget that matches it
  OVERLAP           a service matches more than one tag-filtered budget (budgets are additive)
  EXTERNAL_MISSED   a service routes to an external provider, but a matching budget was created
                    without include_external_spend
  NO_BLOCK          a matching project budget has no BLOCK_USAGE threshold (alerts only)
  BROAD_EXECUTE     a project service is callable by a broad group, or EXECUTE is inherited from
                    the schema or catalog
  PROVIDER_BYPASS   a principal outside the allowed list can call a model provider service
                    directly, bypassing every model-service budget
  ORPHAN_BUDGET     a project budget matches no service in the scanned schemas

Nothing is changed. Needs a workspace profile (to read services, tags and grants) and an account
profile (to read budgets).

  python check_setup.py --profile <ws> --account-profile <acct> \
      --schema <catalog>.<schema> [--schema ...] \
      [--provider-schema <catalog>.<schema> ...] [--allow-provider-principal <name> ...]

Exit code 1 if any WARN finding is reported, so it can run as a scheduled job.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field

UG_RESOURCE_TYPE = "BUDGET_RESOURCE_TYPE_UNITY_AI_GATEWAY"
EXTERNAL_DESTINATION = "DESTINATION_TYPE_EXTERNAL_FOUNDATION_MODEL"
BROAD_PRINCIPALS = {"account users", "users"}


# ---------------------------------------------------------------------------
# Plain data (decoupled from the SDK so the logic is unit-testable)
# ---------------------------------------------------------------------------

@dataclass
class Service:
    name: str                              # <catalog>.<schema>.<service>
    tags: dict[str, str] = field(default_factory=dict)
    external: bool = False                 # any primary or fallback destination is external
    providers: list[str] = field(default_factory=list)
    execute: dict[str, str | None] = field(default_factory=dict)  # principal -> inherited_from (None = direct)


@dataclass
class Budget:
    id: str
    name: str
    tags: dict[str, list[str]] = field(default_factory=dict)  # tag filter: key -> allowed values
    workspace_ids: list[int] = field(default_factory=list)    # empty = all workspaces
    include_external_spend: bool = False
    blocks: bool = False                                       # any BLOCK_USAGE action


@dataclass
class Finding:
    level: str      # WARN | INFO
    code: str
    subject: str
    detail: str


# ---------------------------------------------------------------------------
# Logic
# ---------------------------------------------------------------------------

def budget_matches(svc: Service, budget: Budget, workspace_id: int) -> bool:
    """A request on `svc` counts toward `budget` if every tag filter matches and the workspace is in scope."""
    if budget.workspace_ids and workspace_id not in budget.workspace_ids:
        return False
    return all(svc.tags.get(k) in vals for k, vals in budget.tags.items())


def evaluate(services: list[Service], budgets: list[Budget], workspace_id: int, project_tag_key: str,
             providers: dict[str, dict[str, str | None]], allowed_provider_principals: set[str]) -> list[Finding]:
    out: list[Finding] = []
    project_budgets = [b for b in budgets if project_tag_key in b.tags]

    for s in services:
        project = s.tags.get(project_tag_key)
        matching = [b for b in budgets if budget_matches(s, b, workspace_id)]
        tag_filtered = [b for b in matching if b.tags]

        if project and not any(project_tag_key in b.tags for b in matching):
            out.append(Finding("WARN", "UNBUDGETED", s.name,
                               f"tagged {project_tag_key}={project} but no Unity Gateway budget matches it"))
        if len(tag_filtered) > 1:
            out.append(Finding("WARN", "OVERLAP", s.name,
                               "counts toward several tag-filtered budgets: " + ", ".join(b.name for b in tag_filtered)))
        if s.external:
            for b in matching:
                if not b.include_external_spend:
                    out.append(Finding("WARN", "EXTERNAL_MISSED", s.name,
                                       f"routes to an external provider, but budget '{b.name}' doesn't include external spend"))
        if project:
            for b in matching:
                if project_tag_key in b.tags and not b.blocks:
                    out.append(Finding("INFO", "NO_BLOCK", s.name, f"budget '{b.name}' only alerts, it never blocks"))
            for principal, inherited in s.execute.items():
                if principal.lower() in BROAD_PRINCIPALS:
                    out.append(Finding("WARN", "BROAD_EXECUTE", s.name, f"'{principal}' has EXECUTE"))
                elif inherited:
                    out.append(Finding("WARN", "BROAD_EXECUTE", s.name,
                                       f"'{principal}' has EXECUTE inherited from {inherited}"))

    for p_name, grants in providers.items():
        for principal in grants:
            if principal not in allowed_provider_principals:
                out.append(Finding("WARN", "PROVIDER_BYPASS", p_name,
                                   f"'{principal}' can call the provider directly, outside any model-service budget"))

    for b in project_budgets:
        # A budget limited to other workspaces can't match anything here; in a shared account
        # these would otherwise all show up as orphans.
        if b.workspace_ids and workspace_id not in b.workspace_ids:
            continue
        if not any(budget_matches(s, b, workspace_id) for s in services):
            out.append(Finding("INFO", "ORPHAN_BUDGET", b.name,
                               f"no scanned service matches {project_tag_key} in {b.tags[project_tag_key]}"))
    return out


# ---------------------------------------------------------------------------
# Readers (Databricks SDK)
# ---------------------------------------------------------------------------

def _strip(resource_name: str, prefix: str) -> str:
    return resource_name[len(prefix):] if resource_name.startswith(prefix) else resource_name


def _execute_holders(w, securable_type: str, full_name: str) -> dict[str, str | None]:
    holders: dict[str, str | None] = {}
    eff = w.grants.get_effective(securable_type, full_name)
    for a in eff.privilege_assignments or []:
        for p in a.privileges or []:
            priv = getattr(p.privilege, "value", p.privilege)
            if priv in ("EXECUTE", "ALL_PRIVILEGES"):
                holders[a.principal] = p.inherited_from_name or None
    return holders


def read_services(w, schemas: list[str]) -> list[Service]:
    out = []
    for schema in schemas:
        for ms in w.ai_gateway.list_model_services(parent=f"schemas/{schema}"):
            full = _strip(ms.name, "model-services/")
            d = ms.as_dict()
            routing = (d.get("config") or {}).get("routing") or {}
            dests = list(routing.get("destinations") or []) + list((routing.get("fallback") or {}).get("destinations") or [])
            providers = [_strip(x["external_model_config"]["model_provider_service"], "model-provider-services/")
                         for x in dests if x.get("external_model_config")]
            tags = {t.tag_key: t.tag_value or "" for t in w.entity_tag_assignments.list("model-services", full)}
            out.append(Service(
                name=full, tags=tags, providers=providers,
                external=any(x.get("destination_type") == EXTERNAL_DESTINATION for x in dests),
                execute=_execute_holders(w, "model_service", full),
            ))
    return out


def read_providers(w, schemas: list[str]) -> dict[str, dict[str, str | None]]:
    out = {}
    for schema in schemas:
        for ps in w.ai_gateway.list_model_provider_services(parent=f"schemas/{schema}"):
            full = _strip(ps.name, "model-provider-services/")
            out[full] = _execute_holders(w, "model_provider_service", full)
    return out


def read_budgets(a) -> list[Budget]:
    out = []
    for b in a.budgets.list():
        d = b.as_dict()
        if d.get("resource_type") != UG_RESOURCE_TYPE:
            continue
        flt = d.get("filter") or {}
        tags = {t["key"]: list((t.get("value") or {}).get("values") or []) for t in flt.get("tags") or []}
        ws = [int(x) for x in (flt.get("workspace_id") or {}).get("values") or []]
        blocks = any(act.get("action_type") == "BLOCK_USAGE"
                     for al in d.get("alert_configurations") or [] for act in al.get("action_configurations") or [])
        out.append(Budget(id=d.get("budget_configuration_id", ""), name=d.get("display_name", ""), tags=tags,
                          workspace_ids=ws, include_external_spend=bool(d.get("include_external_spend")), blocks=blocks))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="workspace profile in ~/.databrickscfg")
    ap.add_argument("--account-profile", help="account profile in ~/.databrickscfg")
    ap.add_argument("--schema", action="append", required=True, help="schema with model services (repeatable)")
    ap.add_argument("--provider-schema", action="append", default=[], help="schema with model provider services (repeatable)")
    ap.add_argument("--allow-provider-principal", action="append", default=[],
                    help="principal allowed to call provider services directly, e.g. the platform admin group (repeatable)")
    ap.add_argument("--project-tag-key", default="project")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    args = ap.parse_args(argv)

    from databricks.sdk import AccountClient, WorkspaceClient

    w = WorkspaceClient(profile=args.profile)
    a = AccountClient(profile=args.account_profile)
    findings = evaluate(
        services=read_services(w, args.schema),
        budgets=read_budgets(a),
        workspace_id=w.get_workspace_id(),
        project_tag_key=args.project_tag_key,
        providers=read_providers(w, args.provider_schema),
        allowed_provider_principals=set(args.allow_provider_principal),
    )
    if args.json:
        print(json.dumps([asdict(f) for f in findings], indent=2))
    else:
        for f in sorted(findings, key=lambda f: (f.level != "WARN", f.code, f.subject)):
            print(f"{f.level:5} {f.code:16} {f.subject}: {f.detail}")
        if not findings:
            print("OK    no findings")
    return 1 if any(f.level == "WARN" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
