// Tiny trend line for a drop row: the last 24 hours, one step per hour.
// It answers "steady drain or one-off spend?" at a glance; the item window has the full chart.
//
// History is stored as changes only, so each hour takes the latest point at or before it.
// The line is scaled to its own low..high (not from zero), so the shape is visible even
// when the change is small next to the amount.

import type { HistoryPoint } from './types'

const W = 72
const H = 22
const HOURS = 24

export default function Sparkline({ points, endT, label }: { points: HistoryPoint[]; endT: number; label: string }) {
  const start = endT - (HOURS - 1) * 3600_000
  const vals: number[] = []
  let i = 0
  let cur = points[0]?.size ?? 0
  for (let h = 0; h < HOURS; h++) {
    const t = start + h * 3600_000
    while (i < points.length && Date.parse(points[i].t) <= t) cur = points[i++].size
    vals.push(cur)
  }
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const y = (v: number) => (hi === lo ? H / 2 : 2 + (1 - (v - lo) / (hi - lo)) * (H - 4))
  const x = (h: number) => (h / (HOURS - 1)) * (W - 3)
  // step line: flat across each hour, then straight down/up to the next value
  let d = `M${x(0)},${y(vals[0])}`
  for (let h = 1; h < HOURS; h++) d += `H${x(h)}V${y(vals[h])}`
  return (
    <svg className="spark" viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="img" aria-label={label}>
      <path d={d} fill="none" stroke="currentColor" strokeWidth={1.5} />
      <circle cx={x(HOURS - 1)} cy={y(vals[HOURS - 1])} r={2} fill="currentColor" />
    </svg>
  )
}
