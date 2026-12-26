// One interface per API endpoint, matching what the backend sends (crafts.py, inventory.py, summary.py).
// Amounts: items are counts, fluids are mB. Timestamps are ISO-8601 UTC strings.
// item_key is null on craft rows stored before 2026-12-07; use `item_key ?? labelKey(label)` for icons.

export type Kind = 'item' | 'fluid'
export type ChangeHours = 1 | 24 | 168

// GET /get-crafts?latest=true
export interface CraftRow {
  craft_id: number
  output_label: string
  item_key: string | null
  remaining_size: number
  stuck_count: number // consecutive 1-minute snapshots without progress
  batch_id?: number
  cpu_name?: string | null // null: unnamed CPU; absent: a server from before the column
}
export interface SkippedCpu {
  entry: number
  reason: string
}
export interface CraftsResponse {
  status: 'Success'
  updated_at: string | null // time of the newest craft post; null if never
  stuck_threshold: number
  skipped_count: number // busy CPUs the last post couldn't read
  skipped: SkippedCpu[]
  data: CraftRow[]
}

// GET /api/crafts/<id>
export interface SubItem {
  label: string
  size: number
  item_key: string | null
  unchanged_minutes: number // how long this amount has stayed the same
  unchanged: boolean // the likely blocker of a stuck craft
}
export interface CraftDetailResponse {
  craft_id: number
  output_label: string
  item_key: string | null
  stuck_count: number
  stuck: boolean
  stuck_threshold: number
  cpu_name?: string | null
  active: SubItem[]
  pending: SubItem[]
}

// GET /crafts/completed?hours=1
export interface CompletedCraft {
  output_label: string
  item_key: string | null
  last_remaining_size: number
  completed_at: string
  // The game cannot tell "finished" from "cancelled".
}
export interface CompletedCraftsResponse {
  status: 'Success'
  hours: number
  data: CompletedCraft[]
}

// Hourly history, CHANGES ONLY: the first point is the baseline, later points appear only when the
// amount moved (0 = vanished). The client holds each value until the next point.
export interface HistoryPoint {
  t: string
  size: number
}

// GET /inventory/drops: fell by >= ratio since the point >= window_hours old
export interface Drop {
  item_key: string
  label: string
  kind: Kind
  before: number
  after: number
  pct_change: number // negative, e.g. -41.4
  before_at: string
  after_at: string
  points: HistoryPoint[] // last 24 hours, for the sparkline
}
export interface DropsResponse {
  status: 'Success'
  ratio: number // 0.25
  window_hours: number // 1
  // Drops only count when the earlier amount was at least this much (items: count; fluids: mB).
  min_item: number
  min_fluid: number
  before_at: string | null
  after_at: string | null
  data: Drop[]
}

// GET /inventory/history?item_key=...&days=7. 404 when the key was never in stock.
export interface ItemHistoryResponse {
  status: 'Success'
  item_key: string
  label: string
  kind: Kind
  days: number
  points: HistoryPoint[]
}

// GET /inventory?search=&kind=&sort=label|size|change&order=&change_hours=&include_empty=&page=&page_size=
export interface InventoryRow {
  item_key: string
  name: string // internal id, e.g. "gregtech:gt.metaitem.01"
  damage: number
  label: string
  size: number
  craftable: boolean
  kind: Kind
}
export interface Change {
  before: number // amount at the start of the window
  pct: number // -41.5 = fell 41.5%
}
export interface InventoryResponse {
  status: 'Success'
  updated_at: string | null // committed_at of the current snapshot
  total: number
  page: number
  page_size: number
  items: InventoryRow[]
  // Only with ?change_hours=1|24|168. null = no comparable amount yet (history too short,
  // or too little stock at the start), so the % would be noise.
  change_hours?: ChangeHours
  history_since?: string | null // when hourly history began
  changes?: Record<string, Change | null>
  // POST /inventory/query with `keys` only: the keys that have no row at all in the current snapshot
  missing?: string[]
  // POST /inventory/query with `sparkline: true` and `keys`, page 1 only: the last 24h per requested key (same shape as Drop.points),
  // and the time of the latest hourly point. Older servers ignore the flag and send neither.
  points?: Record<string, HistoryPoint[]>
  points_until?: string | null
  // POST /inventory/query with `keys_only: true`: the distinct item_keys among all matches (not paged), with no `items`.
  // Older servers ignore the flag and send `items` instead: count their keys (matchedKeys in matchedKeys.ts).
  matched_keys?: string[]
}

// POST /inventory/query body: the GET /inventory parameters as JSON, plus two key lists.
// keys (at most 500): only these rows; include_empty then defaults to true.
// exclude (at most 2000): leave these rows out, before the total and the paging are worked out.
export interface InventoryQueryBody {
  page?: number
  page_size?: number
  sort?: 'label' | 'size' | 'change'
  order?: 'asc' | 'desc'
  change_hours?: ChangeHours
  include_empty?: boolean
  kind?: Kind
  search?: string
  keys?: string[]
  exclude?: string[]
  sparkline?: boolean // only with keys
  keys_only?: boolean // reply with the distinct matching item_keys only (`matched_keys`), no rows; for counting
}

// GET /summary: everything the top of the page needs in one cheap call
export interface SummaryResponse {
  status: 'Success'
  crafts_updated_at: string | null
  inventory_updated_at: string | null
  history_updated_at: string | null // newest hourly history point (drops are judged on it)
  stuck_threshold: number // default 5
  totals: { items_in_stock: number; fluids_in_stock: number; craftables: number }
  counts: {
    crafts_in_progress: number
    stuck: number
    completed_last_hour: number
    drops: number
  }
}

// What the item window needs to know about the item that was clicked.
export interface ItemRef {
  item_key: string
  label: string
  kind: Kind
  size: number
  name?: string
  craftable?: boolean
}

// GET /commands and the two command POSTs (commands.py). Control login only.
export type CommandState = 'queued' | 'starting' | 'running' | 'ended' | 'rejected' | 'expired'
export interface Command {
  id: number
  kind: 'request' | 'cancel'
  client_request_id: string
  state: CommandState
  message: string | null
  cpu_name: string | null
  item_key: string | null
  label: string | null
  amount: number | null // requests only
  ignore_missing: boolean | null
  created_at: string
  sent_at: string | null
  updated_at: string
  finished_at: string | null
}
export interface GameInfo {
  last_post_age_s: number | null // whole minutes, in seconds
  commands_supported: boolean
  ignore_missing_supported: boolean | null
  max_request?: number // the largest amount a request may ask for now; older servers leave it out
}
export interface CommandsResponse {
  commands: Command[] // newest first
  game: GameInfo
}
export interface CommandReply {
  status: 'Success'
  command: Command
}
