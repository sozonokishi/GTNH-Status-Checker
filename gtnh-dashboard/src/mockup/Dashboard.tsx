import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import LineChart from './Chart'
import { ago, amount, compact, dayHour, exact, stuckColor } from './format'
import { buildServer, craftDetail, itemHistory, queryInventory } from './mockData'
import type { ChangeHours, MockServer, Scenario } from './mockData'
import Slot from './Slot'
import type { Change, CraftRow, Kind, SubItem } from './types'
import type { ReactNode } from 'react'
import { McText, plain } from './mcText'
import Icon from './StatusIcon'
import Sparkline from './Sparkline'
import { InfoTip, Tip } from './Tip'

const SCENARIOS: { id: Scenario; label: string }[] = [
  { id: 'busy', label: 'Busy' },
  { id: 'heavy', label: 'Very busy' },
  { id: 'quiet', label: 'Quiet' },
  { id: 'idle', label: 'Nothing crafting' },
  { id: 'stale', label: 'Feed stopped' },
]
const STALE_AFTER_MS = 3 * 60_000
const INV_STALE_AFTER_MS = 15 * 60_000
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
  const invStale = invAge > INV_STALE_AFTER_MS

  const stuckCount = server.crafts.data.filter((c) => c.stuck_count >= server.stuckThreshold).length
  const pageInfo = PAGES.find((p) => p.id === page)!

  return (
    <>
      {/* craft feed only: not on the Inventory page, which isn't built from it */}
      <FeedBanner show={craftsStale && page !== 'inventory'} feedKey={server.crafts.updated_at} age={ago(craftsAge)} />
    <div className="app">
      <nav className="side" aria-label="Pages">
        <div className="side-brand">
          <i className="brand" aria-hidden />
          <span>GTNH Craft Dashboard</span>
        </div>
        <ul className="side-nav">
          {PAGES.map((p) => {
            const running = server.crafts.data.length
            const drops = server.drops.data.length
            //wide screens: worded counts under the page name; phone tabs: one compact badge
            const meta =
              p.id === 'crafts' ? (
                <>
                  {running} {running === 1 ? 'craft' : 'crafts'}
                  {stuckCount > 0 && <> · <b className="warn">{stuckCount} stuck</b></>}
                </>
              ) : p.id === 'inventory' && drops > 0 ? (
                <b className="bad">{drops} {drops === 1 ? 'drop' : 'drops'}</b>
              ) : null
            const badge =
              p.id === 'crafts' && stuckCount > 0 ? { n: stuckCount, cls: 'warn' }
              : p.id === 'inventory' && drops > 0 ? { n: drops, cls: 'bad' }
              : null
            return (
              <li key={p.id}>
                <a href={`#/${p.id}`} aria-current={page === p.id ? 'page' : undefined}>
                  <span className="nav-label">
                    {p.label}
                    {meta && <small className="nav-meta">{meta}</small>}
                  </span>
                  {badge && (
                    <b className={'badge ' + badge.cls} aria-hidden>
                      {badge.n}
                    </b>
                  )}
                </a>
              </li>
            )
          })}
        </ul>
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
          {/* Each page shows only the feed it is built from. The Dashboard shows none: its cards say
              "Last known: …" themselves when their feed has stopped. */}
          {page !== 'dashboard' && (
            <div className="fresh" aria-label="Data freshness">
              {page === 'crafts' && (
                <FreshChip what="Crafts" ageMs={craftsAge} everyMs={60_000} staleMs={STALE_AFTER_MS} every="60 s" stale="3 min" />
              )}
              {page === 'inventory' && (
                <FreshChip what="Inventory" ageMs={invAge} everyMs={5 * 60_000} staleMs={INV_STALE_AFTER_MS} every="5 min" stale="15 min" />
              )}
            </div>
          )}
        </header>

        {page === 'dashboard' && (
          <>
            <Highlights server={server} now={now} base={base} craftsStale={craftsStale} invStale={invStale} onItem={openItem} />
            {/* Favorites panel hidden until the feature exists (design review, 2026-12-07) */}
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

// "Is this live?" at a glance, top right of every page.
// Green: within two report intervals. Amber: late. Red: stale (crafts: same threshold as the banner).
// "04:26" today, "Sat 5 Dec, 22:48" for an earlier day.
function clockAt(t: number): string {
  const d = new Date(t)
  const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
  return d.toDateString() === new Date().toDateString()
    ? time
    : `${d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}, ${time}`
}

// "14 min ago" / "3 h ago"; past a day, the day and time instead ("Sat 5 Dec, 22:48").
function since(ms: number): string {
  return ms < 24 * 3600_000 ? ago(ms) : clockAt(Date.now() - ms)
}

// Hover or keyboard focus shows a small tooltip: when the last update came, what the state
// means, and how often updates are expected.
function FreshChip({ what, ageMs, everyMs, staleMs, every, stale }: { what: string; ageMs: number; everyMs: number; staleMs: number; every: string; stale: string }) {
  const state = ageMs > staleMs ? 'stale' : ageMs > 2 * everyMs ? 'late' : 'live'
  const word = state === 'live' ? 'Live' : state === 'late' ? 'Late' : 'Stale'
  const at = clockAt(Date.now() - ageMs)
  const meaning =
    state === 'live' ? 'Updating normally.'
    : state === 'late' ? 'The last update is later than usual.'
    : `No update for over ${stale}. What you see may be out of date; the in-game script may have stopped.`
  return (
    <Tip
      className={'chip ' + state}
      align="end"
      tip={
        <>
          <b>Last update {at}</b>
          <span>{meaning}</span>
          <span className="muted">Expected about every {every} · stale after {stale}</span>
        </>
      }
    >
      <i aria-hidden />
      <b>{what}</b> {word} · {ago(ageMs)}
    </Tip>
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

// Shown next to a card heading while the feed that card is built from has stopped:
// "Last known: 19 min ago", with a tooltip giving the exact time.
function LastKnown({ at, now, feed, children }: { at: number; now: number; feed: 'craft' | 'inventory'; children?: ReactNode }) {
  return (
    <Tip
      className="tag stale"
      tip={
        <>
          <b>Last report {clockAt(at)}</b>
          <span>The {feed} feed stopped reporting. This list is from then and may not be current.</span>
          {children && <span className="muted">{children}</span>}
        </>
      }
    >
      Last known: {since(now - at)}
    </Tip>
  )
}

// Long lists: the top 5 by default; "Show all" opens every row in a scroll area about 10 rows tall.
const TOP_N = 5

// "Show all 30" / "Show fewer" under a card that has more than TOP_N rows.
function ShowAll({ total, open, onToggle }: { total: number; open: boolean; onToggle: () => void }) {
  if (total <= TOP_N) return null
  return (
    <button className="show-all" aria-expanded={open} onClick={onToggle}>
      {open ? 'Show fewer' : `Show all ${total}`}
      <span className={'chev' + (open ? ' open' : '')} aria-hidden />
    </button>
  )
}

function Highlights({
  server,
  now,
  base,
  craftsStale,
  invStale,
  onItem,
}: {
  server: MockServer
  now: number
  base: number // the sample's own "now", which item history is built from
  craftsStale: boolean
  invStale: boolean
  onItem: (key: string) => void
}) {
  //worst / newest first, so the top 5 are the ones that matter most
  const stuck = server.crafts.data.filter((c) => c.stuck_count >= server.stuckThreshold).sort((a, b) => b.stuck_count - a.stuck_count)
  const done = [...server.completed.data].sort((a, b) => Date.parse(b.completed_at) - Date.parse(a.completed_at))
  const drops = [...server.drops.data].sort((a, b) => a.pct_change - b.pct_change)
  const craftsAt = Date.parse(server.crafts.updated_at ?? '')
  const invAt = Date.parse(server.summary.inventory_updated_at ?? '')
  //which cards are showing all rows
  const [all, setAll] = useState<Record<string, boolean>>({})
  const toggle = (k: string) => setAll((x) => ({ ...x, [k]: !x[k] }))
  const shown = <T,>(k: string, list: T[]) => (all[k] ? list : list.slice(0, TOP_N))
  const listCls = (k: string) => (all[k] ? 'expanded' : undefined)
  const more = (k: string, total: number) => <ShowAll total={total} open={!!all[k]} onToggle={() => toggle(k)} />
  // Two fixed groups, one per feed: Crafts (Stuck, Ended) and Inventory (Drops). Each group's heading
  // carries that feed's "Last known" tag and a link to its page; cards below show the top 5.
  return (
    <div className="dash-groups">
      <section className="dash-group" aria-labelledby="grp-crafts">
        <header className="group-head">
          <h2 id="grp-crafts">Crafts</h2>
          {/* only while the craft feed is silent: these cards are from the last report, not now */}
          {craftsStale && (
            <LastKnown at={craftsAt} now={now} feed="craft">
              Stuck times are as of that report, so the real wait is longer.
            </LastKnown>
          )}
          <a className="group-link" href="#/crafts">
            Open Crafts <span aria-hidden>&rarr;</span>
          </a>
        </header>
        {stuck.length + done.length === 0 && (
          //grey tick, not green, when the feed has stopped: "all clear" is only as of the last report
          <p className={'group-empty' + (craftsStale ? ' stale' : '')}>
            <span className="tick" aria-hidden>&#10003;</span>
            Nothing stuck and nothing ended in the last hour.
            {server.crafts.data.length === 0 && ' Nothing is crafting right now.'}
          </p>
        )}
      {stuck.length > 0 && (
        <div className="panel hl stuck">
          <h2>
            <Icon name="warn" /> Stuck <span className="count">{stuck.length}</span>
            <InfoTip>No progress for {server.stuckThreshold}+ minutes. Click a craft to see what it's waiting on.</InfoTip>
          </h2>
          <ul className={listCls('stuck')}>
            {shown('stuck', stuck).map((c) => (
              <StuckItem key={c.craft_id} craft={c} />
            ))}
          </ul>
          {more('stuck', stuck.length)}
        </div>
      )}

      {done.length > 0 && (
        <div className="panel hl done">
          <h2>
            <Icon name="stop" /> Ended in the last hour <span className="count">{done.length}</span>
            <InfoTip>Finished or cancelled - the game can't tell which.</InfoTip>
          </h2>
          <ul className={listCls('done')}>
            {shown('done', done).map((c) => (
              <li key={c.output_label + c.completed_at} className="hl-row">
                <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.last_remaining_size} px={32} note="Still to make when last seen" noAmount />
                <div className="hl-text">
                  <span className="name" title={plain(c.output_label)}>
                    <McText text={c.output_label} />
                  </span>
                  <span className="sub2">
                    Ended {ago(now - Date.parse(c.completed_at))} · {compact(c.last_remaining_size)} still to make when last seen
                  </span>
                </div>
              </li>
            ))}
          </ul>
          {more('done', done.length)}
        </div>
      )}

      </section>

      <section className="dash-group" aria-labelledby="grp-inventory">
        <header className="group-head">
          <h2 id="grp-inventory">Inventory</h2>
          {invStale && <LastKnown at={invAt} now={now} feed="inventory" />}
          <a className="group-link" href="#/inventory">
            Open Inventory <span aria-hidden>&rarr;</span>
          </a>
        </header>
        {drops.length === 0 && (
          <p className={'group-empty' + (invStale ? ' stale' : '')}>
            <span className="tick" aria-hidden>&#10003;</span>
            No big inventory drops in the last hour.
          </p>
        )}
      {drops.length > 0 && (
        <div className="panel hl drops">
          <h2>
            <Icon name="down" /> Inventory drops <span className="count">{drops.length}</span>
            <InfoTip>
              Fell {Math.round(server.drops.ratio * 100)}% or more within about an hour, from at least {compact(server.drops.min_item)} (items) or{' '}
              {compact(server.drops.min_fluid / 1000)} buckets (fluids). Smaller amounts are ignored. Click one for its history.
            </InfoTip>
          </h2>
          <ul className={listCls('drops')}>
            {shown('drops', drops).map((d) => {
              const row = server.inventoryRows.find((r) => r.item_key === d.item_key)
              return (
                <li key={d.item_key}>
                  <button className="hl-row" onClick={() => onItem(d.item_key)}>
                    <Slot itemKey={d.item_key} label={d.label} size={d.after} kind={d.kind} craftable={row?.craftable} name={row?.name} px={32} noAmount />
                    <div className="hl-text">
                      <span className="name" title={plain(d.label)}>
                        <McText text={d.label} />
                      </span>
                      <span className="sub2">
                        <span title={exact(d.before, d.kind)}>{amount(d.before, d.kind)}</span> &rarr;{' '}
                        <span title={exact(d.after, d.kind)}>{amount(d.after, d.kind)}</span>
                      </span>
                    </div>
                    <Sparkline
                      points={itemHistory(server, d.item_key, base).points}
                      endT={Math.floor(base / 3600_000) * 3600_000}
                      label={`Last 24 hours of ${plain(d.label)}`}
                    />
                    <span className="pct" aria-label={`down ${Math.abs(d.pct_change).toFixed(1)} percent`}>
                      <Icon name="down" />
                      {Math.abs(d.pct_change).toFixed(1)}%
                    </span>
                  </button>
                </li>
              )
            })}
          </ul>
          {more('drops', drops.length)}
        </div>
      )}
      </section>
    </div>
  )
}

// A craft's amount line. For a stuck craft it also names the likely blocker, so you can see the
// cause without expanding it: "48 left · waiting on Eternal Magnetic Chassis +1".
// The blocker is a sub-item whose amount did not move while the craft was stuck ("unchanged"),
// pending items first. Nothing is shown when no sub-item stands out.
function CraftAmount({ craft: c, stuck }: { craft: CraftRow; stuck: boolean }) {
  const d = stuck ? craftDetail(c.craft_id) : null
  const blockers = d ? [...d.pending, ...d.active].filter((x) => x.unchanged) : []
  const first = blockers[0]
  return (
    <span className="sub2 amount-line">
      {compact(c.remaining_size)} left
      {first && (
        <span title={'Waiting on ' + blockers.map((x) => plain(x.label)).join(', ')}>
          {' · waiting on '}
          <b className="blocker">
            <McText text={first.label} />
          </b>
          {blockers.length > 1 && ` +${blockers.length - 1}`}
        </span>
      )}
    </span>
  )
}

// One wording for a craft's state everywhere, with an icon and the same colour as the row's edge:
//   Running               (progress since the last report)
//   No progress · 3 min   (paused, not yet counted as stuck)
//   Stuck · 31 min        (paused for the stuck threshold or longer)
const STUCK_THRESHOLD = 5
// The original page's scale: green at 0 min, yellow at 10, orange at 20, red at 30+.
// Anything counted as stuck is shown at least yellow, so "stuck" never looks green.
function statusColor(minutes: number, threshold: number) {
  return stuckColor(minutes >= threshold ? Math.max(minutes, 10) : minutes)
}
function CraftStatus({ minutes, threshold }: { minutes: number; threshold: number }) {
  const stuck = minutes >= threshold
  const icon = minutes === 0 ? 'play' : stuck ? 'warn' : 'clock'
  const text = minutes === 0 ? 'Running' : stuck ? `Stuck · ${minutes} min` : `No progress · ${minutes} min`
  return (
    <span className={'cstate' + (stuck ? ' stuck' : '')} style={{ color: statusColor(minutes, threshold) }}>
      <Icon name={icon} />
      {text}
    </span>
  )
}

function StuckItem({ craft: c }: { craft: CraftRow }) {
  const [open, setOpen] = useState(false)
  const detail = open ? craftDetail(c.craft_id) : null
  //No colour bar per row here: the card already has one, and two bars side by side are hard to read.
  //The status text carries the colour; an open craft gets a lighter row over a darker item list,
  //so several open crafts stay easy to tell apart.
  return (
    <li className={open ? 'open' : undefined}>
      <button className="hl-row boxed" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" noAmount />
        <div className="hl-text">
          <span className="name" title={plain(c.output_label)}>
            <McText text={c.output_label} />
          </span>
          <CraftAmount craft={c} stuck={c.stuck_count >= STUCK_THRESHOLD} />
        </div>
        <CraftStatus minutes={c.stuck_count} threshold={STUCK_THRESHOLD} />
        <span className={'chev' + (open ? ' open' : '')} aria-hidden />
      </button>
      {detail && (
        <div className="detail">
          {detail.pending.length > 0 && <SubList title="Pending items" word="pending" items={detail.pending} />}
          {detail.active.length > 0 && <SubList title="Active items" word="active" items={detail.active} />}
        </div>
      )}
    </li>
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
            const color = statusColor(c.stuck_count, server.stuckThreshold)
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
                  <Slot itemKey={labelKey(c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" noAmount />
                  <span className="hl-text">
                    <span className="name" title={plain(c.output_label)}>
                      <McText text={c.output_label} />
                    </span>
                    <CraftAmount craft={c} stuck={c.stuck_count >= server.stuckThreshold} />
                  </span>
                  <CraftStatus minutes={c.stuck_count} threshold={server.stuckThreshold} />
                  <span className={'chev' + (open ? ' open' : '')} aria-hidden />
                </button>
                {detail && (
                  <div className="detail" style={{ boxShadow: `inset 3px 0 0 0 ${color}` }}>
                    {detail.pending.length > 0 && <SubList title="Pending items" word="pending" items={detail.pending} />}
                    {detail.active.length > 0 && <SubList title="Active items" word="active" items={detail.active} />}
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

// Sub-items use the same row layout as the craft they belong to:
//   [icon]  Name                         [status, when there is something of note]
//           amount line (muted)
// Anything of note goes on the right with an icon and colour, like a craft's "Stuck · 31 min";
// the name itself stays plain.
function SubList({ title, word, items }: { title: string; word: string; items: SubItem[] }) {
  return (
    <div className="sublist">
      <h4>{title}</h4>
      {items.map((s) => (
        <div className="subrow" key={s.label}>
          <Slot itemKey={labelKey(s.label)} label={s.label} size={s.size} px={32} note={`${word[0].toUpperCase() + word.slice(1)} in this craft`} noAmount />
          <div className="hl-text">
            <span className="name" title={plain(s.label)}>
              <McText text={s.label} />
            </span>
            <span className="sub2">
              {compact(s.size)} {word}
            </span>
          </div>
          {s.unchanged && (
            <Tip align="end" tip="The amount did not move during the stuck period. Likely the culprit.">
              <span className="cstate note-warn">
                <Icon name="warn" />
                Unchanged
              </span>
            </Tip>
          )}
        </div>
      ))}
    </div>
  )
}

// --------------------------------------------------------------- inventory

const WINDOW: Record<ChangeHours, string> = { 1: '1h', 24: '24h', 168: '7d' }

function changeText(c: Change | null, hours: ChangeHours): string {
  if (!c) return 'Too little stock to compare'
  return `${c.pct > 0 ? '+' : c.pct < 0 ? '−' : ''}${Math.abs(c.pct).toFixed(1)}% in ${WINDOW[hours]}`
}

// "−41.5%" in red, "+12.0%" in green, "0%" grey; "—" when the item had too little stock to compare.
function ChangeCell({ c, kind, hours }: { c: Change | null; kind: Kind; hours: ChangeHours }) {
  if (!c) return <span className="muted" title="Too little stock at the start to compare">—</span>
  const cls = Math.abs(c.pct) < 0.5 ? 'chg flat' : c.pct < 0 ? 'chg neg' : 'chg pos'
  return (
    <span className={cls} title={`${amount(c.before, kind)} ${WINDOW[hours]} ago`}>
      {Math.abs(c.pct) < 0.5 ? '0%' : `${c.pct > 0 ? '+' : '−'}${Math.abs(c.pct).toFixed(1)}%`}
    </span>
  )
}

// A page is whole rows: as many columns as fit the width, and as many rows as fit the window
// below the grid (at least 4). Re-measured when the window or the grid changes size.
const ROW_GAP = 2
// Also used for the list view: on a table body, "columns" comes out as 1 and a row is a table row.
function useFitGrid() {
  const gridRef = useRef<HTMLElement>(null)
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
  const [sort, setSort] = useState<'label' | 'size' | 'change'>('label')
  const [hours, setHours] = useState<ChangeHours>(24)
  const [view, setView] = useState<'grid' | 'list'>('grid')
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [empty, setEmpty] = useState(false)
  // Index of the first slot shown, not a page number, so the view stays put when a resize changes the page size.
  const [start, setStart] = useState(0)
  const setPage = (p: number) => setStart((p - 1) * pageSize)
  const { gridRef, pageSize } = useFitGrid()

  const page = Math.floor(start / pageSize) + 1
  const res = queryInventory(server, { search, kind, sort, order, change_hours: hours, include_empty: empty, page, page_size: pageSize })
  const changeOf = (key: string) => res.changes?.[key] ?? null
  const pages = Math.max(1, Math.ceil(res.total / pageSize))
  const cur = Math.min(page, pages)
  const t = server.summary.totals
  const sortBy = (s: 'label' | 'size' | 'change') => {
    if (s === sort) setOrder(order === 'asc' ? 'desc' : 'asc')
    else {
      setSort(s)
      //name A-Z, amount biggest first, change biggest fall first
      setOrder(s === 'size' ? 'desc' : 'asc')
    }
    setPage(1)
  }
  //the change window is only used when sorting by change or in the list (it has the change column)
  const windowOff = sort !== 'change' && view !== 'list'
  //Every sort button keeps room for its arrow (hidden when not selected), so picking a sort
  //never changes button widths and nothing slides under the cursor.
  // Hover hint on each sort button: what it does now, and what pressing it again does.
  const SORT_WORDS = {
    label: { asc: 'A to Z', desc: 'Z to A' },
    size: { asc: 'smallest first', desc: 'largest first' },
    change: { asc: 'biggest fall first', desc: 'biggest rise first' },
  } as const
  const sortTip = (k: 'label' | 'size' | 'change') => {
    const w = SORT_WORDS[k]
    const note = k === 'change' ? <span className="muted">Over the window picked next to it (1h, 24h, 7d).</span> : null
    if (sort !== k)
      return (
        <>
          <span>Sort {k === 'size' ? w.desc : w.asc}.</span>
          {note}
        </>
      )
    const other = order === 'asc' ? 'desc' : 'asc'
    return (
      <>
        <span>
          <b>Now: {w[order]}.</b> Press again for {w[other]}.
        </span>
        {note}
      </>
    )
  }
  const arrow = (s: string) => (
    <span className={'arrow' + (sort === s ? '' : ' off')} aria-hidden={sort !== s}>
      {sort === s && order === 'desc' ? '▼' : '▲'}
    </span>
  )

  return (
    <section className="panel">
      <h2 className="ptitle">
        Inventory
        <InfoTip>
          Hover a slot (long-press on a phone) for the exact amount; click it to open its 7-day history. Fluids are in mB. Sorting by
          amount lists items first, then fluids, because a count and a volume can't be compared. Change compares each amount with 1 hour,
          24 hours or 7 days ago; items that had less than a stack (16 buckets for fluids) then show "—", as their % would be noise.
        </InfoTip>
      </h2>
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
          {(['label', 'size', 'change'] as const).map((k) => (
            <Tip key={k} focusable={false} tip={sortTip(k)}>
              <button aria-pressed={sort === k} onClick={() => sortBy(k)}>
                {k === 'label' ? 'Name' : k === 'size' ? 'Amount' : 'Change'}
                {arrow(k)}
              </button>
            </Tip>
          ))}
        </div>
        {/* The change window only matters when sorting by change or showing the change column.
            It stays in place and greys out otherwise, so the controls never shift under the cursor. */}
        {/* While greyed it explains itself with the shared tooltip (hover, Tab or tap). A plain title
            doesn't work here: browsers show no tooltip over disabled buttons. */}
        <Tip className="seg-tip" off={!windowOff} tip="Used when sorting by Change, or in List view.">
          <div className="seg" role="group" aria-label="Change over">
            {([1, 24, 168] as const).map((h) => (
              <button
                key={h}
                aria-pressed={hours === h}
                disabled={windowOff}
                onClick={() => {
                  setHours(h)
                  if (sort === 'change') setPage(1)
                }}
              >
                {WINDOW[h]}
              </button>
            ))}
          </div>
        </Tip>
        <div className="seg view-seg" role="group" aria-label="View">
          <button aria-pressed={view === 'grid'} onClick={() => setView('grid')}>
            Grid
          </button>
          <button aria-pressed={view === 'list'} onClick={() => setView('list')}>
            List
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
      ) : view === 'grid' ? (
        <div className="slots" ref={gridRef as React.RefObject<HTMLDivElement>}>
          {res.items.map((r) => (
            <Slot
              key={r.item_key}
              itemKey={r.item_key}
              label={r.label}
              size={r.size}
              kind={r.kind}
              craftable={r.craftable}
              name={r.name}
              //sorted by change: say the change in the slot's tooltip
              note={sort === 'change' ? changeText(changeOf(r.item_key), hours) : undefined}
              selected={selected === r.item_key}
              onClick={() => onItem(r.item_key)}
            />
          ))}
        </div>
      ) : (
        <table className="inv-table">
          <thead>
            <tr>
              <th scope="col">
                <button onClick={() => sortBy('label')}>Item{arrow('label')}</button>
              </th>
              <th scope="col" className="num">
                <button onClick={() => sortBy('size')}>Amount{arrow('size')}</button>
              </th>
              <th scope="col" className="num">
                <button onClick={() => sortBy('change')}>
                  Change {WINDOW[hours]}
                  {arrow('change')}
                </button>
              </th>
              <th scope="col">Craftable</th>
            </tr>
          </thead>
          <tbody ref={gridRef as React.RefObject<HTMLTableSectionElement>}>
            {res.items.map((r) => (
              <tr key={r.item_key} className={selected === r.item_key ? 'selected' : undefined} onClick={() => onItem(r.item_key)}>
                <td>
                  {/* the row is clickable; this button is the keyboard / screen reader way in */}
                  <button className="row-open" onClick={(e) => (e.stopPropagation(), onItem(r.item_key))}>
                    <Slot itemKey={r.item_key} label={r.label} size={r.size} kind={r.kind} craftable={r.craftable} name={r.name} px={32} noAmount />
                    <span className="name" title={plain(r.label)}>
                      <McText text={r.label} />
                    </span>
                  </button>
                </td>
                <td className="num" title={exact(r.size, r.kind)}>
                  {r.size === 0 ? <span className="muted">None</span> : amount(r.size, r.kind)}
                </td>
                <td className="num">
                  <ChangeCell c={changeOf(r.item_key)} kind={r.kind} hours={hours} />
                </td>
                <td>{r.craftable ? <span className="yes">Yes</span> : <span className="muted">No</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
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
    </section>
  )
}

// ------------------------------------------------------------ item history

// What the user last used: mouse/touch or keyboard. Read when the modal opens.
let lastInput: 'pointer' | 'keyboard' = 'pointer'
document.addEventListener('pointerdown', () => (lastInput = 'pointer'), true)
document.addEventListener('keydown', () => (lastInput = 'keyboard'), true)

// A native <dialog>: Esc closes it, focus stays inside, and the page behind doesn't move.
// Clicking the dark backdrop closes it too.
// On close the browser puts focus back on the slot that opened it, and shows the focus ring
// (Esc counts as a key press). That's right for keyboard users, so they keep their place,
// but a mouse user just sees a ring stuck on the slot. So if it was opened by mouse,
// drop the focus again.
function ItemModal({ server, base, selected, onClose }: { server: MockServer; base: number; selected: string | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const openedBy = useRef(lastInput)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (selected && !d.open) {
      openedBy.current = lastInput
      d.showModal()
    }
    if (!selected && d.open) d.close()
  }, [selected])
  const handleClose = () => {
    if (openedBy.current === 'pointer') {
      const el = document.activeElement
      if (el instanceof HTMLElement && el.classList.contains('slot')) el.blur()
    }
    onClose()
  }
  return (
    <dialog
      ref={ref}
      className="modal"
      aria-label="Item history"
      onClose={handleClose}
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
  const all = item.points.map((p) => ({ t: Date.parse(p.t), v: p.size }))
  // The chart and the numbers above it cover the picked range. The axis is always the full range,
  // even when the item's history is shorter (the line then starts part-way across).
  const [range, setRange] = useState<24 | 168>(168)
  const startT = endT - range * 3600_000
  const carry = all.filter((p) => p.t <= startT).pop() // value already in place when the range starts
  const inRange = all.filter((p) => p.t > startT)
  const pts = carry ? [{ t: startT, v: carry.v }, ...inRange] : inRange.length ? inRange : [all[all.length - 1]]
  // History covers the whole range if it starts within an hour of the left edge (hourly points: a full
  // 7 days is 168 points, which span 167 hours). Otherwise the change is labelled "Since <first point>".
  const full = all[0].t <= startT + 3600_000
  const span = range === 24 ? '24h' : '7-day'
  const first = pts[0].v
  const last = pts[pts.length - 1].v
  const min = Math.min(...pts.map((p) => p.v))
  const max = Math.max(...pts.map((p) => p.v))
  const pct = first > 0 ? ((last - first) / first) * 100 : null

  return (
    <div className="itemhist">
      <div className="ih-head">
        <Slot itemKey={item.item_key} label={item.label} size={last} kind={item.kind} craftable={row?.craftable} name={row?.name} noAmount />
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
          {span} low <b title={exact(min, item.kind)}>{amount(min, item.kind)}</b>
        </span>
        <span>
          {span} high <b title={exact(max, item.kind)}>{amount(max, item.kind)}</b>
        </span>
        {pct !== null && (
          <span>
            {full ? `Over ${range === 24 ? '24h' : '7 days'}` : `Since ${dayHour(pts[0].t)}`}{' '}
            <b className={pct < 0 ? 'neg' : ''}>
              {pct > 0 ? '+' : ''}
              {pct.toFixed(1)}%
            </b>
          </span>
        )}
        <span>
          Hourly history <InfoTip>One point per hour, changes only, kept 7 days.</InfoTip>
        </span>
        <div className="seg ih-range" role="group" aria-label="Chart range">
          {([24, 168] as const).map((h) => (
            <button key={h} aria-pressed={range === h} onClick={() => setRange(h)}>
              {h === 24 ? '24h' : '7d'}
            </button>
          ))}
        </div>
      </div>
      <LineChart
        label={`${plain(item.label)} over ${range === 24 ? '24 hours' : '7 days'}`}
        color={CYAN}
        endT={endT}
        startT={startT}
        ticks={range === 24 ? '6h' : 'day'}
        step
        zeroBase
        fmtValue={(n) => amount(n, item.kind)}
        points={pts}
        height={200}
      />
    </div>
  )
}

