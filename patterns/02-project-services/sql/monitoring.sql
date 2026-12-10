-- Monitoring queries for the project-services budget pattern.
--
-- Every project model service carries the tag project=<id>, and the caller recorded in
-- system.ai_gateway.usage is always the real user or service principal. So project totals and
-- per-person splits come straight from the usage table: no join to the audit log is needed.
--
-- Run in the SQL editor; :named parameters become widgets.
--   :project      project ID, e.g. '0421'
--   :start_ts     window start, e.g. '2026-12-01 00:00:00'
--
-- Freshness: usage records are typically available within an hour. External spend is aggregated
-- per hour (in testing, an hour's rows appeared about 10 minutes after it ended). Budget
-- enforcement uses its own near-real-time estimate and is faster than these tables. For a
-- budget's authoritative status, use the account console or the Get budget spend status API.
-- If your project tag key isn't 'project', replace service_tags['project'] and
-- endpoint_tags['project'] below.


-- 1. Month to date, per project and model service: calls and tokens.
SELECT
  service_tags['project']            AS project,
  service_name,
  destination_model,
  COUNT(*)                           AS calls,
  COUNT_IF(status_code >= 400)       AS failed_calls,
  SUM(input_tokens)                  AS input_tokens,
  SUM(output_tokens)                 AS output_tokens,
  SUM(token_details.cache_read_input_tokens) AS cache_read_tokens
FROM system.ai_gateway.usage
WHERE service_type = 'MODEL_SERVICE'
  AND service_tags['project'] IS NOT NULL
  AND event_time >= date_trunc('month', current_timestamp())
GROUP BY ALL
ORDER BY project, output_tokens DESC;


-- 2. Who is spending inside one project (the person, not a role).
SELECT
  requester,
  requester_type,
  service_name,
  COUNT(*)              AS calls,
  SUM(input_tokens)     AS input_tokens,
  SUM(output_tokens)    AS output_tokens,
  MAX(event_time)       AS last_call
FROM system.ai_gateway.usage
WHERE service_tags['project'] = :project
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY output_tokens DESC;


-- 3. Failed calls per project and caller, by status code. Budget blocks surface as HTTP 4xx
--    with a message naming the budget. Check against a known block in your pilot before you
--    rely on this for alerting.
SELECT
  service_tags['project']  AS project,
  requester,
  status_code,
  COUNT(*)                 AS calls,
  MIN(event_time)          AS first_seen,
  MAX(event_time)          AS last_seen
FROM system.ai_gateway.usage
WHERE service_tags['project'] IS NOT NULL
  AND status_code >= 400
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY last_seen DESC;


-- 4. Calls on services that look like project services but carry no project tag
--    (they would escape every project budget). Adjust the name pattern to your convention.
SELECT
  service_name,
  service_tags,
  COUNT(*)          AS calls,
  MAX(event_time)   AS last_call
FROM system.ai_gateway.usage
WHERE service_type = 'MODEL_SERVICE'
  AND service_name LIKE '%.prj-%'
  AND (service_tags IS NULL OR service_tags['project'] IS NULL)
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY calls DESC;


-- 5. Direct calls to model provider services (these bypass every model-service budget).
--    Expect only the platform team and automation here.
SELECT
  service_name,
  requester,
  COUNT(*)          AS calls,
  MAX(event_time)   AS last_call
FROM system.ai_gateway.usage
WHERE service_type = 'MODEL_PROVIDER_SERVICE'
  AND event_time >= :start_ts
GROUP BY ALL
ORDER BY calls DESC;


-- 6. Estimated external-provider spend (USD, hourly), month to date, per project and person.
--    In this table usage_metadata.endpoint_name is the model PROVIDER service that served the
--    request, even when the call came through a project's model service. The model service's
--    tags are in custom_tags.endpoint_tags, so split by those. A row without a project tag is a
--    direct call to the provider service, which bypasses every project budget (compare query 5),
--    or a call through an untagged model service (compare query 4).
--    Spend is priced at the provider's list price for the exact model ID, so a regional inference
--    profile (for example Bedrock us.*) is priced at its regional rate.
SELECT
  custom_tags.endpoint_tags['project']  AS project,
  usage_metadata.endpoint_name          AS provider_service,
  usage_metadata.model                  AS model,
  identity_metadata.run_by              AS requester,
  ROUND(SUM(usage_quantity), 2)         AS est_usd
FROM system.ai_gateway.external_model_spend
WHERE usage_start_time >= date_trunc('month', current_timestamp())
GROUP BY ALL
ORDER BY project NULLS FIRST, est_usd DESC;
