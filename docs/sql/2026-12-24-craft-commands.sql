-- 2026-12-24: craft request / cancel. Adds crafts.cpu_name and the tables commands and game_caps.
-- NOT RUN YET. Procedure: docs/db-changes.md. Order: this SQL FIRST, then deploy the code.
--   * The new code selects crafts.cpu_name on every craft read and write, so deploying it first breaks the craft feed.
--   * The old code never names any of this, so it keeps working after this has run.
--   * With the tables already there, the two gunicorn workers can't collide creating them on the first start.
-- Additive and safe to run twice. A nullable column without a default changes only the catalogue (no table rewrite);
-- the ALTER needs a brief exclusive lock. If lock_timeout fires (a post was in progress), just run it again.
-- The two new tables must stay the same as models.py (Command, GameCaps).
-- Row level security is on with NO policies: Supabase's API roles (anon, authenticated) get nothing even if the Data
-- API is switched on again. The app connects as the tables' owner, which row level security does not apply to.
-- So run this as the same role the app connects as (postgres, as in the SQL editor).
-- On top of that, any privileges anon / authenticated got by default on the new tables and sequence are revoked
-- (skipped where those roles don't exist, as on a plain Postgres).
-- The Supabase SQL editor shows only the LAST result: run section 1, section 2, and then each query of section 3
-- ONE AT A TIME (select it, then Run).

-- 1. Read-only check: expect 0 rows before the change.
SELECT table_name, column_name FROM information_schema.columns
WHERE table_schema = 'public' AND (table_name IN ('commands', 'game_caps') OR (table_name = 'crafts' AND column_name = 'cpu_name'));

-- 2. The change.
BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE public.crafts ADD COLUMN IF NOT EXISTS cpu_name VARCHAR(255);

CREATE TABLE IF NOT EXISTS public.commands (
    id                SERIAL       NOT NULL,
    base_id           INTEGER      NOT NULL,
    kind              VARCHAR(8)   NOT NULL,
    client_request_id VARCHAR(64)  NOT NULL,
    payload           TEXT         NOT NULL,
    state             VARCHAR(8)   NOT NULL,
    message           TEXT,
    reason            VARCHAR(8),
    cpu_name          VARCHAR(255),
    created_at        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    sent_at           TIMESTAMP WITHOUT TIME ZONE,
    updated_at        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at       TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    UNIQUE (client_request_id)
);

CREATE TABLE IF NOT EXISTS public.game_caps (
    base_id        INTEGER NOT NULL,
    version        INTEGER,
    ignore_missing BOOLEAN,
    cpu_names_json TEXT,
    updated_at     TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (base_id)
);

ALTER TABLE public.commands ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.game_caps ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
    api_role text;
BEGIN
    FOR api_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
        EXECUTE format('REVOKE ALL ON public.commands, public.game_caps FROM %I', api_role);
        EXECUTE format('REVOKE ALL ON SEQUENCE public.commands_id_seq FROM %I', api_role);
    END LOOP;
END $$;
COMMIT;

-- 3. Readback (run one at a time; share all five results).
-- 3a. Expect one row: cpu_name | character varying | 255 | YES
SELECT column_name, data_type, character_maximum_length, is_nullable FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'crafts' AND column_name = 'cpu_name';

-- 3b. Expect 18 rows: 13 for commands, 5 for game_caps, types and nullability as written above. column_default is empty
--     everywhere except commands.id (nextval(...)).
SELECT table_name, column_name, data_type, character_maximum_length, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name IN ('commands', 'game_caps')
ORDER BY table_name, ordinal_position;

-- 3c. Expect 3 rows: commands_client_request_id_key (UNIQUE), commands_pkey, game_caps_pkey.
SELECT tablename, indexname, indexdef FROM pg_indexes
WHERE schemaname = 'public' AND tablename IN ('commands', 'game_caps') ORDER BY tablename, indexname;

-- 3d. Expect 2 rows, both rowsecurity = true, forced = false, and tableowner = the role the app connects as.
SELECT c.relname, pg_get_userbyid(c.relowner) AS tableowner, c.relrowsecurity AS rowsecurity, c.relforcerowsecurity AS forced
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relname IN ('commands', 'game_caps') ORDER BY c.relname;

-- 3e. Expect 2 rows (anon, authenticated), every other column false.
SELECT r.rolname,
       has_table_privilege(r.oid, 'public.commands', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') AS commands,
       has_table_privilege(r.oid, 'public.game_caps', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') AS game_caps,
       has_sequence_privilege(r.oid, 'public.commands_id_seq', 'USAGE,SELECT,UPDATE') AS commands_id_seq
FROM pg_roles r WHERE r.rolname IN ('anon', 'authenticated') ORDER BY r.rolname;

-- Undo (optional, and only LAST in the rollback order of docs/db-changes.md: old script in-game, then old server, then
-- this; never while the new code is running). It permanently deletes the command history, any command still queued or
-- in progress, and what the script last reported about itself. A recreated commands table numbers from 1 again; the
-- script keys its done-file on id + created_at, so that is safe (deleting /home/craft_commands.done is still fine).
--   DROP TABLE IF EXISTS public.commands, public.game_caps;
--   ALTER TABLE public.crafts DROP COLUMN IF EXISTS cpu_name;
