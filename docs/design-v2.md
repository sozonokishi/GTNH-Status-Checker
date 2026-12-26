# GTNH-Status-Checker v2 design

Status: drafted 2026-11-29; owner answers to section 11 recorded 2026-12-05. As of 2026-12-07, phases 0 and 1 are built and live (see section 10); the dashboard backend (section 5b) is being planned. Lines marked SUPERSEDED were replaced by later owner decisions.

Hosting (as of 2026-12-05): Flask API on Render, Postgres database on Supabase, dashboard on Vercel (https://gtnh-status-checker.vercel.app/).
Decisions already made by the owner are marked **(decided)**. Open questions are collected at the end.

## 1. What v2 adds

| Feature | Who can use it |
|---|---|
| Craft status (exists today) | Public |
| Inventory: what is stored in the ME network | Public |
| Request a craft from the dashboard | Logged in |
| Cancel a running craft from the dashboard | Logged in |
| Redesigned dashboard UI | Owner's design, not covered here |

Audience: the owner and one friend. It may be released to others later, so the design avoids hard-coding "one base" where that is cheap, but builds no accounts or sign-up. **(decided)**

## 2. Facts this design rests on

Measured in-game with three read-only probes (2026-11-12 and 2026-11-29). Raw output: `C:\Users\User\Desktop\Project\probe_result.txt` and the results pasted in chat.

- **Inventory listing:** use `getItemsInNetwork()`. Two runs gave 6745 and 6742 entries (4095 and 4091 in stock) in about 1.5 s. **Never use `allItems()`**: its count changes every pass and it throws "index out of bounds" if the script pauses mid-walk.
- **One bad read seen:** one earlier `getItemsInNetwork()` call returned only 2456 entries with 8 in stock. It didn't happen again. The script must sanity-check each read (section 4.3).
- **Item identity:** `name` + `damage` repeat (NBT variants), and labels repeat. Identity = `name` + `damage` + NBT `tag`. Only about 100 entries carry a tag, averaging 74 characters.
- **Single lookups** (`getItemInNetwork(name, damage)`) work and take about 0.05 s (one game tick) each.
- **Crafting CPUs:** 21, all unnamed (`name = ""`). `cpu.cancel()` exists (returns boolean, "attempts to cancel").
- **Craftables:** 3627–4781 entries including fluid recipes. Each has `request(amount, prioritizePower?, cpuName?)` and `getStack()` (the docs folder wrongly says `getItemStack`). `request` returns a job with `isComputing()`, `hasFailed()`, `isCanceled()`, `isDone()`.
- **Machine:** 64 MB RAM on the in-game computer. Memory is not a constraint. OpenComputers has no `collectgarbage`.

## 3. Data flow

Unchanged in shape: the in-game script pushes, the dashboard pulls. Commands travel back in the server's reply to the script's regular post. **(decided)**

```
in-game script ──POST /update-crafts (every 60 s)──▶ server ──▶ Postgres
      ▲                                             │
      └──── reply carries queued commands ──────────┘
in-game script ──POST /inventory/* (every 5 min, chunked)──▶ server
in-game script ──POST /craftables/* (every 30 min, chunked)─▶ server
dashboard ──GET (public)──────────────▶ server
dashboard ──POST /commands (logged in)─▶ server (queued until the script picks it up)
```

### Cadence

| Data | Interval | Why |
|---|---|---|
| Craft status + command pickup | 60 s | As today. Command latency is therefore up to about a minute. **(decided, acceptable)** |
| Inventory | 5 min **(decided)** | ~1.5 s to read and ~150–350 KB to send. Every minute would also work if wanted. |
| Craftables | 30 min **(decided)** | Changes only when patterns change. Needed for the request picker. |

## 4. Inventory

### 4.1 What is sent

**(revised 2026-12-05, phase 1)** Every `getItemsInNetwork()` entry that is in stock **or** craftable, so the craftables list comes from the same read (section 5). About 6700 entries.

```json
{"name": "minecraft:stone", "damage": 0, "label": "Stone", "size": 9090779, "craftable": false, "tag": null}
```

- `size` may be 0 only when `craftable` is true.
- `tag`: the raw NBT `tag` string is binary (gzip bytes), which JSON can't carry, so the script sends it **base64-encoded**, or `null` when the entry has no tag. The server never decodes it; it only hashes it for identity.
- Sent in chunks of up to 1000 entries (500 until 2026-12-06) (the script yields between chunks so the in-game computer never runs too long without yielding). The server refuses chunks over 1000 entries and request bodies over 2 MB.

### 4.2 Upload protocol

A snapshot only replaces the current inventory once every chunk has arrived, so the dashboard never shows a half-uploaded list.

1. `POST /inventory/begin` → `{"snapshot_id": 123}`
2. `POST /inventory/chunk` with `{"snapshot_id", "seq", "items": [...]}`, repeated
3. `POST /inventory/commit` with `{"snapshot_id", "chunks", "items"}` → the server checks the counts match, then swaps the snapshot in and deletes the previous one.

An uncommitted snapshot stays open until the next `begin` discards it; there is no time limit, because an upload can span several loops (see the rhythm note in 5a). **SUPERSEDED 2026-12-06:** this line used to promise a 15-minute expiry, which the server never enforced. All three need the write key (`X-API-Key`).

### 4.3 Bad-read guard

Before uploading, the script compares the in-stock count with the last successful upload (kept in memory, so the first read after a restart is always accepted). If it dropped by more than 50 %, it waits 10 s, re-reads once, and if it is still low it skips this cycle and prints why. After three skipped cycles in a row it uploads anyway with `"force": true` on the commit, so a genuine big withdrawal still lands eventually.

The server applies the same rule independently: it refuses a commit whose in-stock count is below half of the current snapshot's, unless `"force": true`. The refusal is an ordinary HTTP 200 reply with `{"status": "Refused", "reason": "drop_guard"}`, because OpenComputers may not pass a 4xx reply body (or code) to the script (revised 2026-12-05 after review). The script counts a refusal as a skipped cycle, so after a restart (when it has no last count) a real big drop still lands after three refusals. (`inventory_skipped` reporting is dropped from phase 1: the craft post body is a bare list today, and changing its shape waits for phase 2.)

### 4.4 Storage

Current inventory only, no history. **(decided)** About 4100 rows, replaced every 5 minutes. **SUPERSEDED 2026-12-06:** the owner chose hourly inventory history (changes only, 7 days); see 5b.

`inventory_items`: `id`, `base_id`, `snapshot_id`, `item_key` (`name:damage:sha1(tag)`), `name`, `damage`, `tag`, `label`, `size` (bigint: amounts already exceed 141 million), `craftable`.
`inventory_snapshots`: `id`, `base_id`, `started_at`, `committed_at`, `item_count`, `is_current`.

### 4.5 Read API (public)

`GET /inventory?search=<text>&page=<n>&page_size=<n>&sort=label|size` → `{"updated_at", "total", "items": [...]}`. Search matches label and name, case-insensitive.

## 5. Craftables

**(revised 2026-12-05, phase 1)** No separate upload. `getItemsInNetwork()` already flags craftable entries, including craftable-but-empty ones, so `GET /craftables?search=&page=&page_size=` returns the current inventory rows with `craftable = true`. This is what the request picker searches. Reading `getCraftables()` instead would need one `getStack()` call per recipe (possibly one game tick each, minutes for ~4000).

`probe_craftables.lua` checks this assumption in-game (sampled coverage, `getStack()` cost). If craftables turn out to be missing from the inventory list, a separate craftables upload is added back.

**Probe result (run 2026-12-06):** items are covered and fluid recipes are not.
- `getCraftables()` returned 5184 recipes and the inventory read flagged 4798 craftable.
- Of 208 sampled recipes, 192 were in the inventory list as craftable. None were present without the craftable flag, and 16 were missing entirely.
- All 16 missing were fluids (e.g. `molten.holmium`, `nitricacid`, `plasma.neon`, reported with damage -1). Scaled up, about 400 fluid recipes are missing from `/craftables`.
- `getStack()` cost 0.053 s each, so reading all 5184 would take about 270 s.
- Open question for the owner: are fluid recipes needed in the request picker? If so, the next step is a probe of `getFluidsInNetwork()` (does it flag craftable fluids?) before designing anything.
- **Fluid check (owner, in-game REPL, 2026-12-06):** `getFluidsInNetwork()` returned 521 fluids: 392 in stock and 386 flagged `isCraftable`.
  - The fields are `name`, `label`, `amount` (= `size`, in mB), `isCraftable`, `hasTag` and `id`. Craftable fluids with nothing stored appear with `amount=0`.
  - All 4 tested probe-missing fluids were present and craftable.
  - 4798 craftable items + 386 craftable fluids = 5184, which exactly matches `getCraftables()`. Items plus fluids together cover every recipe.
- **Decided (owner, 2026-12-06): fluids are in.**
  - The script appends `getFluidsInNetwork()` entries (in stock or craftable) to the same snapshot, with `kind: "fluid"` and `size` = amount in mB.
  - `/craftables` and `/inventory` return both. Details are in 5a.

Other probe facts:
- `getItemsInNetwork()` took 0.15 s this run; it took about 1.5 s on 2026-11-12.
- `json.encode` of 500 slim entries took under one tick (54 KB).
- All 556 tags are gzip binary, so base64 is required.
- Because encoding is fast, the about 60 s inventory upload (14 chunks, roughly 4 s each) is spent on the network round trip (OC internet card, Render, Supabase), not in Lua. The server inserts each chunk with a single executemany.
- **Chunk size test (2026-12-06, in-game):** 500 items per chunk gave 5 chunks per 30 s budget (~6 s each); 1000 gave 3 (~10 s each). That fits roughly 2 s fixed cost per request plus ~8 ms per item, so the time is mostly per item, not per round trip. **SUPERSEDED:** the line above blaming round trips. The per-item cost could be OC upload, Render CPU or the Supabase insert; it is not yet split. A server-reported time per chunk would split it. Chunk size is now 1000, the server's cap. Going higher isn't worth a server change.

## 5a. Phase 1 server contract (details)

- Write endpoints (`/inventory/begin|chunk|commit`) use the same `X-API-Key` check as `/update-crafts` (shared helper; 503 if unset, 401 if wrong).
- Every JSON reply has `"status": "Success"` or `"status": "Error"` plus `"message"`. Malformed bodies get 400, never 500.
- `begin`: discards every open (uncommitted) snapshot, then returns `{"status": "Success", "snapshot_id": n}`.
- `chunk`: `{"snapshot_id", "seq", "items"}`. `seq` starts at 0. Re-sending the same `seq` replaces that chunk's rows (safe to retry). Rejected if the snapshot is unknown, committed, or discarded.
  - Each item may carry `kind`: `"item"` (the default when missing, as old scripts send) or `"fluid"`. A fluid's `damage` is ignored and stored as 0.
  - The reply includes `server_ms`, the time spent inside the handler, so the script can split server time from network time. Added 2026-12-06.
- `commit`: `{"snapshot_id", "chunks", "items", "force"?}`. Checks that chunks `0..chunks-1` all arrived and that the row total equals `items`. Then, in one transaction, marks it current and deletes the previous snapshot's rows. Reply includes `item_count` and `in_stock_count`.
- `item_key` = `name:damage` when there is no tag, else `name:damage:` + the first 12 hex characters of sha1(tag string). Fluids use `fluid:name` (plus the same tag suffix). The two can't collide, because an item key's second part is always an integer.
- `GET /inventory?search=&page=1&page_size=50&sort=label|size&order=asc|desc`. `page_size` is capped at 200. Search is case-insensitive over label and name. Reply: `{"status", "updated_at" (ISO UTC, null if no snapshot), "total", "page", "page_size", "items": [{"item_key", "name", "damage", "label", "size", "craftable", "kind"}]}`. Defaults to in-stock rows only; `include_empty=true` also returns craftable-but-empty rows. `kind=item|fluid` filters by type; it works on `/craftables` too. Fluid `size` is in mB.
- New tables only, created by `db.create_all()`. The existing `crafts` tables are not touched, so no migration is needed in phase 1.
- **Fluids migration (2026-12-06):** `create_all()` does not add columns to an existing table, so the live database needs one manual change.
  - **Rollout order:**
    1. In the Supabase SQL editor, run `SET lock_timeout = '5s'; ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS kind VARCHAR(8) NOT NULL DEFAULT 'item';`
       - Retry if it times out: the ALTER briefly needs an exclusive lock, and on Postgres 11+ adding a column with a constant default is instant.
       - Read it back: `SELECT column_name, column_default, is_nullable FROM information_schema.columns WHERE table_name='inventory_items' AND column_name='kind';`
    2. Push, so Render deploys the new server.
    3. Swap the in-game script.
  - **Why this order:**
    - The old server code works with the column added; its inserts get the default.
    - New server code *without* the column gives 500s on all inventory endpoints until the ALTER runs. Craft endpoints are unaffected and no data is lost (checked on SQLite by the reviewer).
    - A new script on an old server has its fluid chunks refused (400: missing damage), so uploads fail and the previous inventory stays. Craft posts are unaffected.
  - **Rollback, in reverse order:**
    1. Revert the script first. Otherwise every upload fails against the old server.
    2. Revert the server, then wait for one upload from the old script. Until then, the current snapshot still holds fluid rows, which the old server shows as items (keys like `fluid:water`, sizes in mB).
    3. Only once no new-code instance is running: `ALTER TABLE inventory_items DROP COLUMN kind;` This is optional; leaving the column is harmless.
- **Fluid caveats (review, 2026-12-06):**
  - **Real fluid data (owner, in-game, 2026-12-06):** largest amount 4503599627370495 mB (2^52 - 1, an "infinite" cell). There were 0 negative amounts, 0 floats and 0 with `hasTag`.
  - `getFluidsInNetwork()` reports `hasTag` but never the tag, so tagged variants of one fluid share a `fluid:<name>` key. Nothing enforces unique keys, but a UI keyed on `item_key` would see duplicates.
  - The script skips negative amounts and caps amounts at 2^53, so one odd entry (an int overflow, or an "infinite" cell written as 9.2e18) can't make the server refuse every upload.
  - The script has a separate drop guard for fluids: a read whose stocked fluids fall below 50% of the last upload is treated as bad, once there were at least 20. The total in-stock guard alone would miss an empty fluid read, since fluids are only about 8% of entries. They also make the total guard slightly looser for partial item reads.
  - **For the UI:** `/inventory` without `kind` mixes units (fluids in mB, items in counts), including in `sort=size`. Branch on `kind`.
  - Craftable fluids appear in `getCraftables()` as damage -1 stacks, not as `fluid:<name>`. Phase 2 request-by-row will need a mapping.
  - Key overlap: an item literally named `fluid` with damage N would equal a fluid named "N". This is impossible in practice, because item names carry `modid:`.
  - `server_ms` is time inside the Flask view only. It excludes queueing, the proxy and auth, and may include reading the request body. Treat "avg minus server" as a rough network figure, not an exact one.
- Timestamps stored as naive UTC.
- **Craft-post rhythm (added after review, 2026-12-05):** the server links consecutive craft posts only if they are at most 70 s apart (that is how `stuck_count` grows). The script therefore sleeps `60 s minus the time the loop took`, so a 5-minute inventory upload never delays the next craft post.
  - **SUPERSEDED 2026-12-06:** this was not enough. Live, the upload took about 60 s by itself, so there was nothing left to subtract, and one craft post every 5 minutes landed past 70 s.
  - The script now keeps the upload as state across loops. It sends chunks, and finally the commit, only while the loop is under `SEND_BUDGET` seconds, and continues next loop. It never starts a new `begin` while an upload is open.
  - Known limits: the budget caps when a request *starts*, not when it ends, so a single very slow request can still overrun. `computer.uptime()` and `os.sleep` count game time, so server lag (TPS below 20) stretches every loop in real seconds.

## 5b. Dashboard (phase 3, owner decisions 2026-12-06)

Order agreed: split app.py (done, f631be5), then the dashboard, then request/cancel (phase 2) later.

**What the page shows**
- Crafts in progress.
- Stuck crafts.
- Inventory: headline totals (items in stock, fluids in stock, craftables) plus a searchable list. **SUPERSEDED 2026-12-06 (owner):** headline totals are not useful; show an icon grid, and add favorites later.
- Inventory over time.

**Highlights**
- Stuck crafts.
- Crafts completed in the last hour.
- Items with a significant drop.

**Inventory history** (reverses the 2026-12-05 "no inventory history" decision, which was owner-approved):
- Hourly, per item, changes only, kept 7 days.
- On the first commit in a new UTC hour, the server compares every row of the new snapshot with each key's latest recorded amount. It writes a row only for new keys, changed amounts, and keys that vanished (recorded as 0).
- It also writes one totals row per hour: items in stock, fluids in stock, craftables.
- Pruning deletes rows older than 7 days, except the newest row per key, so unchanged items keep their baseline.
- **Size:** worst case is every stocked item changing every hour, about 4,216 x 168 = about 700k rows, roughly 70-100 MB. The realistic size is a fraction of that, within the 500 MB free tier. The owner's fallback, if this turns out too big, is daily instead of hourly.
- The crafts table's own size is still unchecked; the owner should look at the Supabase database size.
- **As built (B3, 2026-12-07):**
  - Tables: `inventory_history` (key, t, size), `inventory_last_known` (each key's latest size, label and kind, so the hourly comparison is one small read) and `inventory_totals_history`.
  - A key never seen counts as 0, so craftable-only entries at 0 get no history (and `/inventory/history` returns 404 for them) until they are in stock.
  - Doubtful reads are not used as the hour's point; the next commit, 5 minutes later, gets the chance. A read is doubtful when it was forced past the drop guard, or when it has over 10% fewer in-stock rows than the previous commit. Added after review: a 30% short read passes the 50% guard and would otherwise chart a false collapse for an hour.
  - History runs in a savepoint. If it fails (database full, timeout), the inventory still goes live, the error is logged, and the next commit tries again. The commit reply carries `history_written`, plus `history_error` on failure. A once-an-hour Render log line gives the write time.
  - Endpoints: `GET /inventory/history?item_key=&days=1..7` (the first point is the amount at the window start) and `GET /inventory/totals-history?days=1..7`.
  - Measured on local Postgres with 7,300 items and 10% hourly churn: about 2 s for the baseline commit, 0.6 s per hour after that, and 130k rows / 25 MB after a week. Supabase timing is unmeasured until the first live run.

**Significant drop:**
- Rule: a fall of 25% or more within 1 hour.
- The current snapshot is compared with the amount recorded at the latest hourly point at least 1 hour old. With hourly points, the window is effectively 1-2 hours.
- A minimum previous amount filters noise (e.g. 4 -> 2).
- Ratio, window and minimum are configurable by env (`DROP_ALERT_RATIO=0.25`, `DROP_ALERT_WINDOW_HOURS=1`, `DROP_ALERT_MIN_SIZE`). The minimum's default is still to be decided; it may differ for items and fluids (mB).
  - Proposed in the mockup and accepted by the owner for now (2026-12-07; may be tuned once real drops are seen): separate minimums for items and fluids, applied to the earlier amount: 64 items (one stack) and 16,000 mB (16 buckets). That suggests two env vars, `DROP_ALERT_MIN_ITEM=64` and `DROP_ALERT_MIN_FLUID=16000`, instead of one `DROP_ALERT_MIN_SIZE`. `GET /inventory/drops` returns both values (`min_item`, `min_fluid`) so the page can explain the rule.
- Sparklines (mockup, 2026-12-07): each drop row shows the item's last 24 hours as a small step line, to tell a steady drain from a one-off spend. Proposed: `GET /inventory/drops` includes each drop's hourly points for the last 24 h (changes only, same shape as `/inventory/history`), so the page needs one request, not one per drop.
- Biggest movers and list view (mockup, 2026-12-07): the Inventory page can sort by change over 1 h, 24 h or 7 d (biggest fall first, or biggest rise), and switch between the icon grid and a table (item, amount, change, craftable). Proposed: `GET /inventory` takes `change_hours=1|24|168` and `sort=change`, and returns each listed item's change (`before`, `pct`) from inventory history. Items whose earlier amount was below the drop minimums get no change (shown as "—") and sort last, so tiny stacks don't top the list.
- **As built (B4, 2026-12-08):**
  - **Owner decision 2026-12-08: drops compare hourly points only.** The design above compared the live snapshot. A partial in-game read (10–50% short) passes the drop guard and would have flashed false 100% drops until the next upload; hourly points already skip such reads. Cost: an alert can lag up to about an hour. `GET /inventory/drops` uses the latest hourly point against the newest point from `DROP_ALERT_WINDOW_HOURS` clock hours earlier or before (with 1, the 01:xx point against the 00:xx one). *Fixed 2026-12-08 after the first live check: the first version took "the newest point at least 1 h older", and because points drift a few seconds around the hour (00:01:08, then 01:01:07) it usually skipped the previous hour's point, so the window was about 2 h.* A drop is a fall of at least `DROP_ALERT_RATIO` (exactly 25% counts) from at least `DROP_ALERT_MIN_ITEM` / `DROP_ALERT_MIN_FLUID`. Vanished items count as 0 (a 100% drop). Biggest fall first. The reply adds `before_at` / `after_at`, and each drop carries `points` (its last 24 hours, same shape as `/inventory/history`). It is cached per pair of points, so it is computed about once an hour per worker.
  - **Changes on `/inventory`** (`change_hours=1|24|168`) compare the **live** amount (it sits next to the live amount in the table) with the amount at the hourly point `change_hours` ago. `null` = no point that old, or below the drop minimums. The reply adds `change_hours`, `history_since` (the first hourly point, for "Since …" in the UI) and `changes` for the listed items only. `sort=change` needs `change_hours`; `asc` (the default) is the biggest fall first; `null` rows always sort last.
  - **As built 2026-12-08: `POST /inventory/query`** (per-browser favorites and ignore lists in the dashboard). Public, JSON object body, same reply as `GET /inventory`; it shares `list_inventory` with the GETs. Body fields: the GET parameters (`page`, `page_size`, `sort`, `order`, `change_hours`, `include_empty`, `kind`, `search`; numbers as JSON numbers or numeric strings, `include_empty` as a bool or the usual strings, `null` = absent, same defaults and error messages) plus `keys` (list of item_key strings, at most 500: only these) and `exclude` (at most 2000: left out before `total` and paging, so pages stay full). Each key is a non-empty string, no NUL, at most 320 characters; a bad body or key is a 400 JSON error naming the field (`keys[3] must be ...`). With `keys`, `include_empty` defaults to true (a favorite at 0 still shows) and the reply adds `missing`: the requested keys with no row at all in the current snapshot, whatever `kind` / `search` / `include_empty` say (with no snapshot: all of them), de-duplicated in request order. An item_key can occur on two rows of one snapshot, so a key may return 2+ rows (`total` counts rows). `sort=change` works with both filters. Why POST: gunicorn's default request line is about 4 KB, too short for 100+ keys in a GET URL. **`sparkline` (2026-12-08):** optional JSON boolean, default false (`null` = absent); only with `keys` (`true` without `keys`, or a non-boolean, is a 400). When true, page 1 of the reply adds `points`: an object with every requested key (de-duplicated, request order) mapped to its last `SPARKLINE_HOURS` (24) hourly points, the same shape and window as each drop's `points` (first point = the amount at the window start when the key had one, then changes only, ordered by `t`; a key with no history, or no history at all, gives `[]`), and `points_until`: ISO time of the latest hourly totals point, which ends the window (`null` when there is no history). The points ignore paging, sort and filters, so a key paged out or filtered out still gets its points; pages after the first leave `points` and `points_until` out. Without `sparkline` the reply is unchanged. A key first stocked inside the window starts with `{t: window start, size: 0}` when history reaches back past the window start (a never-seen key was 0); on a database with less than 24 h of history no 0 is invented and the line starts at the first real point. Cost: one bulk pass for the start amounts (`sizes_as_of`, grouped pass above `SPARKLINE_MANY_KEYS` = 100 keys) plus one batched `IN` query for the points, never one query per key. Cached per worker on (latest totals point, key set), the last `SPARKLINE_CACHE_SETS` (8) key sets; not cached when a new hourly point lands mid-request.
  - **Search and A-Z sort** ignore formatting codes (`plain_label`, filled on upload; rows without one fall back to `label`). Labels are still returned as sent.
  - **`GET /summary`**: as in types.ts. Totals use the same definitions as the totals history (distinct keys, in stock = above 0). `counts.drops` is the drops list's length.
  - `/summary` also returns `history_updated_at` (the newest hourly point). Drops are judged on that point, so if the script stops or its reads stay doubtful, the drop count goes stale with it; the page should show this time.
  - **A drop stays listed only while it is inside the window:** with the default 1 hour, until the next hourly point (if the amount then holds steady, the drop is gone). Raising `DROP_ALERT_WINDOW_HOURS` keeps drops listed longer and also catches slower drains. Open for the owner to tune once real drops are seen.
  - Changes are cached per snapshot and per hourly point used, and drops per pair of points. These are public endpoints, so repeated readers don't redo the full pass. A cache entry is one tuple swapped in a single assignment, and drops computed while a new point landed are served but not cached.
  - Measured on local Postgres with 7,300 items and 8 days of 10% hourly churn: drops 162 ms uncached (6 ms cached), `/summary` about 45 ms, changes about 0.2 s on the first request after an upload (then 18–80 ms, including `sort=change` over all items), a plain page 15 ms.

**Completed crafts:**
- The game only reports crafts in progress. So when `/update-crafts` arrives, a craft label present in the previous batch (within the 70 s window) but absent now is recorded as completed, with its last remaining size and the time.
- A cancelled craft looks identical; the page should say "finished or cancelled" where it matters.
- No completion is recorded across a gap over 70 s, because the previous batch is stale.
- Highlighted for 1 hour, the same view for everyone. Kept 14 days like crafts.

- **As built (B2, 2026-12-07):** the previous post is read from `feed_status` (its time and batch). Owner decision: nothing is recorded from a post where any CPU was skipped, because a skipped craft only looks gone. `GET /crafts/completed?hours=1` (1-336), newest first.
- **Known limits (as of 2026-12-07, accepted):** (1) A craft that really ends in a post with a skipped CPU is never recorded. Only the latest post's skips are stored (`skipped_count`/`skipped` on `/get-crafts`), so the loss is not flagged later. (2) Crafts are told apart by label (owner D6, deferred), so two CPUs on the same output give one completion. A second same-label CPU in one post is also compared with the first CPU's row for `stuck_count`, as before B2. (3) Two overlapping posts could share a `batch_id`; this heals on the next post. The script posts from one client every 60 s, so it is not expected.

**Stuck:** `stuck_count` at or above a threshold (default 5, i.e. about 5 minutes unchanged), configurable (`STUCK_THRESHOLD`).
- **"Waiting on" (owner D3 rule a, built in B2):** `/api/crafts/<id>` gives each sub-item `unchanged_minutes`. The server walks back through the same label's posts, up to 3 h, stopping at a gap over 70 s, and rounds to the nearest minute, because posts drift a second or two around 60 s. When the craft is stuck, `unchanged: true` marks the active (in-machine) items unchanged longest, at or above the threshold. If no active item qualifies, it marks the pending ones instead. Same-label stacks inside one craft are summed.

**New read endpoints** (planned, names may change in review):
- a dashboard summary (totals, counts, highlights);
- completed crafts;
- drops;
- one item's history;
- totals history.

**As built (B5, 2026-12-08): the new dashboard replaces `/`** (owner decision: replace directly, no preview page). The mockup moved from `src/mockup/` to `src/dashboard/` and reads the live API (`api.ts`). The old `App.tsx` and the mockup's sample data were removed; git history keeps both.
- Polling: `/summary` and `/get-crafts?latest=true` every 30 s; `/crafts/completed` and `/inventory/drops` every 60 s; `/inventory` on a parameter change and every 5 min. It pauses while the tab is hidden, and a failed request retries after 15 s while the last good data stays on screen.
  - **Idle mode (2026-12-17, bandwidth):** after 10 min with no mouse, key, wheel, touch or scroll input (`IDLE_MS` in `idle.ts`), only the alarm feeds `/summary` and `/get-crafts?latest=true` keep polling at their normal 30 s interval, so a stopped in-game feed still turns the stale chips and the red banner on. Everything else pauses: completed crafts, drops, the inventory grid, favourites, the hidden count, Watched and craft details. A grey "Idle" banner shows under any red one. The next input refetches everything once; craft details refetch every listed id. Synthetic mousemoves (same screen position or zero movement) do not count as input. The per-hook rule is `pollPlan.ts` (`idleEveryMs` null pauses while idle). `npm test` unit-tests only the pure poll plan and the idle store; the hook wiring and the banner are not covered.
  - The hidden-items count on the Inventory page sends `keys_only: true` to `/inventory/query` and reads `matched_keys`; an older server ignores the flag and the page counts distinct `item_key`s from `items` instead.
- **`latest=true` now returns the last report whatever its age** (changed 2026-12-08 after review). It used to go empty 70 s after the last post, so one late post showed "Nothing is crafting" for up to 3 minutes before the page called the feed stale. The page judges staleness from `updated_at` (stale after 3 min), and `/summary` counts follow the same rule.
- `/inventory?sort=size` lists items first, then fluids, so counts are never compared with mB (as in the mockup). This also applies to `/craftables`.
- The item window opens on 24 h until an item has 2 days of history.

**Units:** all charts and lists branch on `kind`, because fluids are in mB.

**Craft sub-item retention (owner, 2026-12-06):**
- **Measured:** Supabase used 200 MB of 500. Of that, `pending_items` was 135 MB, `active_items` 22 MB, `crafts` 12 MB, and `inventory_items` only 4.7 MB.
- **Decided:** keep pending/active sub-items for 2 days (the owner said even 1 is fine), while crafts keep their 14 days. The setting is `SUBITEM_RETENTION_DAYS`, default 2. Old crafts will then show no sub-items.
- **Rollout:**
  - The first trim deletes roughly 85% of about 160 MB of rows. Running that inside a `/update-crafts` request could time out and roll back every minute.
  - So the owner runs the one-time DELETE in the Supabase SQL editor before the deploy. The code then trims only a minute's worth per post.
  - Postgres reuses the freed space but doesn't hand it back, so the dashboard's size figure only drops after a `VACUUM FULL` of those tables. That's optional, and it briefly locks the tables.

**Identity vs display (owner, 2026-12-07):**
- `item_key` is the unique identifier everywhere, crafts included: the craft output and every pending/active sub-item. The label is for display only.
- This needs the script to send name/damage (and fluid name) for craft outputs and sub-items, plus new nullable key columns on `crafts`, `pending_items` and `active_items`. Old rows have no key; the dashboard falls back to the label for those.
- It ships with the dashboard backend.

**Icons (2026-12-07):**
- Source: the owner's copy of the gtnh-craft-monitor-data release `gtnh-data-2.9.2` (github.com/Maselkov/gtnh-craft-monitor-data). Its notes say the icons are renders of textures owned by Minecraft and the mod authors, outside that project's license. The repo has no license file.
- `icons_lookup.json` maps `name:damage` → file (also by key+label, fluid name, and label). It covers 7,327 of 7,347 live entries.
- A subset of about 7k icons (≈38 MB) is enough for the base. The full set is about 64k icons (`images.zip` ≈355 MB).
- Hosting (owner, 2026-12-07): the subset is committed in `gtnh-dashboard/public/icons/` and served by Vercel. `tools/build_icons.py` rebuilds it (re-run when new items appear; until then they show a placeholder). The credits are in the README and in the page footer.

## 6. Login (for request and cancel)

**(decided)** One shared control key, no accounts, no registration. Everything else stays public. **Built 2026-12-24** (`auth.py`); not yet deployed.

- `CONTROL_API_KEY`: 64 random characters, set on the server, separate from the in-game write key. **(decided)** Missing or shorter than 32 characters: `/login` and `/commands*` answer 503 and no command is delivered to the game, so removing the key switches control off.
- `POST /login` `{"key"}` → `{"token", "expires_in": 604800}`. 401 wrong key, 429 `{"retry_after"}` (plus a `Retry-After` header) while locked out. The dashboard sends the token as `Authorization: Bearer <token>`. It is signed with the key itself, so changing the key invalidates every token. There is no separate signing secret and no server-side logout.
- **Rate limit (decided):** after 5 failed attempts from one address, that address waits 60 s (also for the right key). Counted in server memory only, never stored. It is **per gunicorn worker**, so with 2 workers up to 10 guesses can get through per minute. With a 64-character key this does not matter.
- Behind Caddy, set `TRUST_PROXY=1` so the address is the caller's, not 127.0.0.1. Never set it when the app is reachable without the proxy.
- Stores no personal information. **(decided)**

A bearer token rather than a cookie because the dashboard (Vercel) and API are on different origins, where cookies need extra cross-site settings. **(decided, follows from hosting)** CORS for `/login` and `/commands*` is limited to `CONTROL_ORIGINS` (default `https://gtnh-status-checker.vercel.app,http://localhost:5173`); the public endpoints stay open to any origin.

## 7. Commands (request and cancel)

Server built 2026-12-24 (`commands.py`); not yet deployed.

### 7.1 Lifecycle (decided 2026-12-24)

SUPERSEDED 2026-12-24: the earlier `queued → sent → done | failed` lifecycle and the `status` / `result` columns.

```
request:  queued → starting → running → ended
cancel:   queued → starting → ended
          queued → expired (10 min)     starting → rejected     running → rejected (the game found it had failed)
```

| State | Meaning |
|---|---|
| `queued` | waiting for the game to pick it up |
| `starting` | sent to the game; AE2 is calculating or submitting |
| `running` | craft accepted (requests only), on CPU `cpu_name` if the script could tell |
| `ended` | finished or cancelled |
| `rejected` | the game refused (its message), or timed out: no result for 15 min since its last report, or still `starting` 60 min after it was sent |
| `expired` | not picked up within 10 min; never runs later |

- States only move forward. A late, repeated or unknown result is acknowledged and ignored, as is any result for a command the server has never sent (`sent_at` empty): after a table reset the game may still hold an unacknowledged result under a reused id. The game is authoritative on failure: `rejected` is also accepted after `running`, and after an `ended` the server inferred from the CPU list (`reason = 'inferred'`), but not after an `ended` the script reported.
- A timeout rejection is the server's guess, stored with `reason = 'timeout'` (not sent to the dashboard). A later `running`, `ended` or `rejected` from the game replaces it, so a finished command can become unfinished again. `starting` does not.
- Until the game has said something about a command it was sent, `GET /commands` still shows it as `queued` (stored as `starting`).
- A `running` request ends when the script says `ended`, or when a later post shows its CPU no longer crafting that item (compared without the NBT tag suffix, which CPU stacks lack). With no known CPU it ends when no busy CPU crafts the item, or after 24 h ("no longer tracked").
- A timed-out command may in fact have started in-game, which its message says: check before requesting again.
- A request only ever reported as `started, result unknown` (game restarted mid-request) that then ends from the CPU list says the result is unknown, not "finished or cancelled".
- Timeouts are stored on posts (and the two command POSTs). `GET /commands` writes nothing: it shows an overdue command as timed out, with the same values the next post stores. Finished commands are deleted after 7 days, on a post.

Tables (both new; live: the SQL file above, with row level security; tests and fresh databases: `create_all`): `commands` (`id`, `base_id`, `kind`, `client_request_id` unique, `payload` JSON, `state`, `message`, `reason`, `cpu_name`, `created_at`, `sent_at`, `updated_at`, `finished_at`) and `game_caps` (`base_id`, `version`, `ignore_missing`, `cpu_names_json`, `updated_at`). No user identity, no IP. **(decided)** Not exposed publicly. **(decided)**

**(2026-12-25) `game_caps.cpu_names_json` may start with a `{"max_request": N}` element**, ahead of the CPU names: `[{"max_request": 9007199254740991}, "CPU-1", ...]`. It is there when the last post's `client.max_request` was a whole number of at least 1 (held to 2^53-1).

- Why: `game_caps` is already a live table, so a column of its own needs a hand-run `ALTER` and a backup. This needed neither.
- Rule: anything reading the list for CPU names must skip entries that are not strings.
- Planned: a real column, which replaces this element.

### 7.2 Delivery

`/update-crafts` accepts two bodies:

- the bare CPU list (older script): answered as before, never gets commands;
- `{"cpus": [...], "cpu_names": [...], "client": {"version": 2, "ignore_missing": true, "max_request": 9007199254740991}, "command_results": [{"id", "state", "message", "cpu_name"}]}`: the reply adds `"commands": [{"id", "kind", "payload", "created_at"}]` and `"acked": [ids]`.
- Every delivered command has `created_at` (the script rejects one without it): the stored creation time, always as `2026-12-24T12:00:00.000000+00:00` (UTC, six decimals), the same bytes on every redelivery. The script treats it as an opaque string (see 7.3). Results come back by `id` only.

- A command is resent in every reply while it is `queued` or `starting`. **(decided)** The script resends each result until its id is in `acked`.
- If command handling fails, the craft post is still stored and the reply has no `commands` / `acked`.
- The server must be deployed before the script: the old server refuses the new body.

Dashboard endpoints (bearer token): `POST /commands/request` `{"client_request_id", "item_key", "amount", "ignore_missing"}`, `POST /commands/cancel` `{"client_request_id", "cpu_name", "item_key"}`, `GET /commands` (last 24 h plus anything unfinished, newest first, at most 50, and `game: {last_post_age_s, commands_supported, ignore_missing_supported, max_request}`; `max_request` is the limit in 7.4, added 2026-12-25). `last_post_age_s` is rounded down to whole minutes so an idle poll answers 304. A poll's ETag comes from one small SELECT, so a 304 loads no rows. Browsers may cache the CORS preflight of `/login` and `/commands*` for 600 s. Both POSTs are idempotent on `client_request_id` and answer 409 until the last post came from a script that runs commands.

### 7.3 Never running a command twice

Resending means the script can receive the same command again. Running a request twice would start two crafts, so:

1. The script keeps a file of the commands it has started (`/home/craft_commands.done`), keyed on **id + `created_at`**. The id alone is not enough: a recreated or restored table numbers from 1 again, and a new command would be taken for an old, finished one.
2. Before executing, it appends that key to the file. Only then does it call `request` or `cancel`.
3. If the key is already in the file, it doesn't execute again; it just reports the stored result (or "started, result unknown" if the game restarted mid-command).

Writing the key first means a crash can lose a command, but never run it twice. Losing one is the safe failure for this project.

### 7.4 Request

Payload sent to the game: `{"item_key", "name", "damage", "kind", "label", "amount", "ignore_missing"}`, all but the last two copied from the server's latest inventory (the dashboard only names the `item_key`). `label` tells NBT variants apart (the tag is not sent: it can be large and the script does not use it). The script reports `running`, `rejected` (with the game's reason) or `ended`.

**(decided 2026-12-24)** Standard mode by default; a per-request "ignore missing ingredients" choice, accepted only when the game reports support.

**(decided 2026-12-05, limit updated 2026-12-25)** The most one request may ask for is the lowest of:

- `MAX_REQUEST_AMOUNT`, an optional server setting (environment variable);
- 2^53-1 = 9,007,199,254,740,991, the largest whole number that stays exact as a JSON number in the browser and in Lua;
- the script's `client.max_request`, or 2^31-1 = 2,147,483,647 when the last post had none (older script).

Requests above it are refused with a clear message, which says to update the script when the script is what blocks them. `MAX_REQUEST_AMOUNT` set to something that is not a whole number above 0 refuses every request. `amount` stays a plain JSON integer. No database column holds it: it is inside `commands.payload` (text).

### 7.5 Cancel

**(decided 2026-11-29)** The owner will give every crafting CPU a unique name in-game, and cancel targets a CPU by name.

Why not by position: a CPU probe on 2026-11-29 found `getCpus()` order stable over 10 seconds, but the order had changed since 2026-11-12 (the 1 GB CPU moved from position 1 to 18, and the count went from 21 to 22). Metadata can't substitute either: only 8 of 22 CPUs are distinguishable by storage and co-processor count.

Payload (built 2026-12-24): `{"cpu_name", "item_key", "label"}`. The server refuses up front if the latest post has no busy CPU with that name, the name is empty or shared, the CPU crafts another item, or a cancel for it is already pending. Before cancelling, the script re-reads `getCpus()` and refuses with a reason if:
- no CPU has that name, or more than one does;
- that CPU is not busy;
- it is now crafting something other than `item_key` (the craft finished and another started in between).

The craft-status payload gains `cpu_name` so the dashboard knows which CPU each craft is on (the script sends it from phase 1; the server stores it in `crafts.cpu_name` from 2026-12-24 and returns it from `/get-crafts` and `/api/crafts/<id>`; live column: `docs/sql/2026-12-24-craft-commands.sql`). A busy CPU with an empty or duplicate name is shown with cancel disabled and a note to name it in-game.

Confirmed on 2026-11-29: `finalOutput()` returns the output (label, size, name, damage) on a busy CPU, so the "still crafting the same thing" check works. Each CPU method call takes about 0.05 s (one tick).

**Efficiency fix for the craft-status script (phase 1):** it currently calls four methods on every CPU, busy or not: about 88 calls, roughly 4.4 s per cycle with 22 CPUs. The free `busy` field from `getCpus()` lets it skip idle CPUs, so only busy ones cost calls.

Named CPUs also make `request(amount, nil, cpuName)` usable, so a request could target a specific CPU later. Not planned for now.

### 7.6 Deploy check and rollback

`/summary` (what `gtnh-deploy` polls) answers 503 while the database lacks the column or a table from the SQL file, so a deploy ahead of the SQL fails and rolls itself back.

Rollback order: (1) the old script back in-game, (2) `sudo gtnh-deploy --rollback`, (3) optionally the SQL undo. After dropping and recreating `commands`, the done-file is safe because of the `created_at` key; deleting `/home/craft_commands.done` is still fine. Details: `docs/db-changes.md`.

## 8. Base identifier

Every new table gets `base_id` (default 1). There is one base today and no way to add another; this only avoids a migration if the project is ever opened to others. Adding `base_id` to the existing `crafts` table is deferred, since that needs an ALTER on live data (section 9).

## 9. Schema changes and migrations

`db.create_all()` creates missing tables but never alters existing ones. New tables can be added safely that way. For anything touching `crafts`, introduce Flask-Migrate (Alembic) with a first migration that adopts the current schema, and take a database backup before running any migration against production.

## 10. Build order

| Phase | Work | Agents |
|---|---|---|
| 0 | Base fixes + write-key rollout. **Done** 2026-12-05 (1c88d4c); verified live 2026-12-07 (a POST without the key gets 401). Leftover: unknown craft ids give a 500; the 404 fix is part of the dashboard-backend work (phase 3). | backend, reviewer |
| 1 | Inventory + craftables: Lua reader/uploader, backend endpoints, tables. **Live** 2026-12-06 (bfafd72; fluids 6d6d76f) | oc-dev, backend-dev, reviewer |
| 2 | Login + commands: backend, Lua executor with the done-file | backend-dev, oc-dev, reviewer |
| 3 | Dashboard redesign to the owner's design, against the phase 1–2 API (can start in parallel with mock data once the API shape is agreed) | frontend-dev, reviewer |

Each phase ends with the reviewer's check and an in-game test by the owner before production.

## 11. Open questions for the owner

1. ~~Refresh rates?~~ **Decided: yes**, inventory 5 min, craftables 30 min. The owner will watch the Supabase database for problems.
2. ~~Name the CPUs in-game?~~ **Decided: yes**, see 7.5.
3. ~~Hosting?~~ **Answered:** API on Render, database on Supabase, dashboard on Vercel. Bearer token, see section 6.
4. ~~Inventory history?~~ **Decided: none.** **SUPERSEDED 2026-12-06:** hourly, changes only, 7 days (see 5b).
5. ~~Request amount cap?~~ **Decided:** none for now, configurable, see 7.4.
6. ~~Build order?~~ **Decided 2026-12-05:** inventory first. Then (2026-12-06): app.py split, dashboard, request/cancel later.

## 12. Risks and unknowns

- Free-tier limits (checked 2026-12-05 from the providers' docs, not from the owner's dashboards):
  - **Render:** a free web service sleeps after 15 minutes with no requests, and each workspace gets 750 free instance hours a month. Using them all up suspends every free service until the next month. The game posts every minute, so the API never sleeps and uses about 744 hours in a 31-day month. That fits, but only if this is the only always-awake free service in the workspace.
  - **Supabase:** (storage figures here predate the 7-day inventory history and the 2-day sub-item trim; current numbers are in 5b) 500 MB per free project, and projects with low activity over 7 days get paused (with a warning email first). The game writes every minute, so pausing shouldn't happen while the base runs. Inventory adds roughly 6700 small rows, replaced every 5 minutes. The 14-day craft history is the bigger unknown: the owner should check the database size on the Supabase dashboard.
- Whether renaming a CPU changes its position or anything else is unknown, and no longer matters once cancel uses names.
- What `cancel()` does to sub-crafts and items in the CPU is undocumented.
- `request` with `prioritizePower` is undocumented and won't be used.
- The one bad `getItemsInNetwork()` read is unexplained; the guard in 4.3 limits its effect but doesn't explain it.
