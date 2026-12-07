-- 2026-12-07 B1: groundwork for the dashboard backend. Run by the owner in the Supabase SQL editor.
-- Nothing here deletes or rewrites data. Every change is additive and safe with the code that is live now
-- (4f6489f): new columns are nullable and unused until later code fills them, and indexes only speed reads up.
--
-- What and why:
--   1. Indexes on pending_items(created_time) and active_items(created_time): B2 adds an automatic trim that keeps
--      sub-items for 2 days (SUBITEM_RETENTION_DAYS). Without these, that trim would scan the whole table on
--      every craft post (every minute).
--   2. item_key on crafts / pending_items / active_items (owner decision 2026-12-07: item_key is the unique id
--      everywhere; labels are display only). Filled by B2 from the name/damage the script already sends.
--      Old rows stay NULL; the dashboard falls back to the label for them.
--   3. plain_label on inventory_items: the label with Minecraft colour codes (e.g. "§5") removed, for search
--      and sort (B4). Filled on every inventory upload, so every row has it within 5 minutes of that deploy.
--   Requirements this creates for later code (from review):
--     - B2 must check each item's name/damage before building item_key and skip just that entry (or store NULL)
--       if the key would be invalid or over 320, so one odd item can't fail the whole post.
--     - Craft keys will be name:damage (CPU stacks never carry the NBT tag) and fluid crafts arrive as fluid-drop
--       items, so they won't always equal inventory keys; B2 decides the matching rule.
--   Not needed after all: an index on crafts(final_label, created_time). The stuck lookup already uses the
--   existing idx_crafts_created_time (it only looks at the last 70 seconds, a handful of rows): 0.1 ms in
--   EXPLAIN ANALYZE on a restored copy of the live data, once table statistics existed (live keeps them current).
--
-- Dry run 2026-12-07 on that restored copy: both runs of step 2 succeeded (the second changed nothing), the
-- readback matched, the B2 trim query used the new index, and the live code (4f6489f) still wrote craft posts
-- and inventory uploads normally, leaving the new columns NULL.
--
-- Tip: the editor shows only the LAST result of a run, so run the read-only queries one at a time.

-- ===== STEP 1: read-only checks ============================================================
-- (a) existing indexes on the three craft tables: expect pkeys + idx_crafts_created_time,
--     idx_pending_items_craft_id, idx_active_items_craft_id, and NO created_time index on the sub-item tables
SELECT tablename, indexname, indexdef FROM pg_indexes
WHERE schemaname = 'public' AND tablename IN ('crafts', 'pending_items', 'active_items')
ORDER BY tablename, indexname;

-- (b) the new columns must not exist yet: expect 0 rows
SELECT table_name, column_name FROM information_schema.columns
WHERE table_schema = 'public'
  AND ((table_name IN ('crafts', 'pending_items', 'active_items') AND column_name = 'item_key')
    OR (table_name = 'inventory_items' AND column_name = 'plain_label'));

-- ===== STEP 2: the changes (select from the first BEGIN to the last COMMIT and run as ONE execution) ======
-- Two separate transactions, each all-or-nothing:
--   A) the craft tables, locked in the same order the app uses (crafts, then pending_items, then active_items),
--      so it can't deadlock with a craft post that is running at that moment;
--   B) inventory_items on its own, so waiting for an inventory chunk never holds up the craft tables.
-- Locks are momentary: adding a nullable column is instant (no rewrite), and each index builds on a small table
-- (~58k and ~13k rows since the trim) in well under a second, blocking only writes to that table meanwhile.
-- If you see "canceling statement due to lock timeout" or "deadlock detected": nothing from that transaction
-- was changed. Run  ROLLBACK;  once on its own, then run this whole step again (it skips what already exists).
BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE crafts        ADD COLUMN IF NOT EXISTS item_key VARCHAR(320);
ALTER TABLE pending_items ADD COLUMN IF NOT EXISTS item_key VARCHAR(320);
CREATE INDEX IF NOT EXISTS idx_pending_items_created_time ON pending_items (created_time);
ALTER TABLE active_items  ADD COLUMN IF NOT EXISTS item_key VARCHAR(320);
CREATE INDEX IF NOT EXISTS idx_active_items_created_time  ON active_items (created_time);
COMMIT;

BEGIN;
SET LOCAL lock_timeout = '5s';
-- TEXT, not VARCHAR(255): a derived value must never be able to overflow and block every upload
ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS plain_label TEXT;
COMMIT;

-- ===== STEP 3: readback (one query at a time) ===============================================
-- (a) expect 4 rows: item_key on the three craft tables (character varying, 320, nullable YES) and
--     plain_label on inventory_items (text, empty length, nullable YES)
SELECT table_name, column_name, data_type, character_maximum_length, is_nullable FROM information_schema.columns
WHERE table_schema = 'public'
  AND ((table_name IN ('crafts', 'pending_items', 'active_items') AND column_name = 'item_key')
    OR (table_name = 'inventory_items' AND column_name = 'plain_label'))
ORDER BY table_name;

-- (b) expect 2 rows, and check each indexdef ends in "(created_time)" (IF NOT EXISTS would silently keep an
--     older index of the same name with a different definition)
SELECT tablename, indexname, indexdef FROM pg_indexes
WHERE schemaname = 'public' AND indexname IN ('idx_pending_items_created_time', 'idx_active_items_created_time');

-- ===== ROLLBACK (only if ever needed; harmless to leave in place) ============================
-- DROP INDEX IF EXISTS idx_pending_items_created_time; DROP INDEX IF EXISTS idx_active_items_created_time;
-- ALTER TABLE crafts DROP COLUMN IF EXISTS item_key;  (likewise pending_items, active_items)
-- ALTER TABLE inventory_items DROP COLUMN IF EXISTS plain_label;
-- Once later code (B2/B4) uses these columns, dropping one makes every craft post or inventory upload fail:
-- revert that code first, then drop.
--
-- After running: add a line to the log table in docs/db-changes.md (Claude does this from your readback).
