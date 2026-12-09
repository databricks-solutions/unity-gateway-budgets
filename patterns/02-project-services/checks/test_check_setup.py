"""Offline tests for check_setup.evaluate (no workspace needed): pytest test_check_setup.py"""
from check_setup import Budget, Service, budget_matches, evaluate

WS = 111


def svc(name, tags, external=False, execute=None):
    return Service(name=name, tags=tags, external=external, execute=execute or {"project-0421-members": None})


def codes(findings):
    return sorted((f.code, f.subject) for f in findings)


def run(services, budgets, providers=None, allowed=()):
    return evaluate(services, budgets, WS, "project", providers or {}, set(allowed))


P0421 = Budget(id="b1", name="ug-project-0421", tags={"project": ["0421"]}, include_external_spend=True, blocks=True)
PERSONAL = Budget(id="b2", name="ug-personal-tiers", tags={"scope": ["personal"]}, include_external_spend=True, blocks=True)
BACKSTOP = Budget(id="b3", name="ug-account-backstop", tags={}, include_external_spend=True)


def test_budget_matching_needs_all_tags_and_workspace():
    s = svc("c.s.prj-0421-gpt", {"project": "0421", "scope": "projects"})
    assert budget_matches(s, P0421, WS)
    assert not budget_matches(s, PERSONAL, WS)
    assert budget_matches(s, BACKSTOP, WS)  # no filter = everything
    other_ws = Budget(id="x", name="x", tags={"project": ["0421"]}, workspace_ids=[999])
    assert not budget_matches(s, other_ws, WS)


def test_clean_setup_has_no_findings():
    services = [
        svc("c.s.prj-0421-gpt", {"project": "0421", "scope": "projects"}, external=True),
        svc("c.s.claude-sonnet", {"scope": "personal"}, execute={"account users": None}),
    ]
    assert run(services, [P0421, PERSONAL, BACKSTOP]) == []


def test_unbudgeted_project_service():
    services = [svc("c.s.prj-0999-gpt", {"project": "0999", "scope": "projects"})]
    assert ("UNBUDGETED", "c.s.prj-0999-gpt") in codes(run(services, [P0421]))


def test_overlap_when_project_service_also_tagged_personal():
    services = [svc("c.s.prj-0421-gpt", {"project": "0421", "scope": "personal"})]
    assert ("OVERLAP", "c.s.prj-0421-gpt") in codes(run(services, [P0421, PERSONAL]))


def test_external_spend_missed():
    no_ext = Budget(id="b4", name="old", tags={"project": ["0421"]}, include_external_spend=False, blocks=True)
    services = [svc("c.s.prj-0421-gpt", {"project": "0421"}, external=True)]
    assert ("EXTERNAL_MISSED", "c.s.prj-0421-gpt") in codes(run(services, [no_ext]))


def test_alert_only_budget_and_orphan():
    alert_only = Budget(id="b5", name="alerts", tags={"project": ["0421"]}, include_external_spend=True)
    orphan = Budget(id="b6", name="ug-project-0777", tags={"project": ["0777"]}, include_external_spend=True, blocks=True)
    services = [svc("c.s.prj-0421-gpt", {"project": "0421"})]
    got = codes(run(services, [alert_only, orphan]))
    assert ("NO_BLOCK", "c.s.prj-0421-gpt") in got
    assert ("ORPHAN_BUDGET", "ug-project-0777") in got


def test_budget_for_another_workspace_is_not_an_orphan():
    elsewhere = Budget(id="b7", name="ug-project-0888", tags={"project": ["0888"]}, workspace_ids=[999],
                       include_external_spend=True, blocks=True)
    assert codes(run([svc("c.s.prj-0421-gpt", {"project": "0421"})], [P0421, elsewhere])) == []


def test_broad_or_inherited_execute_on_project_service():
    services = [
        svc("c.s.prj-0421-a", {"project": "0421"}, execute={"account users": None}),
        svc("c.s.prj-0421-b", {"project": "0421"}, execute={"data-team": "c.s"}),
    ]
    got = codes(run(services, [P0421]))
    assert ("BROAD_EXECUTE", "c.s.prj-0421-a") in got
    assert ("BROAD_EXECUTE", "c.s.prj-0421-b") in got


def test_provider_bypass_respects_allow_list():
    providers = {"c.p.openai": {"platform-admins": None, "developers": "c.p"}}
    got = codes(run([], [], providers, allowed=["platform-admins"]))
    assert got == [("PROVIDER_BYPASS", "c.p.openai")]
