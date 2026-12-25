import { useEffect, useRef, useState } from 'react'
import { compact, dayHour } from './format'

export interface Pt {
  t: number
  v: number
}

interface Props {
  points: Pt[]
  endT: number // the line is held flat up to here (changes-only data)
  startT?: number // fixed left edge (e.g. 7 days before endT); default: the first point
  ticks?: 'day' | '6h' // x labels at midnights (weekday), or every 6 hours (time; weekday at midnight)
  color: string
  height?: number
  zeroBase?: boolean // start the y axis at 0 with round tick values (honest for drops), and print the last value at the line's end; otherwise zoom in
  step?: boolean
  fmtTick?: (n: number) => string
  fmtValue?: (n: number) => string
  label: string // accessible name
}

// Round tick values 0, s, 2s, .. up to the first one at or above max, with at most about 4 intervals
// (s is 1, 2 or 5 times a power of ten, at least 1).
function niceTicks(max: number): number[] {
  const raw = Math.max(max, 4) / 4
  const p = 10 ** Math.floor(Math.log10(raw))
  const s = ([1, 2, 5, 10].find((m) => m * p >= raw) ?? 10) * p
  return Array.from({ length: Math.ceil(max / s) + 1 }, (_, k) => k * s)
}

const M = { l: 48, r: 10, t: 8, b: 22 }

// Plain SVG line chart: no dependency. Hover or touch to read a value.
export default function LineChart({ points, endT, startT, ticks: tickMode = 'day', color, height = 150, zeroBase, step, fmtTick = compact, fmtValue, label }: Props) {
  const wrap = useRef<HTMLDivElement>(null)
  const [w, setW] = useState(600)
  const [hover, setHover] = useState<number | null>(null)

  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(() => setW(Math.max(200, el.clientWidth)))
    ro.observe(el)
    setW(Math.max(200, el.clientWidth))
    return () => ro.disconnect()
  }, [])

  const t0 = startT ?? points[0].t
  const t1 = Math.max(endT, points[points.length - 1].t)
  const vals = points.map((p) => p.v)
  let lo = zeroBase ? 0 : Math.min(...vals)
  let hi = Math.max(...vals)
  if (hi === lo) hi = lo + 1
  if (!zeroBase) {
    const pad = (hi - lo) * 0.1
    lo -= pad
    hi += pad
  }
  let gridVals = [lo + (hi - lo) * 0.05, (lo + hi) / 2, hi - (hi - lo) * 0.05]
  if (zeroBase) {
    gridVals = niceTicks(Math.max(hi, 0))
    hi = gridVals[gridVals.length - 1]
  }
  const x = (t: number) => M.l + ((t - t0) / (t1 - t0 || 1)) * (w - M.l - M.r)
  const y = (v: number) => M.t + (1 - (v - lo) / (hi - lo)) * (height - M.t - M.b)

  let d = ''
  points.forEach((p, i) => {
    if (i === 0) d += `M${x(p.t)},${y(p.v)}`
    else d += step ? `H${x(p.t)}V${y(p.v)}` : `L${x(p.t)},${y(p.v)}`
  })
  if (step || points.length === 1) d += `H${x(t1)}`

  // x ticks at local midnights, or every 6 hours for short ranges
  const every = tickMode === '6h' ? 6 : 24
  const ticks: number[] = []
  const first = new Date(t0)
  first.setMinutes(0, 0, 0)
  while (first.getTime() <= t0 || first.getHours() % every !== 0) first.setHours(first.getHours() + 1)
  for (let t = first.getTime(); t < t1; t += every * 3600_000) ticks.push(t)
  const tickLabel = (t: number) => {
    const d = new Date(t)
    return d.getHours() === 0 ? d.toLocaleDateString('en-GB', { weekday: 'short' }) : String(d.getHours()).padStart(2, '0') + ':00'
  }

  const at = (t: number) => {
    let cur = points[0]
    for (const p of points) if (p.t <= t) cur = p
    return cur
  }
  const onMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    const px = e.clientX - r.left
    const t = t0 + ((px - M.l) / (w - M.l - M.r)) * (t1 - t0)
    setHover(Math.min(t1, Math.max(t0, t)))
  }
  const before = hover !== null && hover < points[0].t // left of the first point: nothing recorded yet
  const shown = hover === null ? at(t1) : at(hover)
  const shownT = hover === null ? t1 : hover
  const f = fmtValue ?? fmtTick

  return (
    <div ref={wrap} className="chart">
      <div className="chart-readout">
        <span>{hover === null ? 'now' : dayHour(shownT)}</span>
        {before ? <span>no data yet</span> : <strong style={{ color }}>{f(shown.v)}</strong>}
      </div>
      <svg
        width={w}
        height={height}
        role="img"
        aria-label={label}
        onPointerMove={onMove}
        onPointerDown={onMove}
        onPointerLeave={() => setHover(null)}
        style={{ touchAction: 'pan-y' }}
      >
        {gridVals.map((v, i) => (
          <g key={i}>
            <line x1={M.l} x2={w - M.r} y1={y(v)} y2={y(v)} className="grid-line" />
            <text x={M.l - 6} y={y(v) + 4} textAnchor="end" className="axis">
              {fmtTick(Math.max(0, v))}
            </text>
          </g>
        ))}
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={M.t} y2={height - M.b} className="grid-line" />
            <text x={x(t)} y={height - 6} textAnchor="middle" className="axis">
              {tickLabel(t)}
            </text>
          </g>
        ))}
        <path d={d} fill="none" stroke={color} strokeWidth={1.5} strokeLinejoin="miter" />
        {zeroBase && (
          <text x={x(t1) - 4} y={Math.min(height - M.b - 4, Math.max(M.t + 10, y(points[points.length - 1].v) - 6))} textAnchor="end" fill={color} fontSize={12} fontWeight={700} stroke="var(--surface)" strokeWidth={3} paintOrder="stroke">
            {f(points[points.length - 1].v)}
          </text>
        )}
        {hover !== null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={M.t} y2={height - M.b} stroke="#fff" strokeOpacity={0.5} />
            {!before && <circle cx={x(hover)} cy={y(shown.v)} r={4} fill={color} stroke="#25272c" strokeWidth={2} />}
          </g>
        )}
      </svg>
    </div>
  )
}
