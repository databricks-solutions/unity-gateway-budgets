"""Read client for the Unity Gateway usage system table.

Per-user spend on Databricks-hosted pay-per-token models has no USD system table, so the kit
estimates it from token counts in `system.ai_gateway.usage` times a price map (USD per 1M tokens).
(`system.ai_gateway.external_model_spend` covers external providers only, and names the provider
service rather than the model service, so it isn't used here.)

Queries run through the SQL Statement Execution API against a SQL warehouse (WAREHOUSE_ID).
The principal and service names are sent as named parameters, never pasted into the SQL.

The usage table trails real time by 20 minutes or more, so a short result cache (`cache_ttl`,
off by default; the app sets it) loses nothing and turns repeat page loads into cache hits.
Several principals' usage (the approver view) is read in one statement, not one per principal.
"""
from __future__ import annotations

import fnmatch
import os
import threading
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementParameterListItem

from app.core import statements


class SystemTables:
    def __init__(self, warehouse_id: str | None = None, client: WorkspaceClient | None = None,
                 cache_ttl: float = 0.0):
        self._wh = warehouse_id or os.environ["WAREHOUSE_ID"]
        self._w = client or WorkspaceClient()
        self._ttl = cache_ttl
        self._cache: dict[tuple, tuple[float, dict]] = {}   # (principal, services, window) -> (at, breakdown)
        self._lock = threading.Lock()

    @staticmethod
    def _window_predicate(col: str, window: str) -> str:
        if window == "rolling_30d":
            return f"{col} >= current_timestamp() - INTERVAL 30 DAYS"
        return f"{col} >= date_trunc('month', current_timestamp())"   # month_to_date (default)

    def _per_model(self, principals: list[str], services: list[str], window: str) -> list:
        """Rows of (requester, destination_model, calls, in_tok, out_tok) for the principals."""
        params, p_marks, s_marks = [], [], []
        for i, p in enumerate(principals):
            params.append(StatementParameterListItem(name=f"p{i}", value=p))
            p_marks.append(f":p{i}")
        for i, svc in enumerate(services):
            params.append(StatementParameterListItem(name=f"svc{i}", value=svc))
            s_marks.append(f":svc{i}")
        stmt = f"""
            SELECT requester,
                   destination_model,
                   COUNT(*)                        AS calls,
                   COALESCE(SUM(input_tokens), 0)  AS in_tok,
                   COALESCE(SUM(output_tokens), 0) AS out_tok
            FROM system.ai_gateway.usage
            WHERE requester IN ({", ".join(p_marks) or "NULL"})
              AND {self._window_predicate("event_time", window)}
              AND service_name IN ({", ".join(s_marks) or "NULL"})
            GROUP BY requester, destination_model
            ORDER BY out_tok DESC
        """
        sql_api = self._w.statement_execution
        resp = statements.run(sql_api, self._wh, stmt, params)   # raises unless SUCCEEDED
        return statements.rows(resp, sql_api)

    def token_spend_usd(self, principal: str, services: list[str], window: str, price_map: dict) -> float:
        """Estimated USD for the principal on the tier services: tokens x price map."""
        return self.usage_breakdown(principal, services, window, price_map)["total_usd"]

    def usage_breakdown(self, principal: str, services: list[str], window: str, price_map: dict) -> dict:
        """Per-model usage + estimated $ for a principal on the tier services.

        Returns {"total_usd", "total_in", "total_out", "calls", "models": [{model, calls, in_tok,
        out_tok, usd}]}. Drives the user's usage view, the approver view and notifications.
        """
        return self.usage_breakdowns([principal], services, window, price_map)[principal]

    def cached_breakdown(self, principal: str, services: list[str], window: str) -> dict | None:
        """The cached `usage_breakdown` if it is still fresh, else None (never queries)."""
        if self._ttl <= 0:
            return None
        with self._lock:
            hit = self._cache.get((principal, tuple(sorted(services)), window))
        return hit[1] if hit and time.monotonic() - hit[0] < self._ttl else None

    def usage_breakdowns(self, principals: list[str], services: list[str], window: str,
                         price_map: dict) -> dict[str, dict]:
        """`usage_breakdown` for several principals, in at most one statement."""
        key_svcs = tuple(sorted(services))
        out: dict[str, dict] = {}
        now = time.monotonic()
        with self._lock:
            for p in principals:
                hit = self._cache.get((p, key_svcs, window))
                if hit and now - hit[0] < self._ttl:
                    out[p] = hit[1]
        missing = sorted({p for p in principals if p not in out})
        if missing:
            rows_by: dict[str, list] = {p: [] for p in missing}
            for requester, model, calls, in_tok, out_tok in self._per_model(missing, list(services), window):
                if requester in rows_by:
                    rows_by[requester].append((model, calls, in_tok, out_tok))
            fetched_at = time.monotonic()
            with self._lock:
                for p in missing:
                    out[p] = _summarise(rows_by[p], price_map)
                    if self._ttl > 0:
                        self._cache[(p, key_svcs, window)] = (fetched_at, out[p])
        return out


def _summarise(rows: list, price_map: dict) -> dict:
    models, tot_usd, tot_in, tot_out, tot_calls = [], 0.0, 0, 0, 0
    for model, calls, in_tok, out_tok in rows:
        rate = _price_for(model or "", price_map)
        in_i, out_i, calls_i = int(in_tok or 0), int(out_tok or 0), int(calls or 0)
        usd = (in_i / 1e6) * rate["input"] + (out_i / 1e6) * rate["output"]
        models.append({"model": model or "(unknown)", "calls": calls_i,
                       "in_tok": in_i, "out_tok": out_i, "usd": round(usd, 4)})
        tot_usd += usd
        tot_in += in_i
        tot_out += out_i
        tot_calls += calls_i
    return {"total_usd": round(tot_usd, 4), "total_in": tot_in, "total_out": tot_out,
            "calls": tot_calls, "models": models}


def _price_for(model: str, price_map: dict) -> dict:
    for pattern, rate in price_map.items():
        if pattern != "default" and fnmatch.fnmatch(model, pattern):
            return rate
    return price_map.get("default", {"input": 0.0, "output": 0.0})
