// The distinct item_keys that matched a POST /inventory/query, across the answers of several chunks.
// New servers answer a `keys_only: true` query with `matched_keys` and no items; old ones ignore the flag and send
// `items`, so without `matched_keys` we count the keys of the rows (NBT variants share a key, so rows would over-count).
// Plain structural types here so this file has no imports and can be tested on its own.
export interface KeyedAnswer {
  matched_keys?: string[]
  items?: { item_key: string }[]
}

export function matchedKeys(answers: KeyedAnswer[]): Set<string> {
  const out = new Set<string>()
  for (const a of answers) {
    if (Array.isArray(a.matched_keys)) for (const k of a.matched_keys) out.add(k)
    else for (const x of a.items ?? []) out.add(x.item_key)
  }
  return out
}
