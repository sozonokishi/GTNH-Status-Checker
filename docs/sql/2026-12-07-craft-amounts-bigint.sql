-- 2026-12-07: unblock the craft feed and trim sub-items to 2 days.
-- Run by the owner in the Supabase SQL editor, ONE STEP AT A TIME, sharing each step's result.
-- Backup taken first: ~\gtnh-backups\crafts-subitems-2026-12.dump (verified 2026-12-07, see docs/db-changes.md).
--
-- Why: since ~11:18 UTC every /update-crafts post gets HTTP 400, because a craft amount passed 2^31
-- (Mutated Living Solder, ~1e9 mB and rising). The amount columns are INTEGER and the server refuses
-- anything bigger. This widens them to BIGINT; the matching server change raises the limit.
--
-- Order: trim first, so the type change rewrites the small table (also hands the freed space back,
-- like VACUUM FULL), then widen, then read back. Inventory tables are not touched; inventory keeps working.
-- The old server code keeps working with BIGINT columns (it still refuses big amounts until the new code ships).

-- ===== STEP 1: read-only checks (change nothing) ==========================================
SELECT table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema = 'public' AND column_name IN ('remaining_size', 'pending_size', 'active_size')
ORDER BY table_name;
-- expect: 3 rows, all "integer"

SELECT relname AS table_name, pg_size_pretty(pg_total_relation_size(relid)) AS total_size, n_live_tup AS approx_rows
FROM pg_stat_user_tables
WHERE relname IN ('crafts', 'pending_items', 'active_items')
ORDER BY relname;

SELECT
  (SELECT count(*) FROM pending_items WHERE created_time <  (now() AT TIME ZONE 'UTC') - interval '2 days') AS pending_to_delete,
  (SELECT count(*) FROM pending_items WHERE created_time >= (now() AT TIME ZONE 'UTC') - interval '2 days') AS pending_to_keep,
  (SELECT count(*) FROM active_items  WHERE created_time <  (now() AT TIME ZONE 'UTC') - interval '2 days') AS active_to_delete,
  (SELECT count(*) FROM active_items  WHERE created_time >= (now() AT TIME ZONE 'UTC') - interval '2 days') AS active_to_keep;
-- Anything that depends on these columns (a view, a rule) would make the type change fail (cleanly). Expect 0 rows:
SELECT view_schema, view_name, table_name, column_name FROM information_schema.view_column_usage
WHERE table_schema = 'public' AND column_name IN ('remaining_size', 'pending_size', 'active_size');
-- Stop here and share the results.

-- ===== STEP 2: trim sub-items older than 2 days (IRREVERSIBLE except from the backup) ======
-- Crafts themselves stay (14 days); old crafts will show no sub-items. Owner-approved 2026-12-06.
-- Each run deletes at most 200,000 rows, so none runs long, and shows how many it deleted.
-- Run the first one again and again until it shows deleted = 0, then the same with the second.
-- Rows newer than 2 days are never touched (the created_time condition).
WITH d AS (DELETE FROM pending_items WHERE id IN (
  SELECT id FROM pending_items
  WHERE created_time < (now() AT TIME ZONE 'UTC') - interval '2 days'
  LIMIT 200000) RETURNING 1)
SELECT count(*) AS deleted FROM d;

WITH d AS (DELETE FROM active_items WHERE id IN (
  SELECT id FROM active_items
  WHERE created_time < (now() AT TIME ZONE 'UTC') - interval '2 days'
  LIMIT 200000) RETURNING 1)
SELECT count(*) AS deleted FROM d;

-- ===== STEP 3: widen the amount columns to BIGINT ==========================================
-- Run these lines TOGETHER as one execution: select BEGIN through COMMIT and run.
-- Each ALTER rewrites its table under a brief exclusive lock. SET LOCAL lock_timeout (valid inside this
-- transaction only, so it can't get lost on another pooled connection) makes it give up after 5 s instead of
-- queueing behind, and blocking, other queries. On a timeout nothing is changed (all three are one transaction):
-- just run the block again. Craft posts are failing anyway until this and the server change are done.
BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE crafts        ALTER COLUMN remaining_size TYPE bigint;
ALTER TABLE pending_items ALTER COLUMN pending_size   TYPE bigint;
ALTER TABLE active_items  ALTER COLUMN active_size    TYPE bigint;
COMMIT;

-- then, separately (refreshes the planner's statistics; takes a few seconds):
ANALYZE crafts, pending_items, active_items;

-- ===== STEP 4: readback ===================================================================
SELECT table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema = 'public' AND column_name IN ('remaining_size', 'pending_size', 'active_size')
ORDER BY table_name;
-- expect: 3 rows, all "bigint"

SELECT relname AS table_name, pg_size_pretty(pg_total_relation_size(relid)) AS total_size, n_live_tup AS approx_rows
FROM pg_stat_user_tables
WHERE relname IN ('crafts', 'pending_items', 'active_items')
ORDER BY relname;

SELECT (SELECT count(*) FROM crafts) AS crafts,
       (SELECT count(*) FROM pending_items) AS pending_items,
       (SELECT count(*) FROM active_items) AS active_items,
       (SELECT min(created_time) FROM pending_items) AS oldest_pending,
       (SELECT min(created_time) FROM active_items) AS oldest_active;
-- expect: oldest sub-item about 2 days old; crafts count unchanged from step 1 (apart from normal 14-day cleanup)
-- Note: nothing in the code keeps sub-items at 2 days yet (that ships with the dashboard backend), so they grow back
-- until then, by roughly 60k pending rows a day.

-- ===== ROLLBACK (only if needed) ===========================================================
-- Widening is safe to keep; narrowing back only works while every value fits in an integer:
--   ALTER TABLE crafts ALTER COLUMN remaining_size TYPE integer;   (and likewise for the other two)
-- Trimmed rows come back only from the backup (see the restore hazards in docs/db-changes.md).
