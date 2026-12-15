-- Project-based budgets with RBAC roles: system-table queries.
--
-- Under an assumed role the gateway records the ROLE (account group) as the requester and the
-- budget applies the role's override. The human behind a role call is in the audit log
-- (identity_metadata.run_by on ai-gateway queryModel events), joinable on request_id (query 7).
-- Run these in the SQL editor; the :named parameters become widgets.
--
--   :project_group   account group backing the project role, e.g. 'project_alpha'
--   :service_name    model service FQN, e.g. 'my_catalog.shared.project_model_service'
--   :start_ts        window start, e.g. '2026-10-01 00:00:00'
--
-- system.ai_gateway.usage trails real time by ~20 min to a few hours; system.billing.usage by
-- several hours. The budget's own enforcement is faster than both.


-- 1. Project spend, month to date, per role (estimated USD from tokens x price map).
--    Databricks-hosted pay-per-token models have no per-user USD table, so spend is derived from
--    tokens. List prices, USD per 1M tokens at $0.07/DBU (base region, global processing; other
--    regions and clouds differ, see system.billing.list_prices, and in-geo processing adds 10% on
--    most models). Keep in sync with query 7 and pattern 1's config/tiers.example.yaml.
SELECT
  requester                                          AS project_role,
  destination_model,
  COUNT(*)                                           AS calls,
  SUM(input_tokens)                                  AS in_tok,
  SUM(output_tokens)                                 AS out_tok,
  ROUND(
    SUM(input_tokens) / 1e6 *
      CASE WHEN destination_model ILIKE '%fable-5_2%'  THEN 8.00
           WHEN destination_model ILIKE '%fable%'      THEN 10.00
           WHEN destination_model ILIKE '%opus-5_5%'   THEN 4.00
           WHEN destination_model ILIKE '%opus-4_1%'   THEN 15.00
           WHEN destination_model ILIKE '%opus-4'      THEN 15.00
           WHEN destination_model ILIKE '%opus%'       THEN 5.00
           WHEN destination_model ILIKE '%sonnet-5%'   THEN 2.00
           WHEN destination_model ILIKE '%sonnet%'     THEN 3.00
           WHEN destination_model ILIKE '%haiku-5_5%'  THEN 0.50
           WHEN destination_model ILIKE '%haiku%'      THEN 1.00
           ELSE 15.00 END
    + SUM(output_tokens) / 1e6 *
      CASE WHEN destination_model ILIKE '%fable-5_2%'  THEN 40.00
           WHEN destination_model ILIKE '%fable%'      THEN 50.00
           WHEN destination_model ILIKE '%opus-5_5%'   THEN 20.00
           WHEN destination_model ILIKE '%opus-4_1%'   THEN 75.00
           WHEN destination_model ILIKE '%opus-4'      THEN 75.00
           WHEN destination_model ILIKE '%opus%'       THEN 25.00
           WHEN destination_model ILIKE '%sonnet-5%'   THEN 10.00
           WHEN destination_model ILIKE '%sonnet%'     THEN 15.00
           WHEN destination_model ILIKE '%haiku-5_5%'  THEN 2.50
           WHEN destination_model ILIKE '%haiku%'      THEN 5.00
           ELSE 75.00 END
  , 4)                                               AS est_usd
FROM system.ai_gateway.usage
WHERE requester_type = 'USER_GROUP'
  AND event_time >= date_trunc('month', current_timestamp())
GROUP BY ALL
ORDER BY project_role, est_usd DESC;


-- 2. Request-level log for one project role (who / what / when / status).
--    requester = the role; the human is NOT in this table (see query 4).
SELECT
  event_time, requester, requester_type, service_name, service_tags,
  destination_model, api_type, status_code,
  input_tokens, output_tokens, total_tokens,
  request_tags, user_agent, ip_address, request_id
FROM system.ai_gateway.usage
WHERE requester = :project_group
  AND event_time >= :start_ts
ORDER BY event_time DESC;


-- 3. Personal vs project usage on a service: one row per requester type.
--    USER_GROUP rows are project (role) usage; the rest is personal usage.
SELECT
  requester_type,
  requester,
  COUNT(*)            AS calls,
  SUM(total_tokens)   AS tokens,
  MIN(event_time)     AS first_call,
  MAX(event_time)     AS last_call
FROM system.ai_gateway.usage
WHERE service_name = :service_name
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY requester_type, tokens DESC;


-- 4. Who is acting under a project role (the human behind the role), from the audit log.
--    Events made under a role carry run_by (the person or SP) and run_as (the role). The
--    gateway's own token check (accounts.oidcTokenAuthorization) has run_as only, so it is
--    excluded here. model_calls counts gateway model calls (ai-gateway queryModel); for tokens
--    and spend per person, use query 7.
SELECT
  identity_metadata.run_as                AS project_role,
  identity_metadata.run_by                AS actual_principal,
  COUNT_IF(service_name = 'ai-gateway' AND action_name = 'queryModel') AS model_calls,
  COUNT(*)                                AS events,
  COUNT_IF(action_name = 'authzEval')     AS gateway_authz_checks,
  MIN(event_time)                         AS first_seen,
  MAX(event_time)                         AS last_seen
FROM system.access.audit
WHERE identity_metadata.run_as = :project_group
  AND identity_metadata.run_by IS NOT NULL
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY events DESC;


-- 5. Gateway activity under a role, by action (token checks, authz checks, tag lookups).
--    listEntityTagAssignments on the model service is the gateway reading its tags (how budget
--    tag filters are matched); authzEval is the check on the model behind the service.
SELECT
  service_name, action_name,
  identity_metadata.run_as,
  COALESCE(identity_metadata.run_by, '<null>')  AS run_by,
  response.status_code,
  COUNT(*)                                      AS n,
  MIN(event_time)                               AS first_seen,
  MAX(event_time)                               AS last_seen
FROM system.access.audit
WHERE identity_metadata.run_as = :project_group
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY first_seen;


-- 6. Detail of the gateway's authz checks and tag lookups under a role.
--    request_params.principal on authzEval shows which identity the destination model was
--    checked against (observed: the human, not the role).
SELECT
  event_time, action_name,
  identity_metadata.run_as, identity_metadata.run_by,
  response.status_code,
  request_params.entity_name                  AS model_service_tags_read,
  request_params.principal                    AS authz_principal,
  substr(request_params.actions, 1, 300)      AS actions
FROM system.access.audit
WHERE identity_metadata.run_as = :project_group
  AND action_name IN ('authzEval', 'listEntityTagAssignments')
  AND event_time >= :start_ts
ORDER BY event_time;


-- 7. Per-person split of a project's usage (exact).
--    Each gateway call writes an audit event (service_name 'ai-gateway', action 'queryModel')
--    whose request_id equals system.ai_gateway.usage.request_id. The audit event holds the person
--    or service principal (run_by); the usage row holds the tokens. Join them on request_id.
--    - Observed behaviour, not yet in the public audit log reference: the queryModel event (its
--      name, fields or the shared request_id) may change. Watch for '<no audit match>' rows.
--    - Audit trails real time by ~15 minutes to over an hour and can arrive out of order; usage
--      by ~20 minutes to a few hours. Recent rows without an audit event yet show as
--      '<audit pending>'; older ones as '<no audit match>' (worth investigating).
--    - The audit side is bounded with a one-day margin (event_date for pruning, event_time for
--      the window), so a session time zone ahead of UTC doesn't drop rows near the window start.
--    - One audit row is kept per request_id, so a redelivered event can't double-count a call.
--    - calls counts successful calls; failed_calls counts rejected ones (for example budget
--      blocks), which carry no tokens.
--    - Prices are list prices in USD per 1M tokens and must match query 1 and pattern 1's price
--      map. Models that match no pattern use the highest rate (Opus 4/4.1), which overstates
--      rather than understates spend.
WITH u AS (
  SELECT request_id, event_time, requester, destination_model, status_code,
         input_tokens, output_tokens, total_tokens
  FROM system.ai_gateway.usage
  WHERE requester = :project_group
    AND requester_type = 'USER_GROUP'
    AND event_time >= :start_ts
),
a AS (
  SELECT request_id, identity_metadata.run_by AS run_by
  FROM system.access.audit
  WHERE service_name = 'ai-gateway'
    AND action_name = 'queryModel'
    AND event_date >= date_sub(to_date(:start_ts), 1)                 -- partition pruning
    AND event_time >= CAST(:start_ts AS TIMESTAMP) - INTERVAL 1 DAY
    AND request_id IN (SELECT request_id FROM u)                     -- only this role's calls
  QUALIFY ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY event_time) = 1
)
SELECT
  u.requester                                        AS project_role,
  CASE WHEN a.run_by IS NOT NULL THEN a.run_by
       WHEN u.event_time >= current_timestamp() - INTERVAL 3 HOURS THEN '<audit pending>'
       ELSE '<no audit match>' END                   AS actual_principal,
  COUNT_IF(u.status_code < 400)                      AS calls,
  COUNT_IF(u.status_code >= 400)                     AS failed_calls,
  SUM(u.total_tokens)                                AS tokens,
  ROUND(SUM(
    COALESCE(u.input_tokens, 0) / 1e6 *
      CASE WHEN u.destination_model ILIKE '%fable-5_2%'  THEN 8.00
           WHEN u.destination_model ILIKE '%fable%'      THEN 10.00
           WHEN u.destination_model ILIKE '%opus-5_5%'   THEN 4.00
           WHEN u.destination_model ILIKE '%opus-4_1%'   THEN 15.00
           WHEN u.destination_model ILIKE '%opus-4'      THEN 15.00
           WHEN u.destination_model ILIKE '%opus%'       THEN 5.00
           WHEN u.destination_model ILIKE '%sonnet-5%'   THEN 2.00
           WHEN u.destination_model ILIKE '%sonnet%'     THEN 3.00
           WHEN u.destination_model ILIKE '%haiku-5_5%'  THEN 0.50
           WHEN u.destination_model ILIKE '%haiku%'      THEN 1.00
           ELSE 15.00 END
    + COALESCE(u.output_tokens, 0) / 1e6 *
      CASE WHEN u.destination_model ILIKE '%fable-5_2%'  THEN 40.00
           WHEN u.destination_model ILIKE '%fable%'      THEN 50.00
           WHEN u.destination_model ILIKE '%opus-5_5%'   THEN 20.00
           WHEN u.destination_model ILIKE '%opus-4_1%'   THEN 75.00
           WHEN u.destination_model ILIKE '%opus-4'      THEN 75.00
           WHEN u.destination_model ILIKE '%opus%'       THEN 25.00
           WHEN u.destination_model ILIKE '%sonnet-5%'   THEN 10.00
           WHEN u.destination_model ILIKE '%sonnet%'     THEN 15.00
           WHEN u.destination_model ILIKE '%haiku-5_5%'  THEN 2.50
           WHEN u.destination_model ILIKE '%haiku%'      THEN 5.00
           ELSE 75.00 END
  ), 4)                                              AS est_usd
FROM u
LEFT JOIN a USING (request_id)
GROUP BY ALL
ORDER BY est_usd DESC;


-- 8. Billing (DBUs) for gateway usage, by run_as / run_by.
--    Not yet verified against live rows: confirms whether billing attributes role usage to the
--    role (run_as) and still keeps the human (run_by). If it returns nothing, drop the
--    ai_gateway IS NOT NULL filter and inspect usage_metadata.
SELECT
  usage_date,
  identity_metadata.run_as,
  identity_metadata.run_by,
  usage_metadata.ai_gateway,
  custom_tags,
  sku_name,
  ROUND(SUM(usage_quantity), 4)  AS dbus,
  usage_unit
FROM system.billing.usage
WHERE usage_date >= to_date(:start_ts)
  AND usage_metadata.ai_gateway IS NOT NULL
GROUP BY ALL
ORDER BY usage_date DESC, dbus DESC;


-- 9. Failed calls for a role (budget blocks, access errors).
--    Not yet verified that 403 budget blocks are logged here; 400 "Invoker principal not found"
--    calls were NOT logged in either usage or audit.
SELECT event_time, requester, service_name, status_code, api_type, request_id
FROM system.ai_gateway.usage
WHERE requester = :project_group
  AND status_code >= 400
  AND event_time >= :start_ts
ORDER BY event_time DESC;
