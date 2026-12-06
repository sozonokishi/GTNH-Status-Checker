// Icon lookup, in one place.
//
//   items:  "name:damage"   e.g. "gregtech:gt.metaitem.01:2300"
//   fluids: "fluid:name"    e.g. "fluid:molten.draconium"
//
// The icons come from the owner's export (image/icons_lookup.json). A build step
// copies only the icons the base actually has into public/icons/ and writes
// public/icons/manifest.json: { keys: {item_key: path}, labels: {label: path} }.
// The label map is a fallback for craft rows, which only carry a label today.
// Until the manifest loads (or for an unknown item) the Slot shows a placeholder.

interface Manifest {
  keys: Record<string, string>
  labels: Record<string, string>
}

const BASE = `${import.meta.env.BASE_URL}icons/`
let manifest: Manifest = { keys: {}, labels: {} }

export async function loadIcons(): Promise<void> {
  try {
    const r = await fetch(`${BASE}manifest.json`)
    if (r.ok) manifest = await r.json()
  } catch {
    // no icons: placeholders everywhere
  }
}

export function iconUrl(itemKey: string, label?: string): string | undefined {
  const p = manifest.keys[itemKey] ?? (label ? manifest.labels[label] : undefined)
  // Encode only what breaks a URL: spaces and '%' (encodeURI), plus '#' and '?'.
  // Don't encode ',' or '=': Vite's dev server doesn't decode %2C/%3D in file names.
  return p ? BASE + encodeURI(p).replace(/#/g, '%23').replace(/\?/g, '%3F') : undefined
}

function hash(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619)
  return h >>> 0
}

// Placeholder: colour from a hash of item_key, plus 1-2 initials of the label.
export function placeholder(itemKey: string, label: string): { bg: string; fg: string; text: string } {
  const h = hash(itemKey) % 360
  const words = label.replace(/[^A-Za-z0-9 ]/g, ' ').split(/\s+/).filter(Boolean)
  const text = (words.length > 1 ? words[0][0] + words[1][0] : (words[0] ?? '?').slice(0, 2)).toUpperCase()
  return { bg: `hsl(${h} 38% 30%)`, fg: `hsl(${h} 70% 85%)`, text }
}
