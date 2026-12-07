// One interface per planned endpoint. Field names for /get-crafts and
// /api/crafts/<id> match the live API; the others are PROPOSED shapes
// (see docs/design-v2.md section 5a/5b) and may change when the backend is built.
// Amounts: items are counts, fluids are mB. Timestamps are ISO-8601 UTC strings.

export type Kind = 'item' | 'fluid'

// GET /get-crafts?latest=true  (exists today; `updated_at` is a proposed addition)
export interface CraftRow {
  craft_id: number
  output_label: string
  remaining_size: number
  stuck_count: number // consecutive 1-minute snapshots without progress
}
export interface CraftsResponse {
  status: 'Success'
  updated_at: string | null // time of the newest craft post; null if never
  data: CraftRow[]
}

// GET /api/crafts/<id>  (exists today)
export interface SubItem {
  label: string
  size: number
  // PROPOSED: true when this sub-item's amount did not change across the craft's
  // stuck period (server compares the last stuck_count snapshots). Likely culprit.
  unchanged?: boolean
}
export interface CraftDetailResponse {
  active: SubItem[]
  pending: SubItem[]
}

// GET /crafts/completed?hours=1  (proposed)
export interface CompletedCraft {
  output_label: string
  last_remaining_size: number
  completed_at: string
  // The game cannot tell "finished" from "cancelled".
}
export interface CompletedCraftsResponse {
  status: 'Success'
  hours: number
  data: CompletedCraft[]
}

// GET /inventory/drops  (proposed): fell by >= ratio since the point >= window_hours old
export interface Drop {
  item_key: string
  label: string
  kind: Kind
  before: number
  after: number
  pct_change: number // negative, e.g. -41.4
  before_at: string
  after_at: string
}
export interface DropsResponse {
  status: 'Success'
  ratio: number // 0.25
  window_hours: number // 1
  // PROPOSED: drops only count when the earlier amount was at least this much,
  // so small stacks (14 -> 6 is "-57%") don't raise alerts. Items: count; fluids: mB.
  min_item: number // 64 (one stack)
  min_fluid: number // 16000 mB (16 buckets)
  data: Drop[]
}

// GET /inventory/history?item_key=...&days=7  (proposed). Hourly, CHANGES ONLY:
// the first point is the baseline, later points appear only when the amount moved
// (0 = vanished). The client holds each value until the next point.
export interface HistoryPoint {
  t: string
  size: number
}
export interface ItemHistoryResponse {
  status: 'Success'
  item_key: string
  label: string
  kind: Kind
  days: number
  points: HistoryPoint[]
}

// GET /inventory/totals-history?days=7  (proposed). One row per hour.
export interface TotalsPoint {
  t: string
  items_in_stock: number
  fluids_in_stock: number
  craftables: number
}
export interface TotalsHistoryResponse {
  status: 'Success'
  days: number
  points: TotalsPoint[]
}

// GET /inventory?search=&kind=&sort=label|size&order=&include_empty=&page=&page_size=  (exists)
export interface InventoryRow {
  item_key: string
  name: string // internal id, e.g. "gregtech:gt.metaitem.01"
  damage: number
  label: string
  size: number
  craftable: boolean
  kind: Kind
}
export interface InventoryResponse {
  status: 'Success'
  updated_at: string | null // committed_at of the current snapshot
  total: number
  page: number
  page_size: number
  items: InventoryRow[]
  // PROPOSED (with ?change_hours=1|24|168): each listed item's change over that window,
  // from inventory history. null = too little stock at the start to compare (below the
  // drop minimums), so the % would be noise. Also lets the server sort by change.
  changes?: Record<string, Change | null>
}

export interface Change {
  before: number // amount at the start of the window
  pct: number // -41.5 = fell 41.5%
}

// GET /summary  (proposed): everything the top of the page needs in one cheap call
export interface SummaryResponse {
  status: 'Success'
  crafts_updated_at: string | null
  inventory_updated_at: string | null
  stuck_threshold: number // default 5
  totals: { items_in_stock: number; fluids_in_stock: number; craftables: number }
  counts: {
    crafts_in_progress: number
    stuck: number
    completed_last_hour: number
    drops: number
  }
}
