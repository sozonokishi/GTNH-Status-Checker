-- 2026-12-07 B3: three NEW tables for inventory history. Run by the owner in the Supabase SQL editor, BEFORE deploying B3.
-- Nothing existing is changed: no ALTER, no DELETE, no lock on any existing table.
-- (If skipped, the app's create_all() makes the same tables on start-up; running it by hand lets us check them first.
--  Same DDL as SQLAlchemy generates for models.py.)
--
--   inventory_history         hourly, CHANGES ONLY: a row when an item first appears in stock, when its amount moved
--                             since its last row, or when it vanished (0). Kept 7 days plus each item's baseline row.
--   inventory_last_known      each item's latest amount, label and kind, so the hourly comparison is one small read.
--   inventory_totals_history  one row per hour: distinct items in stock, fluids in stock, craftable entries.
--
-- Size, measured 2026-12-07 on local Postgres with 7,300 items and 10% of them changing every hour for 8 days:
-- 130k history rows, 25 MB with indexes (free tier: 500 MB). Real churn is probably lower.
-- RLS: left off, matching every existing table (checked 2026-12-07: relrowsecurity = false on all).
--
-- Tip: the editor shows only the LAST result of a run, so run the read-only queries one at a time.

-- ===== STEP 1: read-only check =============================================================
-- the new tables must not exist yet: expect 0 rows
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'public' AND table_name IN ('inventory_history', 'inventory_last_known', 'inventory_totals_history');

-- ===== STEP 2: create (select from BEGIN to COMMIT and run as ONE execution) ================
-- New, empty tables: instant. Safe to run again (IF NOT EXISTS).
BEGIN;
SET LOCAL lock_timeout = '5s';
CREATE TABLE IF NOT EXISTS inventory_history (
    id        BIGSERIAL NOT NULL,
    base_id   INTEGER NOT NULL,
    item_key  VARCHAR(320) NOT NULL,
    t         TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    size      BIGINT NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS idx_inventory_history_t     ON inventory_history (t);
CREATE INDEX IF NOT EXISTS idx_inventory_history_key_t ON inventory_history (base_id, item_key, t);
CREATE TABLE IF NOT EXISTS inventory_last_known (
    base_id   INTEGER NOT NULL,
    item_key  VARCHAR(320) NOT NULL,
    label     VARCHAR(255) NOT NULL,
    kind      VARCHAR(8) NOT NULL,
    size      BIGINT NOT NULL,
    t         TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (base_id, item_key)
);
CREATE TABLE IF NOT EXISTS inventory_totals_history (
    id              SERIAL NOT NULL,
    base_id         INTEGER NOT NULL,
    t               TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    items_in_stock  INTEGER NOT NULL,
    fluids_in_stock INTEGER NOT NULL,
    craftables      INTEGER NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS ix_inventory_totals_history_t ON inventory_totals_history (t);
COMMIT;

-- ===== STEP 3: readback (run one at a time) ================================================
-- (a) columns: expect 5 for inventory_history, 6 for inventory_last_known, 6 for inventory_totals_history
SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns
WHERE table_schema = 'public' AND table_name IN ('inventory_history', 'inventory_last_known', 'inventory_totals_history')
ORDER BY table_name, ordinal_position;

-- (b) indexes: expect idx_inventory_history_key_t, idx_inventory_history_t, inventory_history_pkey,
--     inventory_last_known_pkey, inventory_totals_history_pkey, ix_inventory_totals_history_t
SELECT tablename, indexname FROM pg_indexes
WHERE schemaname = 'public' AND tablename IN ('inventory_history', 'inventory_last_known', 'inventory_totals_history') ORDER BY 1, 2;

-- (c) all empty until B3 is deployed: expect 0, 0, 0
SELECT (SELECT count(*) FROM inventory_history) AS history_rows, (SELECT count(*) FROM inventory_last_known) AS last_known_rows,
       (SELECT count(*) FROM inventory_totals_history) AS totals_rows;

-- ===== After the deploy ====================================================================
-- The first inventory commit after the deploy writes the baseline (one row per item in stock, ~2 s locally).
-- Check after the first full UTC hour: totals_rows 1-2, history_rows about the number of items in stock.

-- ===== Rollback (only if B3 is NOT deployed, or after rolling the code back) ================
-- The code live now (dbe7aa2) never reads these tables, so dropping them is harmless to it.
-- DROP TABLE IF EXISTS inventory_history; DROP TABLE IF EXISTS inventory_last_known; DROP TABLE IF EXISTS inventory_totals_history;
