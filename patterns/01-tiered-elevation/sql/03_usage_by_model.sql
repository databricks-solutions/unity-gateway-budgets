-- Query backing the app's live "usage by model" view (app/core/systables.py :: usage_breakdown).
-- Per-user, month-to-date usage on the shared common endpoint, with estimated $ from the
-- price map in config/tiers.example.yaml (list price, USD per 1M tokens at $0.07/DBU, global
-- processing; keep the two in sync). Change the requester.
SELECT
  destination_model,
  COUNT(*)                                          AS calls,
  COALESCE(SUM(input_tokens), 0)                    AS in_tok,
  COALESCE(SUM(output_tokens), 0)                   AS out_tok,
  ROUND(
    COALESCE(SUM(input_tokens), 0) / 1e6 *
      CASE WHEN destination_model ILIKE '%fable-5_2%'   THEN 8.00
           WHEN destination_model ILIKE '%fable%'       THEN 10.00
           WHEN destination_model ILIKE '%opus-5_5%'    THEN 4.00
           WHEN destination_model ILIKE '%opus-4_1%'    THEN 15.00
           WHEN destination_model ILIKE '%opus-4'       THEN 15.00
           WHEN destination_model ILIKE '%opus%'        THEN 5.00
           WHEN destination_model ILIKE '%sonnet-5%'    THEN 2.00
           WHEN destination_model ILIKE '%sonnet%'      THEN 3.00
           WHEN destination_model ILIKE '%haiku-5_5%'   THEN 0.50
           WHEN destination_model ILIKE '%haiku%'       THEN 1.00
           ELSE 15.00 END
    + COALESCE(SUM(output_tokens), 0) / 1e6 *
      CASE WHEN destination_model ILIKE '%fable-5_2%'   THEN 40.00
           WHEN destination_model ILIKE '%fable%'       THEN 50.00
           WHEN destination_model ILIKE '%opus-5_5%'    THEN 20.00
           WHEN destination_model ILIKE '%opus-4_1%'    THEN 75.00
           WHEN destination_model ILIKE '%opus-4'       THEN 75.00
           WHEN destination_model ILIKE '%opus%'        THEN 25.00
           WHEN destination_model ILIKE '%sonnet-5%'    THEN 10.00
           WHEN destination_model ILIKE '%sonnet%'      THEN 15.00
           WHEN destination_model ILIKE '%haiku-5_5%'   THEN 2.50
           WHEN destination_model ILIKE '%haiku%'       THEN 5.00
           ELSE 75.00 END
  , 4)                                              AS est_usd
FROM system.ai_gateway.usage
WHERE requester = 'user@example.com'   -- set to the principal you want to inspect
  AND event_time >= date_trunc('month', current_timestamp())
  AND service_name IN ('main.shared.common_tier_model_service')
GROUP BY destination_model
ORDER BY out_tok DESC;
