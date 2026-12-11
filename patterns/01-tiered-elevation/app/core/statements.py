"""Run a SQL statement through the Statement Execution API and insist that it succeeded.

`execute_statement` returns normally for a FAILED or CANCELED statement, and for one that is
still PENDING / RUNNING when `wait_timeout` expires. Reading `result` off such a response gives
"no rows", which would turn a failed write into silent data loss and a failed read into a wrong
answer (for example "no open request"). So every statement goes through `run`: it waits for a
terminal state and raises `StatementFailed` unless the state is SUCCEEDED.
"""
from __future__ import annotations

import time

WAIT_TIMEOUT = "50s"          # server-side wait per call (the API maximum)
MAX_WAIT_SECONDS = 300        # total wait, e.g. while a stopped warehouse starts
POLL_SECONDS = 2


class StatementFailed(RuntimeError):
    """The statement did not reach SUCCEEDED."""


def _state(resp) -> str:
    st = getattr(resp, "status", None)
    state = getattr(st, "state", None)
    return getattr(state, "value", state) or "UNKNOWN"


def _error(resp) -> str:
    err = getattr(getattr(resp, "status", None), "error", None)
    return getattr(err, "message", None) or ""


def run(sql_api, warehouse_id: str, statement: str, parameters=None,
        max_wait: float = MAX_WAIT_SECONDS, poll: float = POLL_SECONDS):
    """Execute `statement` and return the response once it has SUCCEEDED; raise otherwise."""
    resp = sql_api.execute_statement(warehouse_id=warehouse_id, statement=statement,
                                     parameters=parameters, wait_timeout=WAIT_TIMEOUT)
    deadline = time.monotonic() + max_wait
    while _state(resp) in ("PENDING", "RUNNING"):
        sid = getattr(resp, "statement_id", None)
        if not sid or time.monotonic() >= deadline:
            if sid:
                try:
                    sql_api.cancel_execution(sid)
                except Exception:
                    pass
            raise StatementFailed(f"statement still {_state(resp)} after {max_wait:.0f}s (canceled)")
        time.sleep(poll)
        resp = sql_api.get_statement(sid)
    state = _state(resp)
    if state != "SUCCEEDED":
        raise StatementFailed(f"statement {state}: {_error(resp) or 'no error message'}")
    return resp


def rows(resp, sql_api=None) -> list:
    """All result rows of a succeeded statement (empty for a statement without output).

    The API returns large results in chunks. With `sql_api` given, every further chunk is
    fetched (`next_chunk_index`); without it, a result that has more chunks raises instead of
    being cut short silently.
    """
    result = getattr(resp, "result", None)
    out = list((getattr(result, "data_array", None) if result else None) or [])
    nxt = getattr(result, "next_chunk_index", None) if result else None
    while nxt is not None:
        if sql_api is None:
            raise StatementFailed("result has more chunks; pass sql_api to read them all")
        chunk = sql_api.get_statement_result_chunk_n(resp.statement_id, nxt)
        out.extend(getattr(chunk, "data_array", None) or [])
        nxt = getattr(chunk, "next_chunk_index", None)
    return out


def affected_rows(resp) -> int:
    """Rows changed by a succeeded UPDATE / DELETE / MERGE (its `num_affected_rows` output).

    Returns 0 when the count is missing, so a caller that acts only on "a row changed" fails
    closed.
    """
    data = rows(resp)
    cols = getattr(getattr(getattr(resp, "manifest", None), "schema", None), "columns", None) or []
    idx = next((i for i, c in enumerate(cols) if getattr(c, "name", None) == "num_affected_rows"), 0)
    try:
        return int(data[0][idx])
    except (IndexError, TypeError, ValueError):
        return 0
