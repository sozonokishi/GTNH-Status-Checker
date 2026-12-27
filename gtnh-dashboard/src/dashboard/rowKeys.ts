// React keys for a list of rows, by identity rather than position, so a row's DOM is never handed to another item.
// item_key can repeat in one list (NBT variants, repeated entries): a suffix only for the repeats.
// An id may itself contain '#' (label: fallback keys), so a suffix skips anything already used or present as a raw id.
export function rowKeys(ids: string[], prefix = ''): string[] {
  const raw = new Set(ids)
  const used = new Set<string>()
  return ids.map((id) => {
    let key = id
    for (let n = 1; used.has(key) || (key !== id && raw.has(key)); n++) key = `${id}#${n}`
    used.add(key)
    return prefix + key
  })
}
