# Live database changes (Supabase, Postgres 17.11)

Owner decision 2026-12-07: schema changes are applied **by hand**. Claude writes the SQL, gtnh-reviewer checks it, and the owner runs it in the Supabase SQL editor. Nothing here runs automatically. Record each change in the log at the end once it has run.

Every change follows the same order:
1. read-only checks;
2. the change;
3. readback queries, whose results are shared before the code that needs the change is deployed.

## Backup before an irreversible change (pg_dump via Docker)

The free Supabase plan has no downloadable backup, so the owner takes one with `pg_dump` from the `postgres:17` Docker image (the same major version as Supabase).

### Where the password goes (and doesn't)
- The connection details are handed to the container as separate `PG*` environment variables, and pg_dump reads them itself.
  - The password never appears in a command line, in your shell history, or in pg_dump's process arguments.
  - It is never written into a URL, so special characters need no encoding.
- The password is typed masked (`-AsSecureString`) and the variables are deleted in a `finally` block, even if the dump fails.
- **Remaining exposure:** while the container runs (a few minutes), its environment, including the password, is visible through `docker inspect` and Docker Desktop's Inspect tab. `--rm` deletes the container afterwards.
  - Don't let any Claude session run docker commands during that window. Tell the session you're running the backup, and Claude will not touch Docker until you say it's done.
- Use a **fresh PowerShell window** and close it afterwards. Don't start `claude` or other tools from that window while the variables exist.
- Make sure PowerShell transcription (`Start-Transcript`) is not running.

### Before you start
- Docker Desktop is running.
- In Supabase, click **Connect** at the top of the project and open the **Session pooler** connection details.
  - Use the Session pooler, not "Direct connection" (IPv6-only on the free plan) or "Transaction pooler" (pg_dump does not work through it).
  - Note the **host** (like `aws-0-<region>.pooler.supabase.com`), the **user** (like `postgres.<project-ref>`), and your database password.

### Run (one block, in a fresh PowerShell window)

```powershell
New-Item -ItemType Directory -Force "$HOME\gtnh-backups" | Out-Null; Set-Location "$HOME\gtnh-backups"
$env:PGHOST = Read-Host "Session pooler host"
$env:PGUSER = Read-Host "Session pooler user (postgres.<project-ref>)"
$env:PGPORT = "5432"; $env:PGDATABASE = "postgres"; $env:PGSSLMODE = "require"
$sec = Read-Host "Database password" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try {
  $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
  docker run --rm -e PGHOST -e PGPORT -e PGUSER -e PGDATABASE -e PGPASSWORD -e PGSSLMODE -v "${PWD}:/backup" postgres:17 pg_dump --format=custom --no-owner --no-privileges --table=public.crafts --table=public.pending_items --table=public.active_items --file=/backup/crafts-subitems-2026-12.dump
  "pg_dump exit code: $LASTEXITCODE"
} finally {
  [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
  Remove-Item Env:PGPASSWORD, Env:PGHOST, Env:PGUSER, Env:PGPORT, Env:PGDATABASE, Env:PGSSLMODE -ErrorAction SilentlyContinue
}
```

Then close the window.
- The dump is one consistent snapshot, so it is safe while the game keeps posting.
- Expect a few minutes for about 170 MB of tables; the file is compressed and much smaller.
- It lands in `C:\Users\<you>\gtnh-backups`. That is outside the repo, so it can't be committed, and outside Documents, so OneDrive won't sync it.

### Counts for the check
Run this in the Supabase SQL editor **right before** and **right after** the dump, and send both results:

```sql
SELECT (SELECT count(*) FROM crafts) AS crafts, (SELECT max(id) FROM crafts) AS crafts_max_id,
       (SELECT count(*) FROM pending_items) AS pending_items, (SELECT max(id) FROM pending_items) AS pending_max_id,
       (SELECT count(*) FROM active_items) AS active_items, (SELECT max(id) FROM active_items) AS active_max_id;
```

Counts can move either way during the dump: every craft post adds rows and also deletes crafts older than 14 days, with their sub-items.

### Verification (Claude runs it; no secrets needed)
Claude restores the file into a throwaway local Postgres container and compares. The backup counts as good when:
- `pg_restore --list` reads the file and shows the three tables with their data;
- each restored table's `max(id)` lies between the before and after values;
- each restored row count lies between the before and after counts, within 1% (rows deleted by the 14-day cleanup during the dump explain small differences).

pg_restore may print errors about missing Supabase roles (`anon`, `authenticated`) if row-level security is on for these tables. Those are expected locally and are not a failed backup, as long as the data checks above pass.

### Restore (only if ever needed; Claude writes the exact command at the time)
Hazards to plan around. Never just run `pg_restore --data-only` against live:
- Rows that still exist make the whole table's load fail on duplicate ids (a table loads all-or-nothing).
- `--disable-triggers` can't be used: Supabase's `postgres` role is not a superuser.
- The dump also resets the id sequences to their values at dump time. Restoring them while newer rows exist makes the next craft post fail on a duplicate id (HTTP 500 every minute) until the sequences are fixed with `setval`.
- Safer pattern: restore into a scratch schema or table, then `INSERT ... SELECT` only the missing rows, then check the sequences.

## Pending (not run yet)

**2026-12-24, `docs/sql/2026-12-24-craft-commands.sql`** (craft request / cancel): adds nullable `crafts.cpu_name VARCHAR(255)` and the new tables `commands` and `game_caps`, both with row level security on and no policies. Additive, no rewrite. Move this to the log once it has run.

1. **Backup first:** run the pg_dump block above, changing the file name to `/backup/crafts-subitems-2026-12-24.dump` so the 2026-12-07 dump is not overwritten. (The two new tables hold nothing yet.)
2. Stop the sequence here if the dump failed. Otherwise run the SQL file in the Supabase SQL editor (check, change, readback).
3. The Supabase SQL editor shows only the last result, so run **each readback query one at a time**. Share the five readback results (3a to 3e in the file): the column; 18 columns over the two tables; 3 indexes; `rowsecurity = true`, `forced = false` and the table owner on both; no privileges for `anon` / `authenticated`. The owner must be the role in `DATABASE_URL` (for the pooler user `postgres.<project-ref>` that is `postgres`); any other role would see no rows and fail to write.
4. Only after that: deploy the new code. **Deploying first breaks the craft feed** (every post and craft read would fail on the missing column). If the column or a table is missing, the app logs a `DATABASE SCHEMA IS OUT OF DATE` error at startup, naming the file, and `/summary` answers 503, so `gtnh-deploy` fails its health check and puts the previous version back (check `journalctl -u gtnh`).
   - While the schema is out of date the app does not run `db.create_all()`, so it never creates these tables without row level security.
5. Then update the in-game script (the old server refuses its new body, the new server accepts both).

**Rolling it back**, in this order:

1. **Script first:** put the old script back in-game. The old server refuses the new script's posts.
2. **Then the server:** `sudo gtnh-deploy --rollback` (it goes back one deploy; after several, give the commit hash instead). The old code never names the new column or tables, so it runs with them in place.
3. **Optionally, last:** the SQL undo at the end of the file. It deletes the command history and anything queued. A recreated `commands` table numbers from 1 again; this is safe because the script keys its done-file on id + `created_at`. Deleting `/home/craft_commands.done` in-game is still fine.

## Log

| Date | Change | Run by | Readback |
|---|---|---|---|
| 2026-12-06 | `ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS kind VARCHAR(8) NOT NULL DEFAULT 'item'` (fluids) | owner | column present, default 'item' |
| 2026-12-07 | Backup (no change): pg_dump of crafts, pending_items, active_items to `~\gtnh-backups\crafts-subitems-2026-12.dump` (8.5 MB) | owner | Restored locally: 65,690 / 881,772 / 159,604 rows; max ids 242,491 / 3,433,527 / 488,734. Identical to the owner's live counts taken after the dump (no before-counts taken; no crafts written in between, newest craft 11:18 UTC). FKs ON DELETE CASCADE; no RLS policies in the dump; existing indexes: idx_crafts_created_time, idx_pending_items_craft_id, idx_active_items_craft_id. |
| 2026-12-07 | `docs/sql/2026-12-07-craft-amounts-bigint.sql`: trimmed sub-items older than 2 days (~823.8k pending, ~146.8k active), then crafts.remaining_size, pending_items.pending_size, active_items.active_size INTEGER -> BIGINT (one transaction), ANALYZE. Fixes the craft feed outage (every post 400 since ~11:18 UTC; an amount passed 2^31). Dry-run first on the restored backup. | owner | All three columns `bigint`. Rows: crafts 65,690 (unchanged), pending 57,935, active 12,822; oldest sub-item 2026-12-05 12:46 UTC. |
| 2026-12-07 | `docs/sql/2026-12-07-b1-indexes-columns.sql` (B1): idx_pending_items_created_time, idx_active_items_created_time; nullable item_key VARCHAR(320) on crafts / pending_items / active_items; nullable plain_label TEXT on inventory_items. Additive only; reviewed and dry-run twice on the restored backup. | owner | 4 columns as expected (item_key varchar 320 nullable x3, plain_label text nullable); both indexes present. Craft posts and inventory uploads kept landing afterwards. |
| 2026-12-07 | `docs/sql/2026-12-07-b2-feed-status-completed.sql` (B2): new tables feed_status (seeded with base_id 1) and completed_crafts + ix_completed_crafts_completed_at. Nothing existing touched. RLS step skipped: the existing tables have RLS off (crafts, pending_items, active_items, inventory_items all relrowsecurity = false), so the new ones match. Dry-run twice on local Postgres (identical to create_all). | owner | Readback: 6 + 5 columns with expected types/nullability; completed_crafts_pkey, ix_completed_crafts_completed_at, feed_status_pkey; owner postgres on all; feed_rows 1, completed_rows 0. |
| 2026-12-08 | `docs/sql/2026-12-07-b3-inventory-history.sql` (B3): new tables inventory_history (+ idx_inventory_history_t, idx_inventory_history_key_t), inventory_last_known, inventory_totals_history (+ ix_inventory_totals_history_t). Nothing existing touched; RLS left off like the rest. Reviewed; dry-run on local Postgres (identical to create_all, idempotent). | owner | Readback: 5 / 6 / 6 columns, all NOT NULL, types as written (bigint ids/sizes on history, integer on totals); the 6 expected indexes incl. the 3 pkeys; rows 0 / 0 / 0. |
| 2026-12-25 | Backup (no change): pg_dump of crafts, pending_items, active_items to `~\gtnh-backups\crafts-subitems-2026-12.dump` (3.1 MB; same file name, so it replaced the 2026-12-07 dump). Counts taken only after the dump. | owner | Restored locally: 39,996 / 143,302 / 27,077 rows; max ids 297,762 / 5,029,121 / 702,069; newest craft 04:51 UTC. Live after-counts: 39,991 / 143,348 / 27,088; max ids 297,772 / 5,029,169 / 702,085 (within 0.03%; game kept posting). |
| 2026-12-25 | `docs/sql/2026-12-24-craft-commands.sql` (craft requests): nullable crafts.cpu_name VARCHAR(255); new tables commands (UNIQUE client_request_id) and game_caps; RLS on both, ALL revoked from anon/authenticated. Reviewed three times; applied twice to an old-shape local Postgres 17 copy (idempotent, existing rows kept). | owner | Pre-check 0 rows. 3a cpu_name varchar 255 nullable; 3b 13 + 5 columns, types/nullability as written; 3c commands_pkey, commands_client_request_id_key, game_caps_pkey; 3d owner postgres, RLS on, not forced; 3e anon/authenticated all false. |
