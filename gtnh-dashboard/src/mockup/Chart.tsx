import { useEffect, useRef, useState } from 'react'
import { compact, dayHour } from './format'

export interface Pt {
  t: number
  v: number
}

interface Props {
  points: Pt[]
  endT: number // the line is held flat up to here (changes-only data)
  color: string
  height?: number
  zeroBase?: boolean // start the y axis at 0 (honest for drops); totals zoom in instead
  step?: boolean
  fmtTick?: (n: number) => string
  fmtValue?: (n: number) => string
  label: string // accessible name
}

const M = { l: 48, r: 10, t: 8, b: 22 }

// Plain SVG line chart: no dependency. Hover or touch to read a value.
export default function LineChart({ points, endT, color, height = 150, zeroBase, step, fmtTick = compact, fmtValue, label }: Props) {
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

  const t0 = points[0].t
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
  const x = (t: number) => M.l + ((t - t0) / (t1 - t0 || 1)) * (w - M.l - M.r)
  const y = (v: number) => M.t + (1 - (v - lo) / (hi - lo)) * (height - M.t - M.b)

  let d = ''
  points.forEach((p, i) => {
    if (i === 0) d += `M${x(p.t)},${y(p.v)}`
    else d += step ? `H${x(p.t)}V${y(p.v)}` : `L${x(p.t)},${y(p.v)}`
  })
  if (step || points.length === 1) d += `H${x(t1)}`

  // x ticks at local midnights
  const ticks: number[] = []
  const day = new Date(t0)
  day.setHours(24, 0, 0, 0)
  for (let t = day.getTime(); t < t1; t += 24 * 3600_000) ticks.push(t)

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
  const shown = hover === null ? at(t1) : at(hover)
  const shownT = hover === null ? t1 : hover
  const f = fmtValue ?? fmtTick

  return (
    <div ref={wrap} className="chart">
      <div className="chart-readout">
        <span>{hover === null ? 'now' : dayHour(shownT)}</span>
        <strong style={{ color }}>{f(shown.v)}</strong>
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
        {[lo + (hi - lo) * 0.05, (lo + hi) / 2, hi - (hi - lo) * 0.05].map((v, i) => (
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
              {new Date(t).toLocaleDateString('en-GB', { weekday: 'short' })}
            </text>
          </g>
        ))}
        <path d={d} fill="none" stroke={color} strokeWidth={1.5} strokeLinejoin="miter" />
        {hover !== null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={M.t} y2={height - M.b} stroke="#fff" strokeOpacity={0.5} />
            <circle cx={x(hover)} cy={y(shown.v)} r={4} fill={color} stroke="#25272c" strokeWidth={2} />
          </g>
        )}
      </svg>
    </div>
  )
}
