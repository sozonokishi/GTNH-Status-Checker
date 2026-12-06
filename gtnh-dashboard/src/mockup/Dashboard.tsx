import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import LineChart from './Chart'
import { ago, amount, compact, exact, stuckColor } from './format'
import { buildServer, craftDetail, itemHistory, queryInventory } from './mockData'
import type { MockServer, Scenario } from './mockData'
import Slot from './Slot'
import type { CraftRow, Kind, SubItem } from './types'
import { McText, plain } from './mcText'

const SCENARIOS: { id: Scenario; label: string }[] = [
  { id: 'busy', label: 'Busy' },
  { id: 'quiet', label: 'Quiet' },
  { id: 'idle', label: 'Nothing crafting' },
  { id: 'stale', label: 'Feed stopped' },
]
const STALE_AFTER_MS = 3 * 60_000
const CYAN = '#22d3ee'

function useNow(everyMs = 5000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), everyMs)
    return () => clearInterval(id)
  }, [everyMs])
  return now
}

// The three pages live in the URL hash (#/crafts), so refresh and Back work without a router.
type Page = 'dashboard' | 'crafts' | 'inventory'
const PAGES: { id: Page; label: string }[] = [
  { id: 'dashboard', label: 'Dashboard' },
  { id: 'crafts', label: 'Crafts' },
  { id: 'inventory', label: 'Inventory' },
]
function readHash(): Page {
  const h = window.location.hash.replace(/^#\/?/, '')
  return (PAGES.find((p) => p.id === h)?.id ?? 'dashboard') as Page
}
function useHashPage(): Page {
  const [page, setPage] = useState<Page>(readHash)
  useEffect(() => {
    const on = () => {
      setPage(readHash())
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return page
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
  const page = useHashPage()

  // Keep a selection only if it still exists in the chosen sample.
  const sel = selected && server.inventoryRows.some((r) => r.item_key === selected) ? selected : null

  // Opens the item's history in a modal, so the page doesn't jump.
  const openItem = (key: string) => setSelected(key)

  const craftsAge = now - Date.parse(server.crafts.updated_at ?? '')
  const invAge = now - Date.parse(server.summary.inventory_updated_at ?? '')
  const craftsStale = craftsAge > STALE_AFTER_MS

  const stuckCount = server.crafts.data.filter((c) => c.stuck_count >= server.stuckThreshold).length
  const pageInfo = PAGES.find((p) => p.id === page)!

  return (
    <>
      <FeedBanner show={craftsStale} feedKey={server.crafts.updated_at} age={ago(craftsAge)} />
    <div className="app">
      <nav className="side" aria-label="Pages">
        <div className="side-brand">
          <i className="brand" aria-hidden />
          <span>GTNH Craft Dashboard</span>
        </div>
        <ul className="side-nav">
          {PAGES.map((p) => {
            const badge =
              p.id === 'crafts' ? (stuckCount > 0 ? { n: stuckCount, cls: 'warn', title: `${stuckCount} stuck` } : null)
              : p.id === 'inventory' ? (server.drops.data.length > 0 ? { n: server.drops.data.length, cls: 'bad', title: `${server.drops.data.length} drops` } : null)
              : null
            return (
              <li key={p.id}>
                <a href={`#/${p.id}`} aria-current={page === p.id ? 'page' : undefined}>
                  <span>{p.label}</span>
                  {p.id === 'crafts' && <small className="count">{server.crafts.data.length}</small>}
                  {badge && (
                    <b className={'badge ' + badge.cls} title={badge.title}>
                      {badge.n}
                    </b>
                  )}
                </a>
              </li>
            )
          })}
        </ul>
        <div className="side-foot">
          <span className={craftsStale ? 'bad' : ''}>
            Crafts {ago(craftsAge)} <em>(~60 s)</em>
          </span>
          <span>
            Inventory {ago(invAge)} <em>(~5 min)</em>
          </span>
        </div>
      </nav>

      <main className={page === 'inventory' ? 'page wide' : 'page'}>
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
          <h1>{pageInfo.label}</h1>
          <div className="updated">
            <span className={craftsStale ? 'bad' : ''}>
              Crafts {ago(craftsAge)} <em>(~60 s)</em>
            </span>
            <span>
              Inventory {ago(invAge)} <em>(~5 min)</em>
            </span>
          </div>
        </header>

        {page === 'dashboard' && (
          <>
            <Highlights server={server} now={now} stale={craftsStale} onItem={openItem} />
            <Favorites />
          </>
        )}

        {page === 'crafts' && <Crafts server={server} expanded={expanded} setExpanded={setExpanded} />}

        {page === 'inventory' && (
          <>
            <Inventory server={server} onItem={openItem} selected={sel} />
          </>
        )}

        <footer className="credits">
          Icons from{' '}
          <a href="https://github.com/Maselkov/gtnh-craft-monitor-data" target="_blank" rel="noreferrer">
            gtnh-craft-monitor-data
          </a>{' '}
          (GTNH 2.9.2). Textures belong to Mojang and the GTNH mod authors. Not affiliated with Mojang, Microsoft or the GTNH team.
        </footer>
      </main>

      <ItemModal server={server} base={base} selected={sel} onClose={() => setSelected(null)} />
    </div>
    </>
  )
}

// Full-width warning across the top of every page while the craft feed is silent.
// Closing it hides it for this outage only: if the feed comes back and stops again, it shows again.
// Its height goes into --banner-h so the sticky sidebar sits under it.
function FeedBanner({ show, feedKey, age }: { show: boolean; feedKey: string | null; age: string }) {
  const [closedFor, setClosedFor] = useState<string | null | undefined>(undefined)
  const ref = useRef<HTMLDivElement>(null)
  const visible = show && closedFor !== feedKey
  useLayoutEffect(() => {
    const root = document.documentElement
    const el = ref.current
    if (!el) {
      root.style.setProperty('--banner-h', '0px')
      return
    }
    const set = () => root.style.setProperty('--banner-h', `${el.offsetHeight}px`)
    set()
    const ro = new ResizeObserver(set)
    ro.observe(el)
    return () => {
      ro.disconnect()
      root.style.setProperty('--banner-h', '0px')
    }
  }, [visible])
  if (!visible) return null
  return (
    <div className="banner" role="alert" ref={ref}>
      <span>
        <b>Craft feed stopped reporting {age}.</b> The in-game script may be down, so crafts shown are the last known state, not
        current.
      </span>
      <button className="banner-x" aria-label="Close this warning" onClick={() => setClosedFor(feedKey)}>
        ×
      </button>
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
                  <span className="name">
                    <McText text={c.output_label} />
                  </span>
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
                      <span className="name">
                        <McText text={d.label} />
                      </span>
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
            {open ? '−' : '+'} <McText text={c.output_label} />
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
                  <span className="name">
                    <McText text={c.output_label} />
                  </span>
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
          <span className="name">
            <McText text={s.label} />
          </span>
          {s.unchanged && <i className="tag warn">unchanged</i>}
        </div>
      ))}
    </div>
  )
}

// --------------------------------------------------------------- inventory

// A page is whole rows: as many columns as fit the width, and as many rows as fit the window
// below the grid (at least 4). Re-measured when the window or the grid changes size.
const ROW_GAP = 2
function useFitGrid() {
  const gridRef = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState({ cols: 18, rows: 4 })
  useLayoutEffect(() => {
    const measure = () => {
      const el = gridRef.current
      if (!el) return
      const cols = getComputedStyle(el).gridTemplateColumns.split(' ').filter(Boolean).length || 1
      const rowH = (el.firstElementChild?.getBoundingClientRect().height ?? 40) + ROW_GAP
      const top = el.getBoundingClientRect().top + window.scrollY
      // leave room under the grid for the pager and the note
      const rows = Math.max(4, Math.floor((window.innerHeight - top - 90) / rowH))
      setFit((f) => (f.cols === cols && f.rows === rows ? f : { cols, rows }))
    }
    measure()
    const ro = new ResizeObserver(measure)
    if (gridRef.current) ro.observe(gridRef.current)
    window.addEventListener('resize', measure)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', measure)
    }
  })
  return { gridRef, pageSize: fit.cols * fit.rows }
}

function Inventory({
  server,
  onItem,
  selected,
}: {
  server: MockServer
  onItem: (k: string) => void
  selected: string | null
}) {
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState<Kind | 'all'>('all')
  const [sort, setSort] = useState<'label' | 'size'>('label')
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [empty, setEmpty] = useState(false)
  // Index of the first slot shown, not a page number, so the view stays put when a resize changes the page size.
  const [start, setStart] = useState(0)
  const setPage = (p: number) => setStart((p - 1) * pageSize)
  const { gridRef, pageSize } = useFitGrid()

  const page = Math.floor(start / pageSize) + 1
  const res = queryInventory(server, { search, kind, sort, order, include_empty: empty, page, page_size: pageSize })
  const pages = Math.max(1, Math.ceil(res.total / pageSize))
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
        <div className="slots" ref={gridRef}>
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
        Hover a slot (long-press on a phone) for the exact amount; click it to open its 7-day history. Fluids are in mB. Sorting by
        amount lists items first, then fluids, because a count and a volume can't be compared.
      </p>
    </section>
  )
}

// ------------------------------------------------------------ item history

// A native <dialog>: Esc closes it, focus stays inside, and the page behind doesn't move.
// Clicking the dark backdrop closes it too.
function ItemModal({ server, base, selected, onClose }: { server: MockServer; base: number; selected: string | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (selected && !d.open) d.showModal()
    if (!selected && d.open) d.close()
  }, [selected])
  return (
    <dialog
      ref={ref}
      className="modal"
      aria-label="Item history"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      {selected && <ItemHistory server={server} base={base} selected={selected} onClose={onClose} />}
    </dialog>
  )
}

function ItemHistory({ server, base, selected, onClose }: { server: MockServer; base: number; selected: string; onClose: () => void }) {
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
    <div className="itemhist">
      <div className="ih-head">
        <Slot itemKey={item.item_key} label={item.label} size={last} kind={item.kind} craftable={row?.craftable} name={row?.name} />
        <h3>
          <McText text={item.label} /> <small>{item.kind === 'fluid' ? 'fluid, mB' : 'item'}</small>
        </h3>
        <button className="btn" onClick={onClose} autoFocus>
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
        label={`${plain(item.label)} over 7 days`}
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

