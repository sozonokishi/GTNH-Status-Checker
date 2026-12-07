// SAMPLE DATA ONLY. Nothing here talks to the network.
// Each exported function mimics one endpoint, so a real fetch can replace it later.
import { plain } from './mcText'
import type {
  Change,
  CompletedCraftsResponse,
  CraftDetailResponse,
  CraftRow,
  CraftsResponse,
  Drop,
  DropsResponse,
  HistoryPoint,
  InventoryResponse,
  InventoryRow,
  ItemHistoryResponse,
  Kind,
  SummaryResponse,
  TotalsHistoryResponse,
  TotalsPoint,
} from './types'

export type Scenario = 'busy' | 'heavy' | 'quiet' | 'idle' | 'stale'

const HOUR = 3600_000
// Proposed defaults for DROP_ALERT_MIN_SIZE (owner to confirm): one stack of items, 16 buckets of fluid.
const DROP_MIN_ITEM = 64
const DROP_MIN_FLUID = 16_000
const MIN = 60_000

function hash(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619)
  return h >>> 0
}
function rng(seed: number) {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const iso = (t: number) => new Date(t).toISOString()

// ---------------------------------------------------------------- inventory

// A frozen copy of the live inventory (gitignored, written by the icon build step).
// It gives the sample real item_keys, so real icons show up.
// Optional: a missing file gives an empty list, so a fresh clone still builds.
const LIVE: InventoryRow[] =
  (Object.values(import.meta.glob('./liveSample.json', { eager: true, import: 'default' }))[0] as InventoryRow[] | undefined) ?? []
const LIVE_BY_LABEL = new Map<string, InventoryRow>()
for (const r of LIVE) if (!LIVE_BY_LABEL.has(r.label)) LIVE_BY_LABEL.set(r.label, r)

const row = (label: string, size: number, kind: Kind = 'item', craftable = false, name?: string): InventoryRow => {
  const real = LIVE_BY_LABEL.get(label)
  if (real && real.kind === kind) return { ...real, size, craftable }
  const id = name ?? (kind === 'fluid' ? label.toLowerCase().replace(/\s+/g, '.') : ['gregtech', 'dreamcraft', 'miscutils'][hash(label) % 3] + ':gt.metaitem.' + (hash(label) % 99))
  const damage = kind === 'fluid' ? 0 : hash(label) % 32000
  return { item_key: kind === 'fluid' ? `fluid:${id}` : `${id}:${damage}`, name: id, damage, label, size, craftable, kind }
}

// Real names from the base. Sizes of the first group are the owner's real numbers.
const HAND: InventoryRow[] = [
  row('Proteus Stone Dust', 51_624_888_003, 'item', true),
  row('Gold Nanites', 0, 'item', true),
  row('Black Hole Seed', 3, 'item', true),
  row('Eternal Magnetic Chassis', 6, 'item', true),
  row('Dyson Swarm Ground Unit', 48, 'item', true),
  row('Molten SpaceTime', 53_461_035, 'fluid', true),
  row('Mutated Living Solder', 3_233_867_572, 'fluid', true),
  row('Water', 4_503_599_627_370_495, 'fluid', false),
  row('Molten Dragonblood', 9_870_400, 'fluid', true),
  row('Stone', 9_090_779, 'item', false, 'minecraft:stone'),
  row('Cobblestone', 214_903_112, 'item', false, 'minecraft:cobblestone'),
  row('Neutronium Plate', 2_816, 'item', true),
  row('Hypogen Ingot', 1_024, 'item', true),
  row('Raw Starlight Catalyst', 27, 'item', true),
  row('Transcendentally Amplified Magnetic Confinement Field Generator Casing (Mk. III, Tier 14)', 2, 'item', true),
  row('Molten Shirabon', 12_960_000, 'fluid', true),
  row('Liquid Helium', 188_000_000_000, 'fluid', true),
  row('Oxygen Gas', 7_412_990_300, 'fluid', true),
]

const MATERIALS = [
  'Iron', 'Copper', 'Tin', 'Gold', 'Silver', 'Lead', 'Nickel', 'Zinc', 'Aluminium', 'Titanium',
  'Tungsten', 'Chrome', 'Platinum', 'Iridium', 'Osmium', 'Naquadah', 'Duranium', 'Neutronium',
  'Draconium', 'Cerium', 'Holmium', 'Bismuth', 'Steel', 'Bronze', 'Electrum', 'Palladium',
]
const FORMS = ['Dust', 'Ingot', 'Plate', 'Gear', 'Rod', 'Wire']

function filler(): InventoryRow[] {
  const r = rng(42)
  const out: InventoryRow[] = []
  for (const m of MATERIALS) {
    for (const f of FORMS) {
      if (r() < 0.45) continue
      const size = Math.round(Math.pow(10, 1 + r() * 8.5))
      out.push(row(`${m} ${f}`, r() < 0.04 ? 0 : size, 'item', r() < 0.55))
    }
    if (r() < 0.7) out.push(row(`Molten ${m}`, Math.round(Math.pow(10, 3 + r() * 6.5)), 'fluid', r() < 0.6))
  }
  return out
}

// Two drops are applied on top of the base inventory in the "busy" sample.
// The sample's own numbers for HAND rows win over the live copy.
function baseInventory(): InventoryRow[] {
  if (LIVE.length === 0) return [...HAND, ...filler()]
  const hand = new Set(HAND.map((r) => r.item_key))
  return [...HAND, ...LIVE.filter((r) => !hand.has(r.item_key))]
}

// -------------------------------------------------------------------- crafts

const CRAFTS_BUSY: CraftRow[] = [
  { craft_id: 101, output_label: 'Molten Dragonblood', remaining_size: 48_112_640, stuck_count: 9 },
  { craft_id: 102, output_label: 'Dyson Swarm Ground Unit', remaining_size: 48, stuck_count: 31 },
  { craft_id: 103, output_label: 'Black Hole Seed', remaining_size: 2, stuck_count: 0 },
  { craft_id: 104, output_label: 'Eternal Magnetic Chassis', remaining_size: 16, stuck_count: 3 },
  { craft_id: 105, output_label: 'Hypogen Ingot', remaining_size: 256, stuck_count: 1 },
  { craft_id: 106, output_label: 'Neutronium Plate', remaining_size: 1_024, stuck_count: 0 },
  {
    craft_id: 107,
    output_label: 'Transcendentally Amplified Magnetic Confinement Field Generator Casing (Mk. III, Tier 14)',
    remaining_size: 6,
    stuck_count: 5,
  },
]
const CRAFTS_QUIET: CraftRow[] = [
  { craft_id: 103, output_label: 'Black Hole Seed', remaining_size: 2, stuck_count: 0 },
  { craft_id: 104, output_label: 'Eternal Magnetic Chassis', remaining_size: 16, stuck_count: 1 },
  { craft_id: 106, output_label: 'Neutronium Plate', remaining_size: 1_024, stuck_count: 0 },
]

const DETAIL: Record<number, CraftDetailResponse> = {
  // Waiting on a pending fluid that is not arriving
  101: {
    pending: [
      { label: 'Molten Draconium', size: 7_200_000, unchanged: true },
      { label: 'Liquid Helium', size: 1_000_000 },
    ],
    active: [
      { label: 'Draconium Dust', size: 1_024 },
      { label: 'Oxygen Gas', size: 48_000 },
    ],
  },
  // Stuck on GregTech intermediates that are not being produced
  102: {
    pending: [
      { label: 'Eternal Magnetic Chassis', size: 16, unchanged: true },
      { label: 'Hypogen Ingot', size: 192, unchanged: true },
      { label: 'Quantum Processor', size: 96 },
    ],
    active: [{ label: 'Neutronium Plate', size: 48 }],
  },
  107: {
    pending: [{ label: 'Mutated Living Solder', size: 3_000, unchanged: true }],
    active: [{ label: 'Neutronium Gear', size: 12 }],
  },
}

export function craftDetail(id: number): CraftDetailResponse {
  if (DETAIL[id]) return DETAIL[id]
  const r = rng(id)
  const pool = ['Draconium Dust', 'Molten Draconium', 'Neutronium Gear', 'Gold Nanites', 'Proteus Stone Dust', 'Oxygen Gas', 'Quantum Processor']
  const pick = () => pool[Math.floor(r() * pool.length)]
  const mk = (n: number) =>
    Array.from({ length: n }, () => ({ label: pick(), size: Math.round(Math.pow(10, r() * 6)) })).filter(
      (v, i, a) => a.findIndex((x) => x.label === v.label) === i,
    )
  return { active: mk(2 + Math.floor(r() * 2)), pending: id === 103 ? [] : mk(1 + Math.floor(r() * 3)) }
}

// --------------------------------------------------------------- the "server"

export interface MockServer {
  summary: SummaryResponse
  crafts: CraftsResponse
  completed: CompletedCraftsResponse
  drops: DropsResponse
  totalsHistory: TotalsHistoryResponse
  inventoryRows: InventoryRow[]
  stuckThreshold: number
}

function busyDrops(now: number, rows: InventoryRow[]): Drop[] {
  const spec: [string, number][] = [
    ['Molten SpaceTime', 91_200_000],
    ['Eternal Magnetic Chassis', 14],
    ['Mutated Living Solder', 4_810_000_000],
    ['Proteus Stone Dust', 68_900_000_000],
  ]
  const drops: Drop[] = []
  for (const [label, before] of spec) {
    const r = rows.find((x) => x.label === label)!
    drops.push({
      item_key: r.item_key,
      label,
      kind: r.kind,
      before,
      after: r.size,
      pct_change: Math.round(((r.size - before) / before) * 1000) / 10,
      before_at: iso(now - 2 * HOUR),
      after_at: iso(now - 6 * MIN),
    })
  }
  return drops
}

// "Very busy" sample: lots of everything, to see how the cards cope with long lists.
// Names come from the base inventory (so they get real icons); fixed seeds keep it the same on every load.
function heavySample(now: number, rows: InventoryRow[]) {
  const r = rng(4242)
  const pool = rows.filter((x) => x.kind === 'item' && x.size > 0)
  const used = new Set<string>()
  const pickRow = () => {
    //prefer names not used yet; a small sample (no live copy) may run out, then repeats are fine
    for (let tries = 0; ; tries++) {
      const x = pool[Math.floor(r() * pool.length)]
      if (!used.has(x.label) || tries > 200) {
        used.add(x.label)
        return x
      }
    }
  }
  const crafts: CraftRow[] = []
  // 30 stuck (5..120 min) and 8 running or paused below the threshold
  for (let i = 0; i < 38; i++) {
    const stuck = i < 30 ? 5 + Math.floor(Math.pow(r(), 2) * 116) : Math.floor(r() * 5)
    crafts.push({ craft_id: 500 + i, output_label: pickRow().label, remaining_size: Math.max(1, Math.round(Math.pow(10, r() * 7))), stuck_count: stuck })
  }
  const completed = Array.from({ length: 12 }, (_, i) => ({
    output_label: pickRow().label,
    last_remaining_size: Math.round(Math.pow(10, r() * 5)),
    completed_at: iso(now - (2 + i * 4.8) * MIN),
  }))
  const drops: Drop[] = Array.from({ length: 15 }, () => {
    const x = pickRow()
    const pct = -(25 + Math.round(r() * 700) / 10) // -25% .. -95%
    const before = Math.round(x.size / (1 + pct / 100))
    return {
      item_key: x.item_key, label: x.label, kind: x.kind, before, after: x.size,
      pct_change: pct, before_at: iso(now - 2 * HOUR), after_at: iso(now - 6 * MIN),
    }
  }).sort((a, b) => a.pct_change - b.pct_change)
  return { crafts, completed, drops }
}

export function buildServer(scenario: Scenario, now: number): MockServer {
  const rows = baseInventory()
  const busy = scenario === 'busy' || scenario === 'stale'
  const heavy = scenario === 'heavy' ? heavySample(now, rows) : null
  const crafts = heavy ? heavy.crafts : busy ? CRAFTS_BUSY : scenario === 'quiet' ? CRAFTS_QUIET : []
  //the server ignores drops from small amounts (DROP_ALERT_MIN_SIZE): the sample keeps them in
  //its raw list on purpose (e.g. Eternal Magnetic Chassis 14 -> 6) so the filter can be seen working
  const drops = (heavy ? heavy.drops : busy ? busyDrops(now, rows) : []).filter(
    (d) => d.before >= (d.kind === 'fluid' ? DROP_MIN_FLUID : DROP_MIN_ITEM),
  )
  const completed = heavy
    ? heavy.completed
    : busy
    ? [
        { output_label: 'Gold Nanites', last_remaining_size: 64, completed_at: iso(now - 24 * MIN) },
        { output_label: 'Raw Starlight Catalyst', last_remaining_size: 8, completed_at: iso(now - 47 * MIN) },
        { output_label: 'Molten Shirabon', last_remaining_size: 1_440_000, completed_at: iso(now - 52 * MIN) },
      ]
    : []
  const craftsAt = scenario === 'stale' ? now - 14 * MIN : now - 38_000
  //both feeds come from the same in-game script, so "Feed stopped" stops both
  const invAt = scenario === 'stale' ? now - 17 * MIN : now - 3.2 * MIN
  const threshold = 5
  const stuck = crafts.filter((c) => c.stuck_count >= threshold).length
  const totals = {
    items_in_stock: rows.filter((r) => r.kind === 'item' && r.size > 0).length + (LIVE.length ? 0 : 3880),
    fluids_in_stock: rows.filter((r) => r.kind === 'fluid' && r.size > 0).length + (LIVE.length ? 0 : 365),
    craftables: rows.filter((r) => r.craftable).length + (LIVE.length ? 0 : 4720),
  }
  return {
    summary: {
      status: 'Success',
      crafts_updated_at: iso(craftsAt),
      inventory_updated_at: iso(invAt),
      stuck_threshold: threshold,
      totals,
      counts: { crafts_in_progress: crafts.length, stuck, completed_last_hour: completed.length, drops: drops.length },
    },
    crafts: { status: 'Success', updated_at: iso(craftsAt), data: crafts },
    completed: { status: 'Success', hours: 1, data: completed },
    drops: { status: 'Success', ratio: 0.25, window_hours: 1, min_item: DROP_MIN_ITEM, min_fluid: DROP_MIN_FLUID, data: drops },
    totalsHistory: totalsHistory(totals, now),
    inventoryRows: rows,
    stuckThreshold: threshold,
  }
}

// ----------------------------------------------------------------- endpoints

export type ChangeHours = 1 | 24 | 168

export interface InventoryQuery {
  search: string
  kind: Kind | 'all'
  sort: 'label' | 'size' | 'change'
  order: 'asc' | 'desc'
  change_hours: ChangeHours // window for the change column and the change sort
  include_empty: boolean
  page: number
  page_size: number
}

export function queryInventory(s: MockServer, q: InventoryQuery): InventoryResponse {
  const needle = q.search.trim().toLowerCase()
  let list = s.inventoryRows.filter(
    (r) =>
      (q.kind === 'all' || r.kind === q.kind) &&
      (q.include_empty ? r.size > 0 || r.craftable : r.size > 0) &&
      (!needle || plain(r.label).toLowerCase().includes(needle) || r.name.toLowerCase().includes(needle)),
  )
  const dir = q.order === 'asc' ? 1 : -1
  const ch = changesFor(s, q.change_hours)
  list = [...list].sort((a, b) => {
    if (q.sort === 'change') {
      // biggest fall first (asc) or biggest rise first (desc); items with too little stock to
      // compare always go last, by name
      const ca = ch.get(a.item_key) ?? null
      const cb = ch.get(b.item_key) ?? null
      if (!ca || !cb) return ca ? -1 : cb ? 1 : plain(a.label).localeCompare(plain(b.label))
      return (ca.pct - cb.pct) * dir || plain(a.label).localeCompare(plain(b.label))
    }
    if (q.sort === 'size') {
      // /inventory mixes units (items = count, fluids = mB); group by kind so
      // sorting by amount never compares a count with millibuckets.
      if (a.kind !== b.kind) return a.kind === 'item' ? -1 : 1
      return (a.size - b.size) * dir || plain(a.label).localeCompare(plain(b.label))
    }
    return plain(a.label).localeCompare(plain(b.label)) * dir
  })
  const items = list.slice((q.page - 1) * q.page_size, q.page * q.page_size)
  return {
    status: 'Success',
    updated_at: s.summary.inventory_updated_at,
    total: list.length,
    page: q.page,
    page_size: q.page_size,
    items,
    changes: Object.fromEntries(items.map((r) => [r.item_key, ch.get(r.item_key) ?? null])),
  }
}

// Change over the last 1 / 24 / 168 hours for every stocked item, from the same made-up history
// as the item window's chart. Worked out once per sample and window, then cached.
const changeCache = new WeakMap<MockServer, Map<ChangeHours, Map<string, Change | null>>>()
function changesFor(s: MockServer, hours: ChangeHours): Map<string, Change | null> {
  let byWindow = changeCache.get(s)
  if (!byWindow) changeCache.set(s, (byWindow = new Map()))
  let m = byWindow.get(hours)
  if (m) return m
  m = new Map()
  const drops = new Map(s.drops.data.map((d) => [d.item_key, d]))
  for (const item of s.inventoryRows) {
    if (item.size === 0 && !item.craftable) continue
    const v = historyValues(item, drops.get(item.item_key))
    const before = v[HOURS - 1 - hours] ?? v[0]
    const min = item.kind === 'fluid' ? DROP_MIN_FLUID : DROP_MIN_ITEM
    m.set(item.item_key, before >= min ? { before, pct: Math.round(((item.size - before) / before) * 1000) / 10 } : null)
  }
  byWindow.set(hours, m)
  return m
}

function hourStart(now: number) {
  return Math.floor(now / HOUR) * HOUR
}
const HOURS = 168

function totalsHistory(cur: MockServer['summary']['totals'], now: number): TotalsHistoryResponse {
  const r = rng(7)
  const h0 = hourStart(now)
  const walk = (end: number, vol: number, drift: number) => {
    const v: number[] = new Array(HOURS)
    v[HOURS - 1] = end
    for (let i = HOURS - 2; i >= 0; i--) v[i] = Math.max(1, Math.round(v[i + 1] * (1 + (r() - 0.5) * vol - drift)))
    return v
  }
  const a = walk(cur.items_in_stock, 0.012, 0.0003)
  const b = walk(cur.fluids_in_stock, 0.02, 0.0001)
  const c = walk(cur.craftables, 0.004, 0.0006)
  const points: TotalsPoint[] = a.map((_, i) => ({
    t: iso(h0 - (HOURS - 1 - i) * HOUR),
    items_in_stock: a[i],
    fluids_in_stock: b[i],
    craftables: c[i],
  }))
  return { status: 'Success', days: 7, points }
}

// One amount per hour for the last 7 days, oldest first; the last value is the current amount.
function historyValues(item: InventoryRow, drop: Drop | undefined): number[] {
  const itemKey = item.item_key
  const r = rng(hash(itemKey))
  const v: number[] = new Array(HOURS)
  v[HOURS - 1] = item.size
  // A drop landed within the last hour or two; the walk starts from `before`.
  v[HOURS - 2] = drop ? drop.before : item.size
  // Sample variety: about half the drops are a steady drain over the last ~12 hours
  // (still falling), the rest a one-off spend (flat, then one step down).
  let from = HOURS - 3
  if (drop && hash(itemKey) % 2 === 0) {
    for (let k = 3; k <= 13; k++) v[HOURS - k] = Math.round(v[HOURS - k + 1] * 1.12)
    from = HOURS - 14
  }
  const volatility = item.size > 0 ? 0.04 + r() * 0.1 : 0
  for (let i = from; i >= 0; i--) {
    // Most hours nothing changes (the server stores changes only).
    const base = v[i + 1]
    v[i] = r() < 0.55 ? base : Math.max(0, Math.round(base * (1 + (r() - 0.5) * 2 * volatility)))
  }
  if (item.size === 0) v.fill(0)
  return v
}

export function itemHistory(s: MockServer, itemKey: string, now: number): ItemHistoryResponse {
  const item = s.inventoryRows.find((x) => x.item_key === itemKey)!
  const drop = s.drops.data.find((d) => d.item_key === itemKey)
  const h0 = hourStart(now)
  const v = historyValues(item, drop)
  const pts: HistoryPoint[] = []
  for (let i = 0; i < HOURS; i++) {
    if (i === 0 || v[i] !== v[i - 1]) pts.push({ t: iso(h0 - (HOURS - 1 - i) * HOUR), size: v[i] })
  }
  return { status: 'Success', item_key: itemKey, label: item.label, kind: item.kind, days: 7, points: pts }
}
