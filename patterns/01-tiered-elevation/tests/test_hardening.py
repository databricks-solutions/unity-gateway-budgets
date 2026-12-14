"""Offline tests for the security-relevant pieces: parameterized SQL, group checks, the API's
identity and decision handling, and the reconcile job's notify-once rule. No workspace needed."""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("TIERS_CONFIG", "config/tiers.yaml")

from app.budget.approvals import Store                # noqa: E402
from app.budget.config import load_config              # noqa: E402
from app.budget.escalation import Escalator, RequestNotPending   # noqa: E402
from app.budget.groups import GroupManager             # noqa: E402
from app.core.systables import SystemTables            # noqa: E402

CFG = load_config()
NASTY = "x\\' OR 1=1 -- ' \"); DROP TABLE t; --"


# ---------------------------------------------------------------------------
# Parameterized SQL
# ---------------------------------------------------------------------------

class RecordingSql:
    """Stands in for WorkspaceClient().statement_execution and records each call."""

    def __init__(self, rows=None):
        self.calls, self._rows = [], rows or []

    def execute_statement(self, warehouse_id, statement, wait_timeout, parameters=None):
        self.calls.append((statement, {p.name: p.value for p in parameters or []}))
        return SimpleNamespace(statement_id="s-1", status=_status("SUCCEEDED"),
                               result=SimpleNamespace(data_array=self._rows))


def _status(state, message=None):
    return SimpleNamespace(state=SimpleNamespace(value=state), error=SimpleNamespace(message=message))


def _store(rows=None):
    sql = RecordingSql(rows)
    return Store(CFG, warehouse_id="wh", client=SimpleNamespace(statement_execution=sql)), sql


def test_store_never_puts_caller_values_in_sql_text():
    store, sql = _store()
    store.create_request(NASTY, "tier-1", "tier-2", 1.5)
    store.decide("rid-" + NASTY, NASTY, "denied", NASTY)
    store.set_entitlement(NASTY, "tier-1", "over_pending")
    store.audit(NASTY, None, "tier-1", "block", 1.0, actor=NASTY)
    store.add_notification(NASTY, "budget_hit", NASTY, NASTY, request_id=NASTY)
    store.list_notifications(NASTY)
    store.mark_notifications_read(NASTY)
    store.has_open_request(NASTY)
    store.get(NASTY)
    store.list_for(NASTY)
    assert len(sql.calls) == 10
    for statement, params in sql.calls:
        assert "OR 1=1" not in statement and "DROP" not in statement
        assert NASTY in params.values() or any(NASTY in (v or "") for v in params.values())


def test_store_sends_nulls_and_rejects_unknown_decisions():
    store, sql = _store()
    store.decide("rid", "steward@x", "approved", None)
    assert sql.calls[-1][1]["reason"] is None
    with pytest.raises(ValueError):
        store.decide("rid", "steward@x", "approved', approver='x", None)


def test_systables_parameterizes_principal_and_services():
    sql = RecordingSql(rows=[[NASTY, "databricks-claude-opus", "2", "1000000", "100000"]])
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=sql))
    out = st.usage_breakdown(NASTY, ["c.s.svc'", "c.s.other"], "month_to_date",
                             {"*opus*": {"input": 5.0, "output": 25.0}})
    statement, params = sql.calls[0]
    assert NASTY not in statement and "svc'" not in statement
    assert ":svc0, :svc1" in statement and params == {"p0": NASTY, "svc0": "c.s.svc'", "svc1": "c.s.other"}
    assert out["total_usd"] == pytest.approx(5.0 + 2.5) and out["calls"] == 2


# ---------------------------------------------------------------------------
# Statement status: anything but SUCCEEDED raises (no silent "no rows")
# ---------------------------------------------------------------------------

class ScriptedSql:
    """Returns the scripted states in order: the first from execute_statement, the rest from polls."""

    def __init__(self, *states, rows=None):
        self._states, self._rows, self.polls, self.canceled = list(states), rows or [], 0, []

    def _resp(self):
        state = self._states.pop(0) if len(self._states) > 1 else self._states[0]
        return SimpleNamespace(statement_id="s-1", status=_status(state, f"boom {state}"),
                               result=SimpleNamespace(data_array=self._rows) if state == "SUCCEEDED" else None)

    def execute_statement(self, warehouse_id, statement, wait_timeout, parameters=None):
        return self._resp()

    def get_statement(self, statement_id):
        self.polls += 1
        return self._resp()

    def cancel_execution(self, statement_id):
        self.canceled.append(statement_id)


def _scripted_store(sql):
    return Store(CFG, warehouse_id="wh", client=SimpleNamespace(statement_execution=sql))


@pytest.mark.parametrize("state", ["FAILED", "CANCELED", "CLOSED"])
def test_failed_statements_raise_instead_of_reading_as_no_rows(state):
    from app.core.statements import StatementFailed
    store = _scripted_store(ScriptedSql(state))
    with pytest.raises(StatementFailed, match=state):
        store.has_open_request("u@x")          # would otherwise return False
    with pytest.raises(StatementFailed):
        store.create_request("u@x", "tier-1", "tier-2", 1.0)   # would otherwise be lost silently
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=ScriptedSql(state)))
    with pytest.raises(StatementFailed):
        st.usage_breakdown("u@x", ["c.s.svc"], "month_to_date", {})


def test_pending_statements_are_polled_until_they_succeed(monkeypatch):
    from app.core import statements
    monkeypatch.setattr(statements.time, "sleep", lambda s: None)
    sql = ScriptedSql("PENDING", "RUNNING", "SUCCEEDED", rows=[["1"]])
    assert _scripted_store(sql).has_open_request("u@x") is True
    assert sql.polls == 2 and not sql.canceled


def test_statements_still_running_at_the_deadline_are_canceled_and_raise(monkeypatch):
    from app.core import statements
    monkeypatch.setattr(statements.time, "sleep", lambda s: None)
    sql = ScriptedSql("RUNNING")
    with pytest.raises(statements.StatementFailed, match="RUNNING"):
        statements.run(sql, "wh", "SELECT 1", max_wait=0)
    assert sql.canceled == ["s-1"]


def test_only_usage_tokens_spend_source_is_accepted(tmp_path):
    raw = open(os.environ["TIERS_CONFIG"]).read().replace("source: usage_tokens", "source: external_model_spend")
    path = tmp_path / "tiers.yaml"
    path.write_text(raw)
    with pytest.raises(ValueError):
        load_config(str(path))


# ---------------------------------------------------------------------------
# Group checks
# ---------------------------------------------------------------------------

class FakeAccount:
    """Minimal AccountClient: groups, users and service principals with SCIM-style filters."""

    def __init__(self):
        self.groups_ = {"g-stew": SimpleNamespace(id="g-stew", display_name="budget_stewards", members=[
            SimpleNamespace(value="u-1", display="alice@corp.example", ref="Users/u-1"),
            # A service principal whose display name is someone else's email must not make them a steward.
            SimpleNamespace(value="sp-9", display="mallory@corp.example", ref="ServicePrincipals/sp-9"),
            SimpleNamespace(value="sp-2", display="ci-bot", ref="ServicePrincipals/sp-2"),
        ])}
        self.users_ = {"u-1": "alice@corp.example", "u-3": "mallory@corp.example"}
        self.sps_ = {"sp-2": "11111111-2222-3333-4444-555555555555", "sp-9": "99999999-0000-0000-0000-000000000000"}
        self.group_gets = 0
        self.groups = SimpleNamespace(list=self._list_groups, get=self._get_group, patch=lambda *a, **k: None)
        self.users = SimpleNamespace(list=self._list_users,
                                     get=lambda i: SimpleNamespace(user_name=self.users_[i]))
        self.service_principals = SimpleNamespace(list=self._list_sps,
                                                  get=lambda i: SimpleNamespace(application_id=self.sps_[i]))

    @staticmethod
    def _value(flt):
        return flt.split(" eq ", 1)[1].strip('"')

    def _list_groups(self, filter):
        return [g for g in self.groups_.values() if g.display_name == self._value(filter)]

    def _get_group(self, gid):
        self.group_gets += 1
        return self.groups_[gid]

    def _list_users(self, filter):
        return [SimpleNamespace(id=i) for i, n in self.users_.items() if n == self._value(filter)]

    def _list_sps(self, filter):
        assert filter.startswith("applicationId eq ")
        return [SimpleNamespace(id=i) for i, a in self.sps_.items() if a == self._value(filter)]


def test_is_member_matches_ids_not_display_names():
    g = GroupManager([], client=FakeAccount())
    assert g.is_member("budget_stewards", "alice@corp.example")
    assert not g.is_member("budget_stewards", "mallory@corp.example")       # display-name lookalike
    assert g.is_member("budget_stewards", "11111111-2222-3333-4444-555555555555")  # SP by application ID
    assert not g.is_member("budget_stewards", "nobody@corp.example")
    assert not g.is_member("no-such-group", "alice@corp.example")


def test_is_member_caches_group_reads():
    acct = FakeAccount()
    g = GroupManager([], client=acct)
    for _ in range(5):
        g.is_member("budget_stewards", "alice@corp.example")
    assert acct.group_gets == 1


def test_members_resolve_users_and_service_principals():
    g = GroupManager(["budget_stewards"], client=FakeAccount())
    assert g.members("budget_stewards") == {"alice@corp.example", "11111111-2222-3333-4444-555555555555",
                                            "99999999-0000-0000-0000-000000000000"}


def test_writes_outside_the_tier_set_are_refused():
    g = GroupManager(["power_users"], client=FakeAccount())
    with pytest.raises(ValueError):
        g.add("alice@corp.example", "budget_stewards")


# ---------------------------------------------------------------------------
# Reconcile: notify once per over-budget period
# ---------------------------------------------------------------------------

def test_reconcile_notifies_once_then_clears():
    from jobs.reconcile_tiers import reconcile

    state = {"over": True}
    store = SimpleNamespace(ent={}, has_open_request=lambda p: False)
    store.get_entitlement = lambda p: store.ent.get(p)
    store.set_entitlement = lambda p, t, s: store.ent.__setitem__(p, (t, s))
    hits = []

    def record_budget_hit(p):
        hits.append(p)
        store.set_entitlement(p, "tier-2", "over_pending")

    tier2 = CFG.tiers[1]
    esc = SimpleNamespace(current_tier=lambda p: tier2, record_budget_hit=record_budget_hit)
    verifier = SimpleNamespace(check=lambda p, t: SimpleNamespace(over_threshold=state["over"]))
    groups = SimpleNamespace(members=lambda g: {"u@x"} if g == tier2.group else set())

    first = reconcile(CFG, verifier, groups, store, esc)
    second = reconcile(CFG, verifier, groups, store, esc)
    assert hits == ["u@x"] and first["notified"] == 1 and second["notified"] == 0

    state["over"] = False                                    # e.g. the monthly reset
    third = reconcile(CFG, verifier, groups, store, esc)
    assert third["cleared"] == 1 and store.ent["u@x"] == ("tier-2", "active")


# ---------------------------------------------------------------------------
# API: identity comes from the verified header, decisions are validated
# ---------------------------------------------------------------------------

@pytest.fixture
def api():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from app import serve
    from app.budget.escalation import Escalator
    from test_escalation import FakeGroups, FakeNotifier, FakeStore, FakeSystables

    stewards = FakeGroups()
    stewards.is_member = lambda group, principal: principal == "steward@x"
    esc = Escalator(CFG, FakeSystables(), FakeGroups(), FakeStore(), FakeNotifier(), app_url="http://app")
    serve.app.state.cfg, serve.app.state.groups, serve.app.state.escalator = CFG, stewards, esc
    serve.app.state.store, serve.app.state.dev_principal = esc._store, None
    return TestClient(serve.app), esc          # not a context manager: skips the real startup


def _as(email):
    return {"X-Forwarded-Email": email}


def test_budget_hit_uses_the_caller_not_the_body(api):
    client, esc = api
    r = client.post("/api/events/budget-hit", json={"principal": "victim@x", "tier": "tier-3"}, headers=_as("u@x"))
    assert r.status_code == 200 and r.json()["tier"] == "tier-1"
    assert list(esc._store.entitlements) == ["u@x"]
    assert client.post("/api/events/budget-hit", json={"principal": "victim@x"}).status_code == 401


def test_decisions_are_validated_and_self_approval_is_forbidden(api):
    client, esc = api
    rid = client.post("/api/request-elevation", headers=_as("steward@x")).json()["request_id"]
    assert client.post(f"/api/approvals/{rid}", json={"decision": "approved"}, headers=_as("steward@x")).status_code == 403
    rid2 = client.post("/api/request-elevation", headers=_as("u@x")).json()["request_id"]
    assert client.post(f"/api/approvals/{rid2}", json={"decision": "yes"}, headers=_as("steward@x")).status_code == 422
    assert client.post(f"/api/approvals/{rid2}", json={"decision": "approved"}, headers=_as("u@x")).status_code == 403
    assert client.post("/api/approvals/nope", json={"decision": "approved"}, headers=_as("steward@x")).status_code == 404
    assert client.post(f"/api/approvals/{rid2}", json={"decision": "approved"}, headers=_as("steward@x")).status_code == 200
    assert client.post(f"/api/approvals/{rid2}", json={"decision": "denied"}, headers=_as("steward@x")).status_code == 409
    assert esc._g.adds == [("u@x", CFG.tiers[1].group)]


# ---------------------------------------------------------------------------
# Concurrent decisions: only the decision whose UPDATE changed the row takes effect
# ---------------------------------------------------------------------------

def _update_resp(n):
    """A succeeded UPDATE as the Statement Execution API returns it: one num_affected_rows row."""
    manifest = SimpleNamespace(schema=SimpleNamespace(columns=[SimpleNamespace(name="num_affected_rows")]))
    return SimpleNamespace(statement_id="s-1", status=_status("SUCCEEDED"), manifest=manifest,
                           result=SimpleNamespace(data_array=[[str(n)]], next_chunk_index=None))


def test_store_decide_reports_whether_it_changed_the_row():
    for n, expected in ((1, True), (0, False)):
        sql = SimpleNamespace(execute_statement=lambda **k: _update_resp(n))
        store = Store(CFG, warehouse_id="wh", client=SimpleNamespace(statement_execution=sql))
        assert store.decide("rid", "steward@x", "denied", None) is expected
    from app.core.statements import affected_rows
    assert affected_rows(SimpleNamespace(result=None)) == 0        # missing count fails closed


def test_store_decide_retries_once_after_a_delta_conflict():
    from app.core.statements import StatementFailed
    calls = []

    def run(sql_api, wh, statement, params=None, **k):
        calls.append(statement)
        if len(calls) == 1:
            raise StatementFailed("statement FAILED: [DELTA_CONCURRENT_APPEND.ROW_LEVEL_CHANGES] conflict")
        return _update_resp(0)               # the other decision won

    import app.budget.approvals as approvals_mod
    store, _ = _store()
    orig = approvals_mod.statements.run
    approvals_mod.statements.run = run
    try:
        assert store.decide("rid", "steward@x", "approved", None) is False
        assert len(calls) == 2
        calls.clear()
        approvals_mod.statements.run = lambda *a, **k: (_ for _ in ()).throw(StatementFailed("statement FAILED: other"))
        with pytest.raises(StatementFailed):
            store.decide("rid", "steward@x", "approved", None)      # other failures are not retried
    finally:
        approvals_mod.statements.run = orig


def test_a_decision_that_lost_the_race_changes_nothing():
    from test_escalation import FakeGroups, FakeNotifier, FakeStore, FakeSystables
    store, groups, notifier = FakeStore(), FakeGroups(), FakeNotifier()
    esc = Escalator(CFG, FakeSystables(), groups, store, notifier, app_url="http://app")
    rid = store.create_request("u@x", CFG.tiers[0].name, CFG.tiers[1].name, 1.0)
    store.decide = lambda *a: False          # steward A's deny landed between B's read and B's UPDATE
    audits = len(store.audits)
    with pytest.raises(RequestNotPending):
        esc.apply_decision(rid, "steward@x", "approved")
    assert groups.adds == [] and len(store.audits) == audits
    assert not any(isinstance(e, tuple) and e[0] == "decision" for e in notifier.events)
    assert "u@x" not in store.entitlements


def test_api_returns_409_when_a_concurrent_decision_won(api):
    client, esc = api
    rid = client.post("/api/request-elevation", headers=_as("u@x")).json()["request_id"]
    esc._store.decide = lambda *a: False
    assert client.post(f"/api/approvals/{rid}", json={"decision": "approved"}, headers=_as("steward@x")).status_code == 409
    assert esc._g.adds == []


# ---------------------------------------------------------------------------
# Results larger than one chunk are read in full
# ---------------------------------------------------------------------------

def test_rows_follow_every_result_chunk():
    from app.core import statements
    resp = SimpleNamespace(statement_id="s-1",
                           result=SimpleNamespace(data_array=[["a"]], next_chunk_index=1))
    chunks = {1: SimpleNamespace(data_array=[["b"]], next_chunk_index=2),
              2: SimpleNamespace(data_array=[["c"]], next_chunk_index=None)}
    sql = SimpleNamespace(get_statement_result_chunk_n=lambda sid, i: chunks[i])
    assert statements.rows(resp, sql) == [["a"], ["b"], ["c"]]
    with pytest.raises(statements.StatementFailed):
        statements.rows(resp)                # never a silently truncated result


# ---------------------------------------------------------------------------
# Cached group IDs expire, so a recreated group is found again
# ---------------------------------------------------------------------------

def test_group_ids_are_looked_up_again_after_the_ttl(monkeypatch):
    from app.budget import groups as groups_mod
    now = [1000.0]
    monkeypatch.setattr(groups_mod.time, "monotonic", lambda: now[0])
    acct = FakeAccount()
    g = GroupManager([], client=acct, id_ttl=300)
    assert g.is_member("budget_stewards", "alice@corp.example")
    old = acct.groups_.pop("g-stew")                          # deleted and recreated with a new ID
    acct.groups_["g-new"] = SimpleNamespace(id="g-new", display_name="budget_stewards", members=old.members)
    now[0] += 301
    assert g.is_member("budget_stewards", "alice@corp.example")
    assert g._group_ids["budget_stewards"][1] == "g-new"


# ---------------------------------------------------------------------------
# Example price map: list prices, specific versions before families
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("model, rate", [
    ("databricks-claude-opus-4-5", (5.0, 25.0)),
    ("databricks-claude-opus-4-1", (15.0, 75.0)),
    ("databricks-claude-opus-4.1", (15.0, 75.0)),
    ("databricks-claude-opus-5-5", (4.0, 20.0)),
    ("databricks-claude-sonnet-4-6", (3.0, 15.0)),
    ("databricks-claude-sonnet-5", (2.0, 10.0)),
    ("databricks-claude-haiku-4-5", (1.0, 5.0)),
    ("some-unknown-model", (15.0, 75.0)),          # default overstates
])
def test_example_price_map_picks_the_specific_version(model, rate):
    from app.core.systables import _price_for
    pm = load_config("config/tiers.example.yaml").spend.price_map
    assert (_price_for(model, pm)["input"], _price_for(model, pm)["output"]) == rate


# ---------------------------------------------------------------------------
# Page-load performance: one call, batched usage, usage cache
# ---------------------------------------------------------------------------

def test_home_returns_everything_the_page_needs_in_one_call(api):
    client, esc = api
    client.post("/api/request-elevation", headers=_as("u@x"))
    body = client.get("/api/home", headers=_as("u@x")).json()
    assert set(body) == {"me", "usage", "notifications", "requests", "pending_approvals"}
    assert body["me"]["email"] == "u@x" and body["me"]["has_open_request"] is True
    assert body["usage"] is None                             # the fake has no cache: the page fetches /api/usage
    assert [r["status"] for r in body["requests"]] == ["pending"]
    assert body["pending_approvals"] is None                 # not a steward: no approvals count
    assert client.get("/api/home", headers=_as("steward@x")).json()["pending_approvals"] == 1
    assert client.get("/api/home").status_code == 401


def test_approvals_read_all_requesters_usage_in_one_statement():
    sql = RecordingSql(rows=[["a@x", "databricks-claude-opus", "1", "1000000", "0"],
                             ["b@x", "databricks-claude-opus", "2", "2000000", "0"]])
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=sql))
    out = st.usage_breakdowns(["b@x", "a@x", "c@x"], ["c.s.svc"], "month_to_date",
                              {"*opus*": {"input": 5.0, "output": 25.0}})
    assert len(sql.calls) == 1
    assert out["a@x"]["total_usd"] == pytest.approx(5.0) and out["b@x"]["calls"] == 2
    assert out["c@x"] == {"total_usd": 0, "total_in": 0, "total_out": 0, "calls": 0, "models": []}


def test_usage_is_cached_only_when_a_ttl_is_set():
    rows = [["u@x", "databricks-claude-opus", "1", "1000000", "0"]]
    pm = {"*opus*": {"input": 5.0, "output": 25.0}}
    cached = RecordingSql(rows=rows)
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=cached), cache_ttl=60)
    st.usage_breakdown("u@x", ["c.s.svc"], "month_to_date", pm)
    st.usage_breakdown("u@x", ["c.s.svc"], "month_to_date", pm)
    assert len(cached.calls) == 1
    uncached = RecordingSql(rows=rows)               # the default (reconcile job, tests): no cache
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=uncached))
    st.usage_breakdown("u@x", ["c.s.svc"], "month_to_date", pm)
    st.usage_breakdown("u@x", ["c.s.svc"], "month_to_date", pm)
    assert len(uncached.calls) == 2


def test_home_includes_usage_once_it_is_cached():
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from app import serve
    from app.budget.escalation import Escalator
    from test_escalation import FakeGroups, FakeNotifier, FakeStore

    sql = RecordingSql(rows=[["u@x", "databricks-claude-opus", "1", "1000000", "0"]])
    st = SystemTables(warehouse_id="wh", client=SimpleNamespace(statement_execution=sql), cache_ttl=60)
    esc = Escalator(CFG, st, FakeGroups(), FakeStore(), FakeNotifier(), app_url="http://app")
    serve.app.state.cfg, serve.app.state.groups, serve.app.state.escalator = CFG, FakeGroups(), esc
    serve.app.state.store, serve.app.state.dev_principal = esc._store, None
    client = TestClient(serve.app)
    assert client.get("/api/home", headers=_as("u@x")).json()["usage"] is None   # cold: not queried here
    assert len(sql.calls) == 0
    assert client.get("/api/usage", headers=_as("u@x")).status_code == 200      # the page's follow-up call
    body = client.get("/api/home", headers=_as("u@x")).json()
    assert body["usage"]["total_usd"] > 0 and body["usage"]["ceiling_usd"] == CFG.tiers[0].threshold_usd
    assert len(sql.calls) == 1                                                   # served from the cache
