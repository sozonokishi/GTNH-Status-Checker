import { Fragment, useEffect, useMemo, useState } from 'react'
import LineChart from './Chart'
import { ago, amount, compact, exact, stuckColor } from './format'
import { buildServer, craftDetail, itemHistory, queryInventory } from './mockData'
import type { MockServer, Scenario } from './mockData'
import Slot from './Slot'
import type { CraftRow, Kind, SubItem } from './types'

const SCENARIOS: { id: Scenario; label: string }[] = [
  { id: 'busy', label: 'Busy' },
  { id: 'quiet', label: 'Quiet' },
  { id: 'idle', label: 'Nothing crafting' },
  { id: 'stale', label: 'Feed stopped' },
]
const STALE_AFTER_MS = 3 * 60_000
const PAGE_SIZE = 72
const CYAN = '#22d3ee'

function useNow(everyMs = 5000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), everyMs)
    return () => clearInterval(id)
  }, [everyMs])
  return now
}

// Crafts and sub-items come with a label only (no item_key), so their icon key is derived from the label.
const labelKey = (label: string) => `label:${label}`

export default function Dashboard() {
  const [scenario, setScenario] = useState<Scenario>('busy')
  const [base] = useState(() => Date.now())
  const server = useMemo(() => buildServer(scenario, base), [scenario, base])
  const now = useNow()
  const [expanded, setExpanded] = useState<number | null>(null)
  const [selected, setSelected] = useState<string | null>(null)

  // Keep a selection only if it still exists in the chosen sample.
  const sel = selected && server.inventoryRows.some((r) => r.item_key === selected) ? selected : null

  const openItem = (key: string) => {
    setSelected(key)
    setTimeout(() => document.getElementById('item-history')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 0)
  }

  const craftsAge = now - Date.parse(server.crafts.updated_at ?? '')
  const invAge = now - Date.parse(server.summary.inventory_updated_at ?? '')
  const craftsStale = craftsAge > STALE_AFTER_MS

  return (
    <div className="page">
      <div className="mock-bar">
        <span>MOCKUP - sample data, nothing is live. Sample:</span>
        <div className="seg" role="group" aria-label="Sample data">
          {SCENARIOS.map((s) => (
            <button key={s.id} aria-pressed={scenario === s.id} onClick={() => setScenario(s.id)}>
              {s.label}
            </button>
          ))}
        </div>
      </div>

      <header className="top">
        <h1>
          <i className="brand" aria-hidden />
          GTNH Craft Dashboard
        </h1>
        <div className="updated">
          <span className={craftsStale ? 'bad' : ''}>
            Crafts {ago(craftsAge)} <em>(~60 s)</em>
          </span>
          <span>
            Inventory {ago(invAge)} <em>(~5 min)</em>
          </span>
        </div>
      </header>

      {craftsStale && (
        <div className="alert" role="alert">
          The craft feed stopped reporting {ago(craftsAge)}. The in-game script may be down, so everything about crafts below
          is the last known state, not current.
        </div>
      )}

      <Highlights server={server} now={now} stale={craftsStale} onItem={openItem} />

      <Favorites />

      <Crafts server={server} expanded={expanded} setExpanded={setExpanded} />

      <Inventory server={server} onItem={openItem} selected={sel} base={base} onClear={() => setSelected(null)} />

      <Totals server={server} />

      <footer className="credits">
        Icons from{' '}
        <a href="https://github.com/Maselkov/gtnh-craft-monitor-data" target="_blank" rel="noreferrer">
          gtnh-craft-monitor-data
        </a>{' '}
        (GTNH 2.9.2). Textures belong to Mojang and the GTNH mod authors. Not affiliated with Mojang, Microsoft or the GTNH team.
      </footer>
    </div>
  )
}

// ------------------------------------------------------------- highlights

function Highlights({
  server,
  now,
  stale,
  onItem,
}: {
  server: MockServer
  now: number
  stale: boolean
  onItem: (key: string) => void
}) {
  const stuck = server.crafts.data.filter((c) => c.stuck_count >= server.stuckThreshold).sort((a, b) => b.stuck_count - a.stuck_count)
  const done = server.completed.data
  const drops = server.drops.data
  const clear = stuck.length + done.length + drops.length === 0

  if (clear) {
    return (
      <section className="highlights" aria-label="Highlights">
        <div className="panel all-clear">
          <span className="tick" aria-hidden>
            &#10003;
          </span>
          <div>
            <h2>All clear</h2>
            <p>
              Nothing stuck, nothing finished in the last hour, no big inventory drops.
              {server.crafts.data.length === 0 && ' Nothing is crafting right now.'}
            </p>
          </div>
        </div>
      </section>
    )
  }

  return (
    <section className="highlights" aria-label="Highlights">
      {stuck.length > 0 && (
        <div className={'panel hl stuck' + (stale ? ' dim' : '')}>
          <h2>
            Stuck <span className="count">{stuck.length}</span>
          </h2>
          <p className="sub">No progress for {server.stuckThreshold}+ minutes{stale ? ' (as of the last report)' : ''}</p>
          <ul>
            {stuck.map((c) => (
              <StuckItem key={c.craft_id} craft={c} />
            ))}
          </ul>
        </div>
      )}

      {done.length > 0 && (
        <div className="panel hl done">
          <h2>
            Completed in the last hour <span className="count">{done.length}</span>
          </h2>
          <p className="sub">Finished or cancelled - the game can't tell which</p>
          <ul>
            {done.map((c) => (
              <li key={c.output_label + c.completed_at} className="hl-row">
                <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.last_remaining_size} px={32} note="Remaining at last report" />
                <div className="hl-text">
                  <span className="name">{c.output_label}</span>
                  <span className="sub2">
                    {compact(c.last_remaining_size)} left at last report, {ago(now - Date.parse(c.completed_at))}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {drops.length > 0 && (
        <div className="panel hl drops">
          <h2>
            Inventory drops <span className="count">{drops.length}</span>
          </h2>
          <p className="sub">Fell {Math.round(server.drops.ratio * 100)}% or more within about an hour. Click one for its history.</p>
          <ul>
            {drops.map((d) => {
              const row = server.inventoryRows.find((r) => r.item_key === d.item_key)
              return (
                <li key={d.item_key}>
                  <button className="hl-row" onClick={() => onItem(d.item_key)}>
                    <Slot itemKey={d.item_key} label={d.label} size={d.after} kind={d.kind} craftable={row?.craftable} name={row?.name} px={32} />
                    <div className="hl-text">
                      <span className="name">{d.label}</span>
                      <span className="sub2">
                        <span title={exact(d.before, d.kind)}>{amount(d.before, d.kind)}</span> &rarr;{' '}
                        <span title={exact(d.after, d.kind)}>{amount(d.after, d.kind)}</span>
                      </span>
                    </div>
                    <span className="pct">{d.pct_change.toFixed(1)}%</span>
                  </button>
                </li>
              )
            })}
          </ul>
        </div>
      )}
    </section>
  )
}

function StuckItem({ craft: c }: { craft: CraftRow }) {
  const [open, setOpen] = useState(false)
  const detail = open ? craftDetail(c.craft_id) : null
  return (
    <li>
      <button className="hl-row" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" />
        <div className="hl-text">
          <span className="name">
            {open ? '−' : '+'} {c.output_label}
          </span>
          <span className="sub2">{compact(c.remaining_size)} left</span>
        </div>
        <span className="pct warn">stuck {c.stuck_count} min</span>
      </button>
      {detail && (
        <div className="stuck-detail">
          {detail.pending.length > 0 && <SubList title="Pending items" items={detail.pending} />}
          {detail.active.length > 0 && <SubList title="Active items" items={detail.active} />}
          {detail.pending.concat(detail.active).some((x) => x.unchanged) && (
            <p className="note">Unchanged = the amount did not move during the stuck period. Likely the culprit.</p>
          )}
        </div>
      )}
    </li>
  )
}

// --------------------------------------------------------------- favorites

function Favorites() {
  return (
    <section className="panel fav" aria-label="Favorites (coming later)">
      <h2 className="ptitle">Favorites (coming later)</h2>
      <div className="fav-body">
        <div className="fav-slots" aria-hidden>
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <span key={i} className="slot s48 empty-slot" />
          ))}
        </div>
        <p>Placeholder. Pin the items and fluids you care about here and watch them at a glance. Not built yet.</p>
      </div>
    </section>
  )
}

// ------------------------------------------------------------------ crafts

function Crafts({
  server,
  expanded,
  setExpanded,
}: {
  server: MockServer
  expanded: number | null
  setExpanded: (id: number | null) => void
}) {
  // Most stuck first, so trouble is at the top of the list.
  const rows = [...server.crafts.data].sort((a, b) => b.stuck_count - a.stuck_count || b.remaining_size - a.remaining_size)
  return (
    <section className="panel">
      <h2 className="ptitle">Crafts in progress</h2>
      {rows.length === 0 ? (
        <p className="empty">Nothing is crafting right now.</p>
      ) : (
        <div className="list">
          {rows.map((c) => {
            const open = expanded === c.craft_id
            const color = stuckColor(c.stuck_count)
            const isStuck = c.stuck_count >= server.stuckThreshold
            const detail = open ? craftDetail(c.craft_id) : null
            return (
              <Fragment key={c.craft_id}>
                <button
                  id={`craft-${c.craft_id}`}
                  className="crow"
                  style={{ boxShadow: `inset 3px 0 0 0 ${color}` }}
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? null : c.craft_id)}
                >
                  <span className="pm">{open ? '−' : '+'}</span>
                  <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" />
                  <span className="name">{c.output_label}</span>
                  <span className={'cstate' + (isStuck ? ' warn' : '')}>
                    {c.stuck_count === 0 ? 'moving' : isStuck ? `stuck ${c.stuck_count} min` : `${c.stuck_count} min`}
                  </span>
                </button>
                {detail && (
                  <div className="detail" style={{ boxShadow: `inset 3px 0 0 0 ${color}` }}>
                    {detail.pending.length > 0 && <SubList title="Pending items" items={detail.pending} />}
                    {detail.active.length > 0 && <SubList title="Active items" items={detail.active} />}
                  </div>
                )}
              </Fragment>
            )
          })}
        </div>
      )}
    </section>
  )
}

function SubList({ title, items }: { title: string; items: SubItem[] }) {
  return (
    <div className="sublist">
      <h4>{title}</h4>
      {items.map((s) => (
        <div className={'subrow' + (s.unchanged ? ' unch' : '')} key={s.label}>
          <Slot itemKey={labelKey(s.label)} label={s.label} size={s.size} px={32} note="In this craft" />
          <span className="name">{s.label}</span>
          {s.unchanged && <i className="tag warn">unchanged</i>}
        </div>
      ))}
    </div>
  )
}

// --------------------------------------------------------------- inventory

function Inventory({
  server,
  onItem,
  selected,
  base,
  onClear,
}: {
  server: MockServer
  onItem: (k: string) => void
  selected: string | null
  base: number
  onClear: () => void
}) {
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState<Kind | 'all'>('all')
  const [sort, setSort] = useState<'label' | 'size'>('label')
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [empty, setEmpty] = useState(false)
  const [page, setPage] = useState(1)

  const res = queryInventory(server, { search, kind, sort, order, include_empty: empty, page, page_size: PAGE_SIZE })
  const pages = Math.max(1, Math.ceil(res.total / PAGE_SIZE))
  const cur = Math.min(page, pages)
  const t = server.summary.totals
  const sortBy = (s: 'label' | 'size') => {
    if (s === sort) setOrder(order === 'asc' ? 'desc' : 'asc')
    else {
      setSort(s)
      setOrder(s === 'label' ? 'asc' : 'desc')
    }
    setPage(1)
  }
  const arrow = (s: string) => (sort === s ? (order === 'asc' ? ' ▲' : ' ▼') : '')

  return (
    <section className="panel">
      <h2 className="ptitle">Inventory</h2>
      <p className="strip">
        <span>{t.items_in_stock.toLocaleString('en-US')} items</span>
        <span>{t.fluids_in_stock.toLocaleString('en-US')} fluids</span>
        <span>{t.craftables.toLocaleString('en-US')} craftable</span>
      </p>

      <div className="controls">
        <input
          type="search"
          placeholder="Search items and fluids"
          aria-label="Search inventory"
          value={search}
          onChange={(e) => {
            setSearch(e.target.value)
            setPage(1)
          }}
        />
        <div className="seg" role="group" aria-label="Filter by type">
          {(['all', 'item', 'fluid'] as const).map((k) => (
            <button
              key={k}
              aria-pressed={kind === k}
              onClick={() => {
                setKind(k)
                setPage(1)
              }}
            >
              {k === 'all' ? 'All' : k === 'item' ? 'Items' : 'Fluids'}
            </button>
          ))}
        </div>
        <div className="seg" role="group" aria-label="Sort">
          <button aria-pressed={sort === 'label'} onClick={() => sortBy('label')}>
            Name{arrow('label')}
          </button>
          <button aria-pressed={sort === 'size'} onClick={() => sortBy('size')}>
            Amount{arrow('size')}
          </button>
        </div>
        <label className="check">
          <input
            type="checkbox"
            checked={empty}
            onChange={(e) => {
              setEmpty(e.target.checked)
              setPage(1)
            }}
          />{' '}
          Out-of-stock craftables
        </label>
      </div>

      {res.items.length === 0 ? (
        <p className="empty">No match{search ? ` for "${search}"` : ''}.</p>
      ) : (
        <div className="slots">
          {res.items.map((r) => (
            <Slot
              key={r.item_key}
              itemKey={r.item_key}
              label={r.label}
              size={r.size}
              kind={r.kind}
              craftable={r.craftable}
              name={r.name}
              selected={selected === r.item_key}
              onClick={() => onItem(r.item_key)}
            />
          ))}
        </div>
      )}

      <div className="pager">
        <button className="btn" disabled={cur <= 1} onClick={() => setPage(cur - 1)}>
          Prev
        </button>
        <span>
          Page {cur} of {pages} ({res.total.toLocaleString('en-US')} entries)
        </span>
        <button className="btn" disabled={cur >= pages} onClick={() => setPage(cur + 1)}>
          Next
        </button>
      </div>
      <p className="note">
        Hover a slot (long-press on a phone) for the exact amount; click it for its 7-day history. Fluids are in mB. Sorting by
        amount lists items first, then fluids, because a count and a volume can't be compared.
      </p>

      <ItemHistory server={server} base={base} selected={selected} onClear={onClear} />
    </section>
  )
}

// ------------------------------------------------------------ item history

function ItemHistory({ server, base, selected, onClear }: { server: MockServer; base: number; selected: string | null; onClear: () => void }) {
  if (!selected) return <p id="item-history" className="hint">Click a slot, or an inventory drop above, to see that item's history (hourly, 7 days).</p>
  const item = itemHistory(server, selected, base)
  const row = server.inventoryRows.find((r) => r.item_key === selected)
  const endT = Date.parse(server.totalsHistory.points[server.totalsHistory.points.length - 1].t)
  const pts = item.points.map((p) => ({ t: Date.parse(p.t), v: p.size }))
  const first = pts[0].v
  const last = pts[pts.length - 1].v
  const min = Math.min(...pts.map((p) => p.v))
  const max = Math.max(...pts.map((p) => p.v))
  const pct = first > 0 ? ((last - first) / first) * 100 : null

  return (
    <div id="item-history" className="itemhist">
      <div className="ih-head">
        <Slot itemKey={item.item_key} label={item.label} size={last} kind={item.kind} craftable={row?.craftable} name={row?.name} />
        <h3>
          {item.label} <small>{item.kind === 'fluid' ? 'fluid, mB' : 'item'}</small>
        </h3>
        <button className="btn" onClick={onClear}>
          Close
        </button>
      </div>
      <div className="ih-stats">
        <span>
          Now <b title={exact(last, item.kind)}>{amount(last, item.kind)}</b>
        </span>
        <span>
          7-day low <b title={exact(min, item.kind)}>{amount(min, item.kind)}</b>
        </span>
        <span>
          7-day high <b title={exact(max, item.kind)}>{amount(max, item.kind)}</b>
        </span>
        {pct !== null && (
          <span>
            Over 7 days{' '}
            <b className={pct < 0 ? 'neg' : ''}>
              {pct > 0 ? '+' : ''}
              {pct.toFixed(1)}%
            </b>
          </span>
        )}
      </div>
      <LineChart
        label={`${item.label} over 7 days`}
        color={CYAN}
        endT={endT}
        step
        zeroBase
        fmtValue={(n) => amount(n, item.kind)}
        points={pts}
        height={200}
      />
      <p className="note">History is hourly: one point per hour, changes only, kept 7 days.</p>
    </div>
  )
}

// ------------------------------------------------------------------ totals

function Totals({ server }: { server: MockServer }) {
  const pts = server.totalsHistory.points
  const endT = Date.parse(pts[pts.length - 1].t)
  const charts = [
    { key: 'items_in_stock', title: 'Items in stock', color: CYAN },
    { key: 'fluids_in_stock', title: 'Fluids in stock', color: '#60a5fa' },
    { key: 'craftables', title: 'Craftable', color: '#7dd3fc' },
  ] as const

  return (
    <section className="panel">
      <h2 className="ptitle">Totals over time</h2>
      <p className="note top">Hourly points for the last 7 days. These count entries (how many different items or fluids), not amounts.</p>
      <div className="charts">
        {charts.map((c) => (
          <div className="chartcard" key={c.key}>
            <h3>{c.title}</h3>
            <LineChart
              label={`${c.title} over 7 days`}
              color={c.color}
              endT={endT}
              fmtValue={(n) => Math.round(n).toLocaleString('en-US')}
              points={pts.map((p) => ({ t: Date.parse(p.t), v: p[c.key] }))}
            />
          </div>
        ))}
      </div>
    </section>
  )
}
