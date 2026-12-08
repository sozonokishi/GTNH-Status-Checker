// Per-browser favourites and ignore lists.
//
// Four lists: for each of "items" (inventory items and fluids) and "crafts", a favourites list and an
// ignore list. Identity is always the item_key (crafts: item_key, or "label:<label>" for rows stored
// before item_key existed). The label and kind are stored next to each key only so the Manage and
// Watched views can still show a name when the item is gone from the inventory.
//
// Saved in localStorage under one versioned key. Every read and write is wrapped: private mode, a full
// quota or corrupt JSON never crash the page (the lists are then empty, or kept in memory only).
// The rest of the app only uses usePrefs() and the PrefsStore shape, so a server-backed store (for
// example after a login exists) can replace createLocalStore() without touching the components.
import { useSyncExternalStore } from 'react'
import type { Kind } from './types'

export type ListId = 'items' | 'crafts'
export type Which = 'fav' | 'ignore'

export interface PrefEntry {
  key: string
  label: string
  kind?: Kind
}
export interface Prefs {
  v: 1
  items: Record<Which, PrefEntry[]>
  crafts: Record<Which, PrefEntry[]>
}

export const STORAGE_KEY = 'gtnh.prefs.v1'
export const MAX_KEYS = 500 // most keys the server takes in one `keys` list
export const MAX_EXCLUDE = 2000 // most keys the server takes in `exclude`
const MAX_LIST = 5000 // sanity cap on what is read back from storage

// Crafts, sub-items and completed crafts carry an item_key, except rows stored before 2026-12-07.
export const labelKey = (label: string) => `label:${label}`
export const keyOf = (x: { item_key: string | null }, label: string) => x.item_key ?? labelKey(label)

interface Snapshot {
  prefs: Prefs
  sets: Record<ListId, Record<Which, Set<string>>>
  keys: Record<ListId, Record<Which, string[]>> // oldest first
  persisted: boolean // false: the browser refused to save, the lists only live until the tab closes
}

export interface PrefsStore {
  getSnapshot(): Snapshot
  subscribe(cb: () => void): () => void
  toggle(list: ListId, which: Which, entry: PrefEntry): void
  remove(list: ListId, which: Which, key: string): void
}

const empty = (): Prefs => ({ v: 1, items: { fav: [], ignore: [] }, crafts: { fav: [], ignore: [] } })

function cleanList(x: unknown): PrefEntry[] {
  if (!Array.isArray(x)) return []
  const seen = new Set<string>()
  const out: PrefEntry[] = []
  for (const e of x) {
    if (!e || typeof e !== 'object') continue
    const { key, label, kind } = e as Record<string, unknown>
    if (typeof key !== 'string' || key === '' || key.includes('\0') || seen.has(key)) continue
    seen.add(key)
    out.push({ key, label: typeof label === 'string' && label ? label : key, ...(kind === 'item' || kind === 'fluid' ? { kind } : {}) })
  }
  return out.slice(-MAX_LIST)
}

function cleanPair(x: unknown): Record<Which, PrefEntry[]> {
  const o = (x && typeof x === 'object' ? x : {}) as Record<string, unknown>
  const fav = cleanList(o.fav)
  const inFav = new Set(fav.map((e) => e.key))
  // a key can't be in both lists; if storage says so, the favourite wins (an ignore hides things, so it is the one to drop)
  return { fav, ignore: cleanList(o.ignore).filter((e) => !inFav.has(e.key)) }
}

// Anything that isn't a valid version-1 object counts as "no lists".
export function parsePrefs(raw: string | null): Prefs {
  if (!raw) return empty()
  try {
    const o = JSON.parse(raw)
    if (!o || typeof o !== 'object' || o.v !== 1) return empty()
    return { v: 1, items: cleanPair(o.items), crafts: cleanPair(o.crafts) }
  } catch {
    return empty()
  }
}

function snapshotOf(prefs: Prefs, persisted: boolean): Snapshot {
  const lists: ListId[] = ['items', 'crafts']
  const sets = {} as Snapshot['sets']
  const keys = {} as Snapshot['keys']
  for (const l of lists) {
    const k = { fav: prefs[l].fav.map((e) => e.key), ignore: prefs[l].ignore.map((e) => e.key) }
    keys[l] = k
    sets[l] = { fav: new Set(k.fav), ignore: new Set(k.ignore) }
  }
  return { prefs, sets, keys, persisted }
}

function createLocalStore(): PrefsStore {
  const read = (): string | null => {
    try {
      return window.localStorage.getItem(STORAGE_KEY)
    } catch {
      return null
    }
  }
  const write = (p: Prefs): boolean => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(p))
      return true
    } catch {
      return false
    }
  }
  let snap = snapshotOf(parsePrefs(read()), true)
  const subs = new Set<() => void>()
  const emit = () => subs.forEach((f) => f())

  // another tab changed the lists
  if (typeof window !== 'undefined') {
    window.addEventListener('storage', (e) => {
      if (e.key !== null && e.key !== STORAGE_KEY) return
      snap = snapshotOf(parsePrefs(read()), snap.persisted)
      emit()
    })
  }

  const update = (fn: (p: Prefs) => Prefs) => {
    // start from what storage holds now, so a change made in another tab a moment ago isn't overwritten
    const raw = read()
    // (when saving fails, storage is behind what the page holds, so start from the page's copy)
    const base = raw === null || !snap.persisted ? snap.prefs : parsePrefs(raw)
    const next = fn(base)
    snap = snapshotOf(next, write(next))
    emit()
  }

  return {
    getSnapshot: () => snap,
    subscribe(cb) {
      subs.add(cb)
      return () => void subs.delete(cb)
    },
    // pressing again takes the key out; adding it to one list takes it out of the other (they exclude each other)
    toggle(list, which, entry) {
      const other: Which = which === 'fav' ? 'ignore' : 'fav'
      update((p) => {
        const cur = p[list]
        const has = cur[which].some((e) => e.key === entry.key)
        return {
          ...p,
          [list]: has
            ? { ...cur, [which]: cur[which].filter((e) => e.key !== entry.key) }
            : { [which]: [...cur[which], entry], [other]: cur[other].filter((e) => e.key !== entry.key) },
        }
      })
    },
    remove(list, which, key) {
      update((p) => ({ ...p, [list]: { ...p[list], [which]: p[list][which].filter((e) => e.key !== key) } }))
    },
  }
}

const store: PrefsStore = createLocalStore()

export function usePrefs() {
  const s = useSyncExternalStore(store.subscribe, store.getSnapshot)
  return {
    prefs: s.prefs,
    keys: s.keys,
    persisted: s.persisted,
    isFav: (list: ListId, key: string) => s.sets[list].fav.has(key),
    isIgnored: (list: ListId, key: string) => s.sets[list].ignore.has(key),
    stateOf: (list: ListId, key: string): Which | null => (s.sets[list].fav.has(key) ? 'fav' : s.sets[list].ignore.has(key) ? 'ignore' : null),
    toggle: store.toggle,
    remove: store.remove,
  }
}
export type PrefsApi = ReturnType<typeof usePrefs>
