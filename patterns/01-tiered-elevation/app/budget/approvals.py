"""Approval requests, tier audit, entitlements and the in-app inbox, stored in UC Delta tables.

Tables (created by sql/02_kit_tables.sql):
  <catalog>.<schema>.approvals      pending and decided elevation requests
  <catalog>.<schema>.tier_audit     append-only log of blocks, requests and approvals
  <catalog>.<schema>.user_tier      each user's tier and state (active | over_pending)
  <catalog>.<schema>.notifications  in-app inbox

Every value that comes from a caller, the config or another table is sent as a named statement
parameter (:name), never pasted into the SQL text. Only the table names (from the operator's
config) and integer LIMITs are part of the statement itself.
"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementParameterListItem

from app.budget.config import Config
from app.core import statements

DECISIONS = ("approved", "denied")


@dataclass
class Approval:
    request_id: str
    principal: str
    from_tier: str
    to_tier: str
    status: str            # "pending" | "approved" | "denied"
    approver: str | None
    reason: str | None
    requested_at: str | None = None


@dataclass
class Notification:
    id: str
    principal: str
    kind: str              # budget_hit | request_created | approved | denied
    title: str
    body: str
    request_id: str | None
    created_at: str
    read: bool


def _param(name: str, value, type_: str = "STRING") -> StatementParameterListItem:
    """A named statement parameter. None is sent as SQL NULL."""
    return StatementParameterListItem(name=name, value=None if value is None else str(value), type=type_)


_APPROVAL_COLS = ("request_id, principal, from_tier, to_tier, status, approver, reason, "
                  "date_format(requested_at, 'yyyy-MM-dd HH:mm') AS requested")


def _approval(row) -> Approval:
    return Approval(*row[:5], approver=row[5], reason=row[6], requested_at=row[7] if len(row) > 7 else None)


class Store:
    def __init__(self, cfg: Config, warehouse_id: str | None = None, client: WorkspaceClient | None = None):
        self._cfg = cfg
        self._wh = warehouse_id or os.environ["WAREHOUSE_ID"]
        self._w = client or WorkspaceClient()

    def _exec(self, statement: str, **params):
        """Run a statement; keyword arguments become :name parameters (floats as DOUBLE).

        Raises statements.StatementFailed unless the statement SUCCEEDED, so a failed write is
        never lost silently and a failed read never looks like "no rows".
        """
        items = [_param(k, v, "DOUBLE" if isinstance(v, float) else "STRING") for k, v in params.items()]
        return statements.run(self._w.statement_execution, self._wh, statement, items or None)

    def _rows(self, resp) -> list:
        return statements.rows(resp, self._w.statement_execution)   # every chunk, not just the first

    # --- approvals -------------------------------------------------------
    def create_request(self, principal: str, from_tier: str, to_tier: str, spend: float) -> str:
        rid = str(uuid.uuid4())
        self._exec(f"""
            INSERT INTO {self._cfg.fqn_approvals}
              (request_id, principal, from_tier, to_tier, spend_usd, status, requested_at)
            VALUES (:rid, :principal, :from_tier, :to_tier, :spend, 'pending', current_timestamp())
        """, rid=rid, principal=principal, from_tier=from_tier, to_tier=to_tier, spend=float(spend))
        return rid

    def get(self, request_id: str) -> Approval | None:
        rows = self._rows(self._exec(
            f"SELECT {_APPROVAL_COLS} FROM {self._cfg.fqn_approvals} WHERE request_id = :rid",
            rid=request_id))
        return _approval(rows[0]) if rows else None

    def list_pending(self) -> list[Approval]:
        rows = self._rows(self._exec(
            f"SELECT {_APPROVAL_COLS} FROM {self._cfg.fqn_approvals} "
            f"WHERE status = 'pending' ORDER BY requested_at"))
        return [_approval(c) for c in rows]

    def list_for(self, principal: str, limit: int = 20) -> list[Approval]:
        """Recent requests raised by a principal (their own history)."""
        rows = self._rows(self._exec(
            f"SELECT {_APPROVAL_COLS} FROM {self._cfg.fqn_approvals} WHERE principal = :principal "
            f"ORDER BY requested_at DESC LIMIT {int(limit)}", principal=principal))
        return [_approval(c) for c in rows]

    def has_open_request(self, principal: str) -> bool:
        rows = self._rows(self._exec(
            f"SELECT count(*) FROM {self._cfg.fqn_approvals} WHERE principal = :principal AND status = 'pending'",
            principal=principal))
        return bool(rows and int(rows[0][0]) > 0)

    def decide(self, request_id: str, approver: str, decision: str, reason: str | None) -> bool:
        """Record a decision on a pending request. True if this call decided it.

        False means the request was no longer pending when the UPDATE ran (for example another
        steward decided it a moment earlier); the caller must then change nothing else.
        """
        if decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}")
        update = f"""
            UPDATE {self._cfg.fqn_approvals}
            SET status = :decision, approver = :approver, reason = :reason, decided_at = current_timestamp()
            WHERE request_id = :rid AND status = 'pending'
        """
        params = dict(decision=decision, approver=approver, reason=reason or None, rid=request_id)
        try:
            resp = self._exec(update, **params)
        except statements.StatementFailed as exc:
            # Two decisions at the same moment: Delta fails one of the UPDATEs with a
            # DELTA_CONCURRENT_* conflict. Run it once more; it then changes 0 rows if the other
            # decision won, or decides the request if the conflict was with an unrelated write.
            if "DELTA_CONCURRENT" not in str(exc):
                raise
            resp = self._exec(update, **params)
        return statements.affected_rows(resp) > 0

    # --- entitlement (user_tier) ----------------------------------------
    def get_entitlement(self, principal: str) -> tuple[str, str] | None:
        """Return (tier, state) for the principal, or None if unset."""
        rows = self._rows(self._exec(
            f"SELECT tier, state FROM {self._cfg.fqn_user_tier} WHERE principal = :principal",
            principal=principal))
        return (rows[0][0], rows[0][1]) if rows else None

    def all_entitlements(self) -> list[tuple[str, str, str]]:
        """Return (principal, tier, state) for every tracked user."""
        rows = self._rows(self._exec(f"SELECT principal, tier, state FROM {self._cfg.fqn_user_tier}"))
        return [(c[0], c[1], c[2]) for c in rows]

    def set_entitlement(self, principal: str, tier: str, state: str) -> None:
        """Upsert the principal's tier + state."""
        self._exec(f"""
            MERGE INTO {self._cfg.fqn_user_tier} t
            USING (SELECT :principal AS principal) s
            ON t.principal = s.principal
            WHEN MATCHED THEN UPDATE SET tier = :tier, state = :state, updated_at = current_timestamp()
            WHEN NOT MATCHED THEN INSERT (principal, tier, state, updated_at)
              VALUES (:principal, :tier, :state, current_timestamp())
        """, principal=principal, tier=tier, state=state)

    # --- audit -----------------------------------------------------------
    def audit(self, principal: str, old_tier: str | None, new_tier: str, trigger: str,
              verified_spend: float, actor: str) -> None:
        self._exec(f"""
            INSERT INTO {self._cfg.fqn_audit}
              (principal, old_tier, new_tier, trigger, verified_spend_usd, actor, changed_at)
            VALUES (:principal, :old_tier, :new_tier, :trigger, :spend, :actor, current_timestamp())
        """, principal=principal, old_tier=old_tier or None, new_tier=new_tier, trigger=trigger,
            spend=float(verified_spend), actor=actor)

    # --- notifications (in-app inbox) -----------------------------------
    def add_notification(self, principal: str, kind: str, title: str, body: str,
                         request_id: str | None = None) -> str:
        nid = str(uuid.uuid4())
        self._exec(f"""
            INSERT INTO {self._cfg.fqn_notifications}
              (id, principal, kind, title, body, request_id, created_at, read)
            VALUES (:nid, :principal, :kind, :title, :body, :rid, current_timestamp(), false)
        """, nid=nid, principal=principal, kind=kind, title=title, body=body, rid=request_id or None)
        return nid

    def list_notifications(self, principal: str, limit: int = 30) -> list[Notification]:
        rows = self._rows(self._exec(f"""
            SELECT id, principal, kind, title, body, request_id,
                   date_format(created_at, 'yyyy-MM-dd HH:mm') AS created_at, read
            FROM {self._cfg.fqn_notifications} WHERE principal = :principal
            ORDER BY created_at DESC LIMIT {int(limit)}
        """, principal=principal))
        return [Notification(c[0], c[1], c[2], c[3], c[4], c[5], c[6],
                             str(c[7]).lower() == "true") for c in rows]

    def mark_notifications_read(self, principal: str) -> None:
        self._exec(f"""
            UPDATE {self._cfg.fqn_notifications} SET read = true
            WHERE principal = :principal AND read = false
        """, principal=principal)
