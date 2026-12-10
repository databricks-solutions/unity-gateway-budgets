"""Read client for the Unity Gateway usage system table.

Per-user spend on Databricks-hosted pay-per-token models has no USD system table, so the kit
estimates it from token counts in `system.ai_gateway.usage` times a price map (USD per 1M tokens).
(`system.ai_gateway.external_model_spend` covers external providers only, and names the provider
service rather than the model service, so it isn't used here.)

Queries run through the SQL Statement Execution API against a SQL warehouse (WAREHOUSE_ID).
The principal and service names are sent as named parameters, never pasted into the SQL.
"""
from __future__ import annotations

import fnmatch
import os

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementParameterListItem


class SystemTables:
    def __init__(self, warehouse_id: str | None = None, client: WorkspaceClient | None = None):
        self._wh = warehouse_id or os.environ["WAREHOUSE_ID"]
        self._w = client or WorkspaceClient()

    @staticmethod
    def _window_predicate(col: str, window: str) -> str:
        if window == "rolling_30d":
            return f"{col} >= current_timestamp() - INTERVAL 30 DAYS"
        return f"{col} >= date_trunc('month', current_timestamp())"   # month_to_date (default)

    def _per_model(self, principal: str, services: list[str], window: str) -> list:
        """Rows of (destination_model, calls, in_tok, out_tok) for the principal on the services."""
        params = [StatementParameterListItem(name="principal", value=principal)]
        markers = []
        for i, svc in enumerate(services):
            params.append(StatementParameterListItem(name=f"svc{i}", value=svc))
            markers.append(f":svc{i}")
        stmt = f"""
            SELECT destination_model,
                   COUNT(*)                        AS calls,
                   COALESCE(SUM(input_tokens), 0)  AS in_tok,
                   COALESCE(SUM(output_tokens), 0) AS out_tok
            FROM system.ai_gateway.usage
            WHERE requester = :principal
              AND {self._window_predicate("event_time", window)}
              AND service_name IN ({", ".join(markers) or "NULL"})
            GROUP BY destination_model
            ORDER BY out_tok DESC
        """
        resp = self._w.statement_execution.execute_statement(
            warehouse_id=self._wh, statement=stmt, parameters=params, wait_timeout="50s"
        )
        return (resp.result.data_array if resp.result else None) or []

    def token_spend_usd(self, principal: str, services: list[str], window: str, price_map: dict) -> float:
        """Estimated USD for the principal on the tier services: tokens x price map."""
        return self.usage_breakdown(principal, services, window, price_map)["total_usd"]

    def usage_breakdown(self, principal: str, services: list[str], window: str, price_map: dict) -> dict:
        """Per-model usage + estimated $ for a principal on the tier services.

        Returns {"total_usd", "total_in", "total_out", "calls", "models": [{model, calls, in_tok,
        out_tok, usd}]}. Drives the user's usage view, the approver view and notifications.
        """
        models, tot_usd, tot_in, tot_out, tot_calls = [], 0.0, 0, 0, 0
        for model, calls, in_tok, out_tok in self._per_model(principal, services, window):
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
