-- 2026-12-07 B2: two NEW tables for the craft feed. Run by the owner in the Supabase SQL editor, BEFORE deploying B2.
-- Nothing existing is changed: no ALTER, no DELETE, no lock on crafts / pending_items / active_items.
-- (If this is skipped, the app's create_all() makes the same tables on start-up; running it by hand first means we
--  see and check them instead of finding out from the logs. Same DDL as SQLAlchemy generates for models.py.)
--
--   feed_status       one row per base: when the game last posted crafts (even with no busy CPU), which batch that
--                     post wrote, and how many CPUs it had to skip and why. Lets the dashboard say "feed stopped".
--   completed_crafts  a craft present in one post and gone from the next (finished OR cancelled; the game can't
--                     tell). Written by the app, trimmed to 14 days by the app.
--
-- Tip: the editor shows only the LAST result of a run, so run the read-only queries one at a time.

-- ===== STEP 1: read-only checks ============================================================
-- (a) the new tables must not exist yet: expect 0 rows
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'public' AND table_name IN ('feed_status', 'completed_crafts');

-- (b) does the live database use row level security on the existing tables? (decides STEP 3)
SELECT relname, relrowsecurity FROM pg_class
WHERE relnamespace = 'public'::regnamespace AND relname IN ('crafts', 'pending_items', 'active_items', 'inventory_items');

-- ===== STEP 2: create (select from BEGIN to COMMIT and run as ONE execution) ================
-- New, empty tables: instant, and no other table is touched. Safe to run again (IF NOT EXISTS).
BEGIN;
SET LOCAL lock_timeout = '5s';
CREATE TABLE IF NOT EXISTS feed_status (
    base_id             INTEGER NOT NULL,
    last_craft_post_at  TIMESTAMP WITHOUT TIME ZONE,
    last_craft_batch_id INTEGER,
    last_skipped_count  INTEGER NOT NULL,
    last_skipped_json   TEXT,
    PRIMARY KEY (base_id)
);
CREATE TABLE IF NOT EXISTS completed_crafts (
    id                  SERIAL NOT NULL,
    base_id             INTEGER NOT NULL,
    output_label        VARCHAR(255) NOT NULL,
    item_key            VARCHAR(320),
    last_remaining_size BIGINT NOT NULL,
    completed_at        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS ix_completed_crafts_completed_at ON completed_crafts (completed_at);
-- the one row the app updates on every post; made here so two overlapping first posts can't both try to create it
INSERT INTO feed_status (base_id, last_skipped_count) VALUES (1, 0) ON CONFLICT (base_id) DO NOTHING;
COMMIT;

-- ===== STEP 3 (only if STEP 1b showed relrowsecurity = true): match the existing tables =====
-- Row level security does not restrict a table's OWNER. Tables made in the SQL editor are owned by "postgres", and
-- the app connects as postgres (Session pooler user postgres.<project>), so this changes nothing for the app; it only
-- keeps the new tables as closed to Supabase's public Data API as the existing ones. Check (c) below confirms the owner.
-- If the owner is NOT the role the app uses, do not run this step; ask first.
-- ALTER TABLE feed_status      ENABLE ROW LEVEL SECURITY;
-- ALTER TABLE completed_crafts ENABLE ROW LEVEL SECURITY;

-- ===== STEP 4: readback (run one at a time) ================================================
-- (a) columns: expect 5 rows for feed_status and 6 for completed_crafts, types as in STEP 2
SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns
WHERE table_schema = 'public' AND table_name IN ('feed_status', 'completed_crafts')
ORDER BY table_name, ordinal_position;

-- (b) indexes: expect feed_status_pkey, completed_crafts_pkey, ix_completed_crafts_completed_at
SELECT tablename, indexname FROM pg_indexes
WHERE schemaname = 'public' AND tablename IN ('feed_status', 'completed_crafts') ORDER BY 1, 2;

-- (c) owners: expect the same owner (postgres) on all four rows
SELECT tablename, tableowner FROM pg_tables
WHERE schemaname = 'public' AND tablename IN ('crafts', 'inventory_items', 'feed_status', 'completed_crafts');

-- (d) until B2 is deployed: expect feed_rows 1 (the seeded row, last_craft_post_at NULL) and completed_rows 0
SELECT (SELECT count(*) FROM feed_status) AS feed_rows, (SELECT count(*) FROM completed_crafts) AS completed_rows;

-- ===== Rollback (only if B2 is NOT deployed, or after rolling the code back) ================
-- The code live now (4f6489f) never reads these tables, so dropping them is harmless to it.
-- DROP TABLE IF EXISTS completed_crafts; DROP TABLE IF EXISTS feed_status;
