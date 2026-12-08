import type { Kind } from './types'

const UNITS = ['', 'k', 'M', 'G', 'T', 'P'] // in-game style: kilo .. peta

// In-game style, at most 3 significant digits: 36,000 -> "36k", 5,600,000,000 -> "5.6G",
// 4,503,599,627,370,495 -> "4.5P". Under 1,000 it is the plain number.
export function compact(n: number): string {
  const sign = n < 0 ? '-' : ''
  let v = Math.abs(n)
  if (v < 1000) return sign + Math.round(v)
  let u = 0
  while (v >= 1000 && u < UNITS.length - 1) {
    v /= 1000
    u++
  }
  let r = v < 10 ? Math.round(v * 10) / 10 : Math.round(v)
  if (r >= 1000 && u < UNITS.length - 1) {
    r = 1
    u++
  }
  return `${sign}${r}${UNITS[u]}`
}

// Amount as drawn inside a slot (no unit: fluids are mB, the tooltip says so).
export const slotAmount = compact

// Amount in running text: fluids always carry their unit.
export function amount(n: number, kind: Kind): string {
  return kind === 'fluid' ? `${compact(n)} mB` : compact(n)
}

export function exact(n: number, kind: Kind): string {
  const s = Math.round(n).toLocaleString('en-US')
  return kind === 'fluid' ? `${s} mB` : s
}

const MODS: Record<string, string> = {
  minecraft: 'Minecraft',
  gregtech: 'GregTech',
  dreamcraft: 'GT New Horizons',
  miscutils: 'GT++',
  draconicevolution: 'Draconic Evolution',
}
// "gregtech:gt.metaitem.01" -> "GregTech". Fluid keys carry no mod, so null.
export function modName(name: string, kind: Kind): string | null {
  if (kind === 'fluid' || !name.includes(':')) return null
  const p = name.split(':')[0]
  return MODS[p.toLowerCase()] ?? p
}

export function ago(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 90) return `${s} s ago`
  const m = Math.round(s / 60)
  if (m < 90) return `${m} min ago`
  return `${Math.round(m / 60)} h ago`
}

export function dayHour(t: number): string {
  const d = new Date(t)
  return `${d.toLocaleDateString('en-GB', { weekday: 'short' })} ${String(d.getHours()).padStart(2, '0')}:00`
}

// Same green -> red blend as the live page (stuck_count scaled over 0..30 minutes here; the live page uses 0..100).
export function stuckColor(value: number, maxValue = 30): string {
  const p = [
    [0, 230, 118],
    [255, 234, 0],
    [255, 145, 0],
    [255, 82, 82],
  ]
  const max = p.length - 1
  if (value >= maxValue) return `rgb(${p[max].join(',')})`
  const s = p.length - (p.length * (maxValue - value)) / maxValue
  const f = Math.floor(s)
  const c = Math.min(max, f + 1)
  const k = s - f
  const ch = (i: number) => Math.round(p[f][i] + (p[c][i] - p[f][i]) * k)
  return `rgb(${ch(0)},${ch(1)},${ch(2)})`
}
