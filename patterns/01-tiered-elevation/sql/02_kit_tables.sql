-- Delta tables backing the approval queue, the audit log, user state and the in-app inbox.
-- Substitute {{catalog}} and {{schema}} to match config/tiers.yaml.

CREATE SCHEMA IF NOT EXISTS {{catalog}}.{{schema}};

CREATE TABLE IF NOT EXISTS {{catalog}}.{{schema}}.approvals (
  request_id    STRING    NOT NULL,
  principal     STRING    NOT NULL,   -- user email / SP id requesting the increase
  from_tier     STRING    NOT NULL,
  to_tier       STRING    NOT NULL,
  spend_usd     DOUBLE,               -- estimated month-to-date spend at request time
  status        STRING    NOT NULL,   -- pending | approved | denied
  approver      STRING,               -- verified approver principal (never the requester)
  reason        STRING,
  requested_at  TIMESTAMP NOT NULL,
  decided_at    TIMESTAMP
) USING DELTA;

CREATE TABLE IF NOT EXISTS {{catalog}}.{{schema}}.tier_audit (
  principal          STRING    NOT NULL,
  old_tier           STRING,
  new_tier           STRING    NOT NULL,   -- same as old_tier for block and request rows
  trigger            STRING    NOT NULL,   -- block | request | approval
  verified_spend_usd DOUBLE,               -- the ceiling (block, approval) or estimated spend (request)
  actor              STRING    NOT NULL,   -- 'system', the requester or the approver
  changed_at         TIMESTAMP NOT NULL
) USING DELTA;

-- Per-user state. Override-group membership is the source of truth for a user's tier
-- (the budget enforces it); this table records whether they have been notified that
-- they are over their ceiling, so the reconcile job notifies once per period.
CREATE TABLE IF NOT EXISTS {{catalog}}.{{schema}}.user_tier (
  principal    STRING    NOT NULL,
  tier         STRING    NOT NULL,   -- entitled tier name (e.g. tier-1/2/3)
  state        STRING    NOT NULL,   -- active | over_pending
  updated_at   TIMESTAMP NOT NULL
) USING DELTA;

-- In-app notification inbox (shown in the app; also mirrored to Slack when configured).
CREATE TABLE IF NOT EXISTS {{catalog}}.{{schema}}.notifications (
  id           STRING    NOT NULL,
  principal    STRING    NOT NULL,   -- recipient (user email)
  kind         STRING    NOT NULL,   -- budget_hit | request_created | approved | denied
  title        STRING,
  body         STRING,
  request_id   STRING,               -- linked approval request, when applicable
  created_at   TIMESTAMP NOT NULL,
  read         BOOLEAN
) USING DELTA;
