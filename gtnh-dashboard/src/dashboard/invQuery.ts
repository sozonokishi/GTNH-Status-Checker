// Inventory queries by key list (POST /inventory/query), for favourites, the ignored count and the Watched panel.
import { postJson } from './api'
import { MAX_KEYS } from './prefs'
import { plain } from './mcText'
import type { HistoryPoint, InventoryQueryBody, InventoryResponse, InventoryRow } from './types'

export function chunk<T>(list: T[], n: number): T[][] {
  const out: T[][] = []
  for (let i = 0; i < list.length; i += n) out.push(list.slice(i, i + n))
  return out
}

// One request per MAX_KEYS keys, in parallel. An empty key list makes no request.
// A chunk with more rows than one page (NBT variants share a key) is paged through, so nothing is dropped silently.
export function queryByKeys(base: InventoryQueryBody, keys: string[], signal: AbortSignal): Promise<InventoryResponse[]> {
  const one = async (k: string[]): Promise<InventoryResponse> => {
    const first = await postJson<InventoryResponse>('/inventory/query', { ...base, keys: k, page: 1 }, signal)
    if (base.keys_only && Array.isArray(first.matched_keys)) return { ...first, items: [] } // new server: keys only, nothing to page
    const items = [...first.items]
    for (let page = 2; items.length < first.total && page <= 20; page++) {
      const more = await postJson<InventoryResponse>('/inventory/query', { ...base, keys: k, page }, signal)
      if (more.items.length === 0) break
      items.push(...more.items)
    }
    return { ...first, items }
  }
  return Promise.all(chunk(keys, MAX_KEYS).map(one))
}

export interface Merged {
  items: InventoryRow[]
  changes: NonNullable<InventoryResponse['changes']>
  missing: string[]
  updated_at: string | null
  history_since: string | null
  total: number
  points: Record<string, HistoryPoint[]>
  points_until: string | null
}

// Joins the answers of several chunks. One chunk keeps the server's order; several are re-sorted here the same way
// (name; amount with items before fluids; change with the biggest fall first).
export function mergeChunks(rs: InventoryResponse[], sort: 'label' | 'size' | 'change', order: 'asc' | 'desc'): Merged {
  const items = rs.flatMap((r) => r.items)
  const changes = Object.assign({}, ...rs.map((r) => r.changes ?? {})) as Merged['changes']
  if (rs.length > 1) {
    const dir = order === 'asc' ? 1 : -1
    const pct = (k: string) => changes[k]?.pct ?? null
    items.sort((a, b) => {
      if (sort === 'label') return dir * plain(a.label).localeCompare(plain(b.label))
      if (sort === 'size') return a.kind !== b.kind ? (a.kind === 'item' ? -1 : 1) : dir * (a.size - b.size)
      const pa = pct(a.item_key)
      const pb = pct(b.item_key)
      if (pa === null || pb === null) return pa === pb ? 0 : pa === null ? 1 : -1
      return dir * (pa - pb)
    })
  }
  return {
    items,
    changes,
    missing: rs.flatMap((r) => r.missing ?? []),
    updated_at: rs[0]?.updated_at ?? null,
    history_since: rs[0]?.history_since ?? null,
    total: items.length,
    points: Object.assign({}, ...rs.map((r) => r.points ?? {})) as Merged['points'],
    points_until: rs[0]?.points_until ?? null,
  }
}
