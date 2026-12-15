"""Tiered budget governance app (budget-override model).

Serves a role-aware single-page UI plus JSON APIs:

  GET  /                        -> the app UI (role decided client-side from /api/me)
  GET  /health
  GET  /api/home                -> everything the page shows on load, in one call (see below)
  GET  /api/me                  -> signed-in user: tier, ceiling, next tier, steward?
  GET  /api/usage               -> per-model usage + $ vs ceiling (this user)
  GET  /api/notifications       -> this user's in-app inbox
  POST /api/notifications/read  -> mark this user's inbox read
  GET  /api/requests            -> this user's elevation requests (history)
  POST /api/request-elevation   -> raise an elevation request (current tier -> next)
  GET  /api/approvals           -> pending requests (stewards only)
  POST /api/approvals/{id}      -> {decision, reason} approve/deny (stewards only)
  POST /api/events/budget-hit   -> the caller's call was blocked by the budget; notify them

Identity on every call is the verified Databricks Apps `X-Forwarded-Email` (a user's email, or
a service principal's application ID); request bodies never name a principal. Approver = member
of the configured stewards group, and approvers can't decide their own requests. Elevation is
user-initiated and steward-approved.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from app.budget.approvals import Store
from app.budget.config import get_config
from app.budget.escalation import Escalator, RequestNotFound, RequestNotPending, SelfApproval
from app.budget.groups import GroupManager
from app.budget.notify import Notifier, Slack
from app.core.auth import CallerIdentity, caller_dependency
from app.core.systables import SystemTables

app = FastAPI(title="UAG Tiered Budget Governance")

_UI_PATH = os.path.join(os.path.dirname(__file__), "static", "index.html")

USAGE_CACHE_SECONDS = 120   # the usage table trails real time by 20+ minutes, so this loses nothing
_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="home")


@app.on_event("startup")
def _startup() -> None:
    cfg = get_config()
    store = Store(cfg)
    st = SystemTables(cache_ttl=USAGE_CACHE_SECONDS)
    groups = GroupManager([t.group for t in cfg.tiers])
    notifier = Notifier(store, Slack())
    app.state.cfg = cfg
    app.state.store = store
    app.state.groups = groups
    app.state.escalator = Escalator(cfg, st, groups, store, notifier,
                                    app_url=os.environ.get("APP_URL", os.environ.get("CONSOLE_URL", "")))
    app.state.dev_principal = os.environ.get("DEV_PRINCIPAL")
    try:
        with open(_UI_PATH, encoding="utf-8") as fh:
            app.state.ui_html = fh.read()
    except FileNotFoundError:
        app.state.ui_html = "<h1>UI not found</h1>"
    _POOL.submit(_warm_up, cfg, groups, store)


def _warm_up(cfg, groups, store) -> None:
    """Pay the one-off start-up costs before the first visitor does.

    The first account call reads the account SP's credentials from the secret scope and gets an
    account token, group IDs are looked up once, and the first statement wakes the warehouse
    session. Failures are ignored: every request still does its own lookups.
    """
    for name in [t.group for t in cfg.tiers if t.group] + [cfg.stewards_group]:
        try:
            if name:
                groups.is_member(name, "warm-up@invalid")
        except Exception:
            pass
    try:
        store.list_pending()
    except Exception:
        pass


class Decision(BaseModel):
    decision: Literal["approved", "denied"]
    reason: str | None = None


def _is_steward(principal: str) -> bool:
    cfg = app.state.cfg
    if not cfg.stewards_group:
        return False
    try:
        return app.state.groups.is_member(cfg.stewards_group, principal)
    except Exception:
        return False


# --- pages ---------------------------------------------------------------
@app.get("/health")
def health() -> dict:
    cfg = app.state.cfg
    return {"status": "ok", "tiers": [t.name for t in cfg.tiers], "spend_source": cfg.spend.source}


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return app.state.ui_html


# --- user APIs -----------------------------------------------------------
def _me_payload(principal: str, cur, is_steward: bool, ent, has_open: bool) -> dict:
    cfg = app.state.cfg
    nxt = cfg.next_tier(cur.name)
    return {
        "email": principal,
        "is_steward": is_steward,
        "current_tier": cur.name,
        "ceiling_usd": cur.threshold_usd,
        "next_tier": nxt.name if nxt else None,
        "next_ceiling_usd": nxt.threshold_usd if nxt else None,
        "can_request": nxt is not None and cur.escalation != "none",
        "state": ent[1] if ent else "active",
        "has_open_request": has_open,
    }


def _usage_payload(usage: dict, cur) -> dict:
    return usage | {"ceiling_usd": cur.threshold_usd,
                    "over": usage.get("total_usd", 0.0) >= cur.threshold_usd}


@app.get("/api/home")
def api_home(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    """Everything the page shows on load, in one round trip.

    The independent reads (group checks over account SCIM, the Delta tables, the usage system
    table) run in parallel, so the response takes as long as the slowest read, not their sum.
    The usage system table is the slowest read, so `usage` is included only when it is already
    cached; otherwise it is null, the page fetches /api/usage separately, and everything else
    renders without waiting for it.
    `pending_approvals` is the number of open requests and is only filled in for stewards.
    """
    p, esc, store = caller.principal, app.state.escalator, app.state.store
    jobs = {
        "tier": _POOL.submit(esc.current_tier, p),
        "steward": _POOL.submit(_is_steward, p),
        "ent": _POOL.submit(store.get_entitlement, p),
        "open": _POOL.submit(store.has_open_request, p),
        "notifications": _POOL.submit(store.list_notifications, p),
        "requests": _POOL.submit(store.list_for, p),
    }
    cur, steward = jobs["tier"].result(), jobs["steward"].result()
    # Only stewards see the approvals count; their query still overlaps the slower usage read.
    pending = _POOL.submit(store.list_pending) if steward else None
    return JSONResponse({
        "me": _me_payload(p, cur, steward, jobs["ent"].result(), jobs["open"].result()),
        "usage": _usage_payload(cached, cur) if (cached := esc.cached_usage_for(p)) is not None else None,
        "notifications": [n.__dict__ for n in jobs["notifications"].result()],
        "requests": [a.__dict__ for a in jobs["requests"].result()],
        "pending_approvals": len(pending.result()) if pending else None,
    })


@app.get("/api/me")
def api_me(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    p, store = caller.principal, app.state.store
    cur = app.state.escalator.current_tier(p)
    return JSONResponse(_me_payload(p, cur, _is_steward(p), store.get_entitlement(p),
                                    store.has_open_request(p)))


@app.get("/api/usage")
def api_usage(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    esc = app.state.escalator
    return JSONResponse(_usage_payload(esc.usage_for(caller.principal), esc.current_tier(caller.principal)))


@app.get("/api/notifications")
def api_notifications(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    items = app.state.store.list_notifications(caller.principal)
    return JSONResponse([n.__dict__ for n in items])


@app.post("/api/notifications/read")
def api_notifications_read(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    app.state.store.mark_notifications_read(caller.principal)
    return JSONResponse({"ok": True})


@app.get("/api/requests")
def api_requests(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    items = app.state.store.list_for(caller.principal)
    return JSONResponse([a.__dict__ for a in items])


@app.post("/api/request-elevation")
def api_request_elevation(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    res = app.state.escalator.request_elevation(caller.principal)
    return JSONResponse(res.__dict__)


# --- approver APIs -------------------------------------------------------
@app.get("/api/approvals")
def api_approvals(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    if not _is_steward(caller.principal):
        raise HTTPException(403, "not an approver")
    pending = app.state.store.list_pending()
    usage = app.state.escalator.usage_for_many(sorted({a.principal for a in pending}))   # one read
    out = []
    for a in pending:
        u = usage.get(a.principal, {})
        out.append(a.__dict__ | {"spend_usd": u.get("total_usd", 0.0), "models": u.get("models", [])})
    return JSONResponse(out)


@app.post("/api/approvals/{request_id}")
def api_decide(request_id: str, body: Decision,
               caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    if not _is_steward(caller.principal):
        raise HTTPException(403, "not an approver")
    try:
        res = app.state.escalator.apply_decision(request_id, caller.principal, body.decision, body.reason)
    except SelfApproval as exc:
        raise HTTPException(403, str(exc))
    except RequestNotFound:
        raise HTTPException(404, "request not found")
    except RequestNotPending as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return JSONResponse(res.__dict__)


# --- event sink (403-catch client) --------------------------------------
@app.post("/api/events/budget-hit")
def api_budget_hit(caller: CallerIdentity = Depends(caller_dependency)) -> JSONResponse:
    """The caller's own call was blocked by the budget; record it and notify them (no elevation).

    The principal is always the verified caller and the tier is derived from their group
    membership, so a client can't raise a hit for someone else.
    """
    res = app.state.escalator.record_budget_hit(caller.principal)
    return JSONResponse(res)
