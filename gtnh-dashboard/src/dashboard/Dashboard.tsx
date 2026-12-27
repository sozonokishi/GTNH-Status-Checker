import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react'
import LineChart from './Chart'
import { ago, amount, compact, dayHour, exact, stuckColor } from './format'
import { ApiError, getJson, postJson, useCraftDetails, useDebounced, usePoll, usePollWith } from './api'
import { useIdle } from './idle'
import { matchedKeys } from './matchedKeys'
import type { Poll } from './api'
import Slot from './Slot'
import type {
  Change,
  InventoryRow,
  ChangeHours,
  CompletedCraftsResponse,
  CraftDetailResponse,
  CraftRow,
  CraftsResponse,
  DropsResponse,
  InventoryQueryBody,
  InventoryResponse,
  ItemHistoryResponse,
  ItemRef,
  Kind,
  SubItem,
  SummaryResponse,
} from './types'
import type { ReactNode } from 'react'
import { McText, plain } from './mcText'
import Icon from './StatusIcon'
import Sparkline from './Sparkline'
import { InfoTip, Tip } from './Tip'
import { HiddenLine, IconToggle, IgnoredTag, ManageDialog, PrefButtons, StarMark } from './PrefsUi'
import { refocus } from './focus'
import { ManageContext } from './manageContext'
import { keyOf, MAX_EXCLUDE, usePrefs } from './prefs'
import type { ListId } from './prefs'
import { mergeChunks, queryByKeys } from './invQuery'
import { rowKeys } from './rowKeys'
import { readShowEmpty, writeShowEmpty } from './showEmpty'
import Watched from './Watched'
import { CancelButton, ControlProvider, LoginControl, RequestButton, RequestsPanel } from './ControlUi'

const ENDED_EXPLAIN = (
  <>
    The game can't say whether a craft finished or was cancelled. "Left" is how much of the output was still to make the last
    time it was seen (up to a minute before it vanished). 0 or small: most likely finished. Large: it either made a big chunk
    in its last minute, or was cancelled.
  </>
)

const STALE_AFTER_MS = 3 * 60_000
const INV_STALE_AFTER_MS = 15 * 60_000
const CYAN = '#22d3ee'
const DEFAULT_THRESHOLD = 5 // only until the server reports its own stuck_threshold
const SECOND = 1000
const ALERT_POLL_MS = 30 * SECOND // /summary and /get-crafts: also the idle interval, so idle mode never changes the stale/late margins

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

// keyOf (item_key, or a label-derived key for crafts stored before 2026-12-07) lives in prefs.ts: it is also
// the identity of a favourite or ignored craft.

// Newest of the given ISO timestamps, as ms; null when none is set.
function newest(...times: (string | null | undefined)[]): number | null {
  const ms = times.filter((t): t is string => !!t).map((t) => Date.parse(t))
  return ms.length ? Math.max(...ms) : null
}


export default function Dashboard() {
  const now = useNow()
  const [expanded, setExpanded] = useState<number | null>(null)
  const [selected, setSelected] = useState<ItemRef | null>(null)
  const [manageOpen, setManageOpen] = useState(false)
  const [manageTab, setManageTab] = useState<ListId>('items')
  const prefs = usePrefs()
  const page = useHashPage()

  // The live feeds. Each keeps its last good answer when a refetch fails.
  const summary = usePoll<SummaryResponse>('/summary', ALERT_POLL_MS, ALERT_POLL_MS)
  const crafts = usePoll<CraftsResponse>('/get-crafts?latest=true', ALERT_POLL_MS, ALERT_POLL_MS) // the game posts every 60 s
  const completed = usePoll<CompletedCraftsResponse>('/crafts/completed?hours=1', 60 * SECOND)
  const drops = usePoll<DropsResponse>('/inventory/drops', 60 * SECOND)

  // Opens the item's history in a modal, so the page doesn't jump.
  const openItem = (item: ItemRef) => setSelected(item)

  const craftRows = crafts.data?.data ?? []
  const threshold = crafts.data?.stuck_threshold ?? summary.data?.stuck_threshold ?? DEFAULT_THRESHOLD
  const craftsAt = newest(crafts.data?.updated_at, summary.data?.crafts_updated_at)
  const invAt = newest(summary.data?.inventory_updated_at)
  // Idle mode (idle.ts): /summary and /get-crafts keep their normal interval, so the stale verdicts below stay
  // honest while idle; only the other feeds pause.
  const idleState = useIdle()
  const bannersRef = useBannerHeight()
  const craftsAge = craftsAt === null ? null : now - craftsAt
  const invAge = invAt === null ? null : now - invAt

  // Can't reach the server: what is shown is the last answer received, not live.
  const down = !!(summary.error || crafts.error)
  const haveCrafts = crafts.data !== null || summary.data !== null
  // Hidden while the server is unreachable: then we can't tell whether the in-game feed stopped.
  const craftsStale = haveCrafts && !down && (craftsAge === null || craftsAge > STALE_AFTER_MS)
  const invStale = summary.data !== null && !down && (invAge === null || invAge > INV_STALE_AFTER_MS)

  // Ignored crafts are left out of the lists and counts, unless they are stuck: a real jam is never hidden.
  const stuckCount = craftRows.filter((c) => c.stuck_count >= threshold).length
  const hiddenCrafts = craftRows.filter((c) => c.stuck_count < threshold && prefs.isIgnored('crafts', keyOf(c, c.output_label))).length
  const dropCount = (drops.data?.data ?? []).filter((d) => !prefs.isIgnored('items', d.item_key)).length
  const pageInfo = PAGES.find((p) => p.id === page)!
  const skipped = crafts.data?.skipped_count ?? 0
  const lastData = Math.max(crafts.at ?? 0, summary.at ?? 0)

  return (
    <ManageContext.Provider value={(tab) => (setManageTab(tab ?? 'items'), setManageOpen(true))}>
    <ControlProvider>
      {/* craft feed only: not on the Inventory page, which isn't built from it */}
      {/* one sticky stack: the red feed warning on top, the calm idle notice below it; both can show */}
      <div className="banners" ref={bannersRef}>
        <FeedBanner show={craftsStale && page !== 'inventory'} feedKey={crafts.data?.updated_at ?? null} age={craftsAge === null ? 'yet' : ago(craftsAge)} never={craftsAge === null} />
        <IdleBanner show={idleState.paused} />
      </div>
    <div className="app">
      <nav className="side" aria-label="Pages">
        <div className="side-brand">
          <i className="brand" aria-hidden />
          <span>GTNH Craft Dashboard</span>
        </div>
        <ul className="side-nav">
          {PAGES.map((p) => {
            const running = craftRows.length - hiddenCrafts
            //wide screens: worded counts under the page name; phone tabs: one compact badge
            const meta =
              p.id === 'crafts' && crafts.data ? (
                <>
                  {running} {running === 1 ? 'craft' : 'crafts'}
                  {stuckCount > 0 && <> · <b className="warn">{stuckCount} stuck</b></>}
                </>
              ) : p.id === 'inventory' && dropCount > 0 ? (
                <b className="bad">{dropCount} {dropCount === 1 ? 'drop' : 'drops'}</b>
              ) : null
            const badge =
              p.id === 'crafts' && stuckCount > 0 ? { n: stuckCount, cls: 'warn' }
              : p.id === 'inventory' && dropCount > 0 ? { n: dropCount, cls: 'bad' }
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
        <header className="top">
          <h1>{pageInfo.label}</h1>
          {/* Each page shows only the feed it is built from. The Dashboard shows none: its cards say
              "Last known: …" themselves when their feed has stopped. */}
          {page !== 'dashboard' && (
            <div className="fresh" aria-label="Data freshness">
              {page === 'crafts' && (
                <FreshChip what="Crafts" ageMs={craftsAge} known={haveCrafts} everyMs={60_000} staleMs={STALE_AFTER_MS} every="60 s" stale="3 min" />
              )}
              {page === 'inventory' && (
                <FreshChip what="Inventory" ageMs={invAge} known={summary.data !== null} everyMs={5 * 60_000} staleMs={INV_STALE_AFTER_MS} every="5 min" stale="15 min" />
              )}
            </div>
          )}
          <LoginControl />
        </header>

        {down && (
          <p className="net-note" role="status">
            <b>Can't reach the server (retrying).</b>{' '}
            {lastData > 0 ? <>Showing what was received at {clockAt(lastData)}.</> : <>Nothing has loaded yet. The server may be waking up, which can take up to a minute.</>}
          </p>
        )}
        {skipped > 0 && page !== 'inventory' && (
          <p className="skip-note" title={crafts.data?.skipped.map((x) => x.reason).join('; ')}>
            <b>{skipped}</b> crafting {skipped === 1 ? 'CPU' : 'CPUs'} couldn't be read in the last report, so {skipped === 1 ? 'a craft' : 'some crafts'} may be missing below.
          </p>
        )}

        {page !== 'inventory' && <RequestsPanel now={now} />}

        {page === 'dashboard' && (
          <div className="dash-stack">
            <Watched
              crafts={crafts}
              completed={completed}
              threshold={threshold}
              now={now}
              inventoryTick={summary.data?.inventory_updated_at ?? null}
              itemsNote={invStale && invAt !== null ? <LastKnown at={invAt} now={now} feed="inventory" /> : null}
              craftsNote={craftsStale && craftsAt !== null ? <LastKnown at={craftsAt} now={now} feed="craft" /> : null}
              onItem={openItem}
            />
            <Highlights
              crafts={crafts}
              completed={completed}
              drops={drops}
              threshold={threshold}
              now={now}
              craftsAt={craftsAt}
              invAt={invAt}
              craftsStale={craftsStale}
              invStale={invStale}
              onItem={openItem}
            />
          </div>
        )}

        {page === 'crafts' && <Crafts crafts={crafts} threshold={threshold} expanded={expanded} setExpanded={setExpanded} />}

        {page === 'inventory' && (
          <>
            <Inventory totals={summary.data?.totals ?? null} now={now} onItem={openItem} selected={selected?.item_key ?? null} />
            {/* under the inventory: above it, a changing height would change the measured page size */}
            <RequestsPanel now={now} />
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

      <ItemModal selected={selected} onClose={() => setSelected(null)} />
      <ManageDialog open={manageOpen} tab={manageTab} onClose={() => setManageOpen(false)} />
    </div>
    </ControlProvider>
    </ManageContext.Provider>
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
// ageMs null: the server has never had a report (or nothing has loaded yet: known=false).
function FreshChip({ what, ageMs, known, everyMs, staleMs, every, stale }: { what: string; ageMs: number | null; known: boolean; everyMs: number; staleMs: number; every: string; stale: string }) {
  if (!known)
    return (
      <span className="chip wait">
        <i aria-hidden />
        <b>{what}</b> …
      </span>
    )
  if (ageMs === null)
    return (
      <span className="chip stale">
        <i aria-hidden />
        <b>{what}</b> Stale · no report yet
      </span>
    )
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

// Puts the height of the banner stack into --banner-h (0 when it is empty) so the sticky sidebar sits under it.
function useBannerHeight() {
  const ref = useRef<HTMLDivElement>(null)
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
  }, [])
  return ref
}

// Calm grey strip while idle mode is on (no input for IDLE_MS, see idle.ts). Any input ends it. It never replaces
// the red feed warning; the two stack.
function IdleBanner({ show }: { show: boolean }) {
  if (!show) return null
  return (
    <div className="banner paused" role="status">
      <span>
        <b>Idle:</b> big panels are paused to save bandwidth; alerts stay live. Move the mouse or press a key to resume.
      </span>
    </div>
  )
}

// Full-width warning across the top of every page while the craft feed is silent.
// Closing it hides it for this outage only: if the feed comes back and stops again, it shows again.
function FeedBanner({ show, feedKey, age, never }: { show: boolean; feedKey: string | null; age: string; never: boolean }) {
  const [closedFor, setClosedFor] = useState<string | null | undefined>(undefined)
  const visible = show && closedFor !== feedKey
  if (!visible) return null
  return (
    <div className="banner" role="alert">
      <span>
        <b>{never ? 'The craft feed has not reported yet.' : `Craft feed stopped reporting ${age}.`}</b> The in-game script may be down, so crafts shown are the last known state, not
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

// Shown in place of a card's content until its feed has answered once.
function FeedWait({ error }: { error: ApiError | null }) {
  return error ? (
    <p className="empty">Not loaded yet (retrying).</p>
  ) : (
    <p className="loading" role="status">
      Loading…
    </p>
  )
}

function Highlights({
  crafts,
  completed,
  drops: dropsFeed,
  threshold,
  now,
  craftsAt,
  invAt,
  craftsStale,
  invStale,
  onItem,
}: {
  crafts: Poll<CraftsResponse>
  completed: Poll<CompletedCraftsResponse>
  drops: Poll<DropsResponse>
  threshold: number
  now: number
  craftsAt: number | null
  invAt: number | null
  craftsStale: boolean
  invStale: boolean
  onItem: (item: ItemRef) => void
}) {
  const p = usePrefs()
  // Favourites first, ignored last (they only show when asked for, except a stuck craft, which always shows).
  const rank = (list: 'crafts' | 'items', key: string) => (p.isFav(list, key) ? 2 : p.isIgnored(list, key) ? 0 : 1)
  //worst / newest first, so the top 5 are the ones that matter most. A stuck craft is listed even if it is ignored (greyed out).
  const stuck = (crafts.data?.data ?? [])
    .filter((c) => c.stuck_count >= threshold)
    // favourites first, then by stuck time; ignoring has no effect on the order (a jam is a jam)
    .sort((a, b) => +p.isFav('crafts', keyOf(b, b.output_label)) - +p.isFav('crafts', keyOf(a, a.output_label)) || b.stuck_count - a.stuck_count)
  const doneAll = [...(completed.data?.data ?? [])].sort(
    (a, b) => rank('crafts', keyOf(b, b.output_label)) - rank('crafts', keyOf(a, a.output_label)) || Date.parse(b.completed_at) - Date.parse(a.completed_at),
  )
  const dropsAll = [...(dropsFeed.data?.data ?? [])].sort((a, b) => rank('items', b.item_key) - rank('items', a.item_key) || a.pct_change - b.pct_change)
  const [showIgn, setShowIgn] = useState<Record<string, boolean>>({}) // panels that also show their ignored rows
  //which cards are showing all rows
  const [all, setAll] = useState<Record<string, boolean>>({})
  const doneIgn = doneAll.filter((c) => p.isIgnored('crafts', keyOf(c, c.output_label)))
  const dropsIgn = dropsAll.filter((d) => p.isIgnored('items', d.item_key))
  const done = showIgn.done ? doneAll : doneAll.filter((c) => !doneIgn.includes(c))
  const drops = showIgn.drops ? dropsAll : dropsAll.filter((d) => !dropsIgn.includes(d))
  const doneCount = doneAll.length - doneIgn.length // ignored ones are never counted
  const dropsCount = dropsAll.length - dropsIgn.length
  // "Show them" also opens the whole list: the ignored rows sort last, so they would otherwise be behind "Show all"
  const line = (k: 'done' | 'drops', n: number, noun: string) =>
    n > 0 ? (
      <HiddenLine
        n={n}
        noun={noun}
        showing={!!showIgn[k]}
        id={k}
        list={k === 'done' ? 'crafts' : 'items'}
        onToggle={() => {
          setAll((x) => ({ ...x, [k]: !showIgn[k] })) // opens the whole list while ignored rows show, and closes it again after
          setShowIgn((x) => ({ ...x, [k]: !x[k] }))
          if (showIgn[k]) refocus(null, `[data-hl="${k}"] button`)
        }}
      />
    ) : null
  const doneLine = line('done', doneIgn.length, 'ended craft')
  // stable row keys (moving a row, e.g. after Favourite, must not rebuild it and lose focus); a suffix only for true duplicates
  const seenDone = new Map<string, number>()
  const dropsLine = line('drops', dropsIgn.length, 'drop')
  const toggle = (k: string) => setAll((x) => ({ ...x, [k]: !x[k] }))
  const shown = <T,>(k: string, list: T[]) => (all[k] ? list : list.slice(0, TOP_N))
  const listCls = (k: string) => (all[k] ? 'expanded' : undefined)
  const more = (k: string, total: number) => <ShowAll total={total} open={!!all[k]} onToggle={() => toggle(k)} />
  // Details only for the stuck crafts that are on screen (top 5, or all after "Show all"); they refresh with each craft post.
  const visibleStuck = shown('stuck', stuck)
  const { details, failed } = useCraftDetails(
    visibleStuck.map((c) => c.craft_id),
    crafts.data?.updated_at ?? null,
  )
  const craftsReady = crafts.data !== null
  const doneReady = completed.data !== null
  const dropsReady = dropsFeed.data !== null
  // Two fixed groups, one per feed: Crafts (Stuck, Ended) and Inventory (Drops). Each group's heading
  // carries that feed's "Last known" tag and a link to its page; cards below show the top 5.
  return (
    <div className="dash-groups">
      <section className="dash-group" aria-labelledby="grp-crafts">
        <header className="group-head">
          <h2 id="grp-crafts">Crafts</h2>
          {/* only while the craft feed is silent: these cards are from the last report, not now */}
          {craftsStale && craftsAt !== null && (
            <LastKnown at={craftsAt} now={now} feed="craft">
              Stuck times are as of that report, so the real wait is longer.
            </LastKnown>
          )}
          <a className="group-link" href="#/crafts">
            Open Crafts <span aria-hidden>&rarr;</span>
          </a>
        </header>
        {(!craftsReady || !doneReady) && stuck.length + done.length === 0 && <FeedWait error={crafts.error ?? completed.error} />}
        {craftsReady && doneReady && stuck.length + done.length === 0 && (
          //grey tick, not green, when the feed has stopped: "all clear" is only as of the last report
          <p className={'group-empty' + (craftsStale ? ' stale' : '')}>
            <span className="tick" aria-hidden>&#10003;</span>
            Nothing stuck and nothing ended in the last hour.
            {crafts.data?.data.length === 0 && ' Nothing is crafting right now.'}
          </p>
        )}
        {done.length === 0 && doneLine}
      {stuck.length > 0 && (
        <div className="panel hl stuck">
          <h2>
            <Icon name="warn" /> Stuck <span className="count">{stuck.length}</span>
            <InfoTip>No progress for {threshold}+ minutes. Click a craft to see what it's waiting on.</InfoTip>
          </h2>
          <ul className={listCls('stuck')}>
            {visibleStuck.map((c) => (
              <StuckItem key={c.craft_id} craft={c} rows={crafts.data?.data ?? []} threshold={threshold} detail={details[c.craft_id]} detailFailed={!!failed[c.craft_id]} />
            ))}
          </ul>
          {more('stuck', stuck.length)}
        </div>
      )}

      {done.length > 0 && (
        <div className="panel hl done">
          <h2>
            <Icon name="stop" /> Ended in the last hour <span className="count">{doneCount}</span>
            <InfoTip>{ENDED_EXPLAIN}</InfoTip>
          </h2>
          {doneLine}
          <ul className={listCls('done')}>
            {shown('done', done).map((c) => {
              const left = c.last_remaining_size
              const entry = { key: keyOf(c, c.output_label), label: c.output_label }
              const st = p.stateOf('crafts', entry.key)
              const base = `${c.output_label}|${c.completed_at}`
              const dup = seenDone.get(base) ?? 0
              seenDone.set(base, dup + 1)
              return (
                <li key={dup ? `${base}#${dup}` : base} className={'hl-row ended-row' + (st === 'ignore' ? ' is-ignored' : '')}>
                  <Slot itemKey={keyOf(c, c.output_label)} label={c.output_label} size={left} px={32} note={left < 0 ? 'Invalid amount reported by the game' : 'Still to make when last seen'} noAmount />
                  <div className="hl-text">
                    <div className="ended-top">
                      <span className="name" title={plain(c.output_label)}>
                        {st === 'fav' && <StarMark />}
                        <McText text={c.output_label} />
                      </span>
                      <span className="ended-ago">{ago(now - Date.parse(c.completed_at))}</span>
                    </div>
                    <span>
                      <Tip
                        className={'ended-badge ' + (left < 0 ? 'unknown' : left === 0 ? 'zero' : 'some')}
                        align="start"
                        tip={
                          left < 0
                            ? `The game reported an invalid amount (${exact(left, 'item')}).`
                            : left === 0
                              ? 'Nothing was left, so it most likely finished.'
                              : `${exact(left, 'item')} left when last seen, up to a minute before it vanished.`
                        }
                      >
                        {left < 0 ? 'amount unknown' : left === 0 ? 'nothing left' : `${compact(left)} left`}
                      </Tip>
                      {st === 'ignore' && <IgnoredTag />}
                    </span>
                  </div>
                  <span className="row-prefs">
                    <IconToggle kind="fav" pressed={st === 'fav'} label={`${st === 'fav' ? 'Remove from' : 'Add to'} favourite crafts: ${plain(c.output_label)}`} onClick={() => p.toggle('crafts', 'fav', entry)} />
                    <IconToggle kind="ignore" pressed={st === 'ignore'} label={`${st === 'ignore' ? 'Stop ignoring' : 'Ignore'} this craft: ${plain(c.output_label)}`} onClick={(e) => (p.toggle('crafts', 'ignore', entry), refocus(e.currentTarget, '[data-hl="done"] button'))} />
                  </span>
                </li>
              )
            })}
          </ul>
          {more('done', done.length)}
        </div>
      )}

      </section>

      <section className="dash-group" aria-labelledby="grp-inventory">
        <header className="group-head">
          <h2 id="grp-inventory">Inventory</h2>
          {invStale && invAt !== null && <LastKnown at={invAt} now={now} feed="inventory" />}
          <a className="group-link" href="#/inventory">
            Open Inventory <span aria-hidden>&rarr;</span>
          </a>
        </header>
        {!dropsReady && <FeedWait error={dropsFeed.error} />}
        {dropsReady && drops.length === 0 && (
          <p className={'group-empty' + (invStale ? ' stale' : '')}>
            <span className="tick" aria-hidden>&#10003;</span>
            No big inventory drops in the last hour.
          </p>
        )}
        {drops.length === 0 && dropsLine}
      {drops.length > 0 && (
        <div className="panel hl drops">
          <h2>
            <Icon name="down" /> Inventory drops <span className="count">{dropsCount}</span>
            <InfoTip>
              Fell {Math.round((dropsFeed.data?.ratio ?? 0.25) * 100)}% or more within about an hour, from at least {compact(dropsFeed.data?.min_item ?? 64)} (items) or{' '}
              {compact((dropsFeed.data?.min_fluid ?? 16000) / 1000)} buckets (fluids). Smaller amounts are ignored. Click one for its history.
            </InfoTip>
          </h2>
          {dropsLine}
          <ul className={listCls('drops')}>
            {shown('drops', drops).map((d) => {
              const st = p.stateOf('items', d.item_key)
              return (
                <li key={d.item_key} className={st === 'ignore' ? 'is-ignored' : undefined}>
                  <button className="hl-row" onClick={() => onItem({ item_key: d.item_key, label: d.label, kind: d.kind, size: d.after })}>
                    <Slot itemKey={d.item_key} label={d.label} size={d.after} kind={d.kind} px={32} noAmount />
                    <div className="hl-text">
                      <span className="name" title={plain(d.label)}>
                        {st === 'fav' && <StarMark />}
                        <McText text={d.label} />
                      </span>
                      <span className="sub2">
                        {st === 'ignore' && <><IgnoredTag />{' '}</>}
                        <span title={exact(d.before, d.kind)}>{amount(d.before, d.kind)}</span> &rarr;{' '}
                        <span title={exact(d.after, d.kind)}>{amount(d.after, d.kind)}</span>
                      </span>
                    </div>
                    <Sparkline
                      points={d.points}
                      endT={Date.parse(d.after_at)}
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
function CraftAmount({ craft: c, detail, ignored }: { craft: CraftRow; detail?: CraftDetailResponse; ignored?: boolean }) {
  const blockers = detail ? [...detail.pending, ...detail.active].filter((x) => x.unchanged).sort((a, b) => b.unchanged_minutes - a.unchanged_minutes) : []
  const first = blockers[0]
  return (
    <span className="sub2 amount-line">
      {ignored && <><IgnoredTag />{' '}</>}
      {compact(c.remaining_size)} left
      {first && (
        <span title={'Waiting on ' + blockers.map((x) => `${plain(x.label)} (unchanged ${x.unchanged_minutes} min)`).join(', ')}>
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

function StuckItem({ craft: c, rows, threshold, detail, detailFailed }: { craft: CraftRow; rows: CraftRow[]; threshold: number; detail?: CraftDetailResponse; detailFailed: boolean }) {
  const [open, setOpen] = useState(false)
  const p = usePrefs()
  const st = p.stateOf('crafts', keyOf(c, c.output_label))
  //No colour bar per row here: the card already has one, and two bars side by side are hard to read.
  //The status text carries the colour; an open craft gets a lighter row over a darker item list,
  //so several open crafts stay easy to tell apart.
  return (
    <li className={(open ? 'open' : '') + (st === 'ignore' ? ' is-ignored' : '') || undefined}>
      <div className="craft-line">
      <button className="hl-row boxed" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Slot itemKey={keyOf(c, c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" noAmount />
        <div className="hl-text">
          <span className="name" title={plain(c.output_label)}>
            {st === 'fav' && <StarMark />}
            <McText text={c.output_label} />
          </span>
          <CraftAmount craft={c} detail={detail} ignored={st === 'ignore'} />
        </div>
        <CraftStatus minutes={c.stuck_count} threshold={threshold} />
        <span className={'chev' + (open ? ' open' : '')} aria-hidden />
      </button>
      <CancelButton craft={c} rows={rows} />
      </div>
      {open && (
        <div className="detail">
          <Detail detail={detail} failed={detailFailed} actions={<CraftPrefs craft={c} />} />
        </div>
      )}
    </li>
  )
}

// ------------------------------------------------------------------ crafts

// Stuck crafts whose "waiting on" line is fetched on this page: the worst few, so a long list doesn't
// cost dozens of requests a minute. The expanded craft is always fetched.
const BLOCKER_LOOKUPS = 10

function Crafts({
  crafts,
  threshold,
  expanded,
  setExpanded,
}: {
  crafts: Poll<CraftsResponse>
  threshold: number
  expanded: number | null
  setExpanded: (id: number | null) => void
}) {
  const p = usePrefs()
  const [showIgn, setShowIgn] = useState(false)
  const isStuck = (c: CraftRow) => c.stuck_count >= threshold
  const ignoredOf = (c: CraftRow) => p.isIgnored('crafts', keyOf(c, c.output_label))
  const rank = (c: CraftRow) => (p.isFav('crafts', keyOf(c, c.output_label)) ? 2 : ignoredOf(c) && !isStuck(c) ? 0 : 1)
  // Favourites first, then most stuck first, so trouble is at the top of the list. Ignored crafts are hidden (or greyed
  // when shown on request), except a stuck one: that is always listed.
  const sorted = [...(crafts.data?.data ?? [])].sort((a, b) => rank(b) - rank(a) || b.stuck_count - a.stuck_count || b.remaining_size - a.remaining_size)
  const hidden = sorted.filter((c) => ignoredOf(c) && !isStuck(c)).length
  const rows = showIgn ? sorted : sorted.filter((c) => !(ignoredOf(c) && !isStuck(c)))
  const wanted = rows.filter((c) => c.stuck_count >= threshold).slice(0, BLOCKER_LOOKUPS).map((c) => c.craft_id)
  if (expanded !== null && rows.some((c) => c.craft_id === expanded) && !wanted.includes(expanded)) wanted.push(expanded)
  const { details, failed } = useCraftDetails(wanted, crafts.data?.updated_at ?? null)
  return (
    <section className="panel">
      <h2 className="ptitle">Crafts in progress</h2>
      {crafts.data !== null && hidden > 0 && <HiddenLine id="crafts" list="crafts" n={hidden} noun="craft" showing={showIgn} onToggle={() => setShowIgn(!showIgn)} />}
      {crafts.data === null ? (
        <FeedWait error={crafts.error} />
      ) : rows.length === 0 ? (
        <p className="empty">{hidden > 0 ? 'Nothing else is crafting right now.' : 'Nothing is crafting right now.'}</p>
      ) : (
        <div className="list">
          {rows.map((c) => {
            const open = expanded === c.craft_id
            const color = statusColor(c.stuck_count, threshold)
            const detail = details[c.craft_id]
            const st = p.stateOf('crafts', keyOf(c, c.output_label))
            return (
              <Fragment key={c.craft_id}>
                <div className="craft-line ruled">
                <button
                  id={`craft-${c.craft_id}`}
                  className={'crow' + (st === 'ignore' ? ' is-ignored' : '')}
                  style={{ boxShadow: `inset 3px 0 0 0 ${color}` }}
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? null : c.craft_id)}
                >
                  <Slot itemKey={keyOf(c, c.output_label)} label={c.output_label} size={c.remaining_size} px={32} note="Remaining" noAmount />
                  <span className="hl-text">
                    <span className="name" title={plain(c.output_label)}>
                      {st === 'fav' && <StarMark />}
                      <McText text={c.output_label} />
                    </span>
                    <CraftAmount craft={c} detail={c.stuck_count >= threshold ? detail : undefined} ignored={st === 'ignore'} />
                  </span>
                  <CraftStatus minutes={c.stuck_count} threshold={threshold} />
                  <span className={'chev' + (open ? ' open' : '')} aria-hidden />
                </button>
                <CancelButton craft={c} rows={crafts.data?.data ?? []} />
                </div>
                {open && (
                  <div className="detail" style={{ boxShadow: `inset 3px 0 0 0 ${color}` }}>
                    <Detail detail={detail} failed={!!failed[c.craft_id]} actions={<CraftPrefs craft={c} />} />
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
// A craft's own Favourite / Ignore, shown at the top of its expanded detail. It applies to every craft of that output.
function CraftPrefs({ craft: c }: { craft: CraftRow }) {
  return (
    <PrefButtons
      list="crafts"
      entry={{ key: keyOf(c, c.output_label), label: c.output_label }}
      ignoreHint="Ignored: hidden from Crafts in progress and Ended. It is still shown, greyed out, if it gets stuck."
      hiddenLine="crafts"
    />
  )
}

function Detail({ detail, failed, actions }: { detail?: CraftDetailResponse; failed: boolean; actions?: ReactNode }) {
  if (!detail)
    return (
      <>
        {actions}
        {failed ? (
          <p className="empty">Couldn't load this craft's items (it may have ended). Retrying with the next update.</p>
        ) : (
          <p className="loading" role="status">
            Loading…
          </p>
        )}
      </>
    )
  if (detail.pending.length + detail.active.length === 0)
    return (
      <>
        {actions}
        <p className="empty">No items listed for this craft.</p>
      </>
    )
  return (
    <>
      {actions}
      {detail.pending.length > 0 && <SubList title="Pending items" word="pending" items={detail.pending} />}
      {detail.active.length > 0 && <SubList title="Active items" word="active" items={detail.active} />}
    </>
  )
}

function SubList({ title, word, items }: { title: string; word: string; items: SubItem[] }) {
  const keys = rowKeys(items.map((s) => keyOf(s, s.label)))
  return (
    <div className="sublist">
      <h4>{title}</h4>
      {items.map((s, i) => (
        <div className="subrow" key={keys[i]}>
          <Slot itemKey={keyOf(s, s.label)} label={s.label} size={s.size} px={32} note={`${word[0].toUpperCase() + word.slice(1)} in this craft`} noAmount />
          <div className="hl-text">
            <span className="name" title={plain(s.label)}>
              <McText text={s.label} />
            </span>
            <span className="sub2">
              {compact(s.size)} {word}
            </span>
          </div>
          {s.unchanged && (
            <Tip align="end" tip={`The amount has not moved for ${s.unchanged_minutes} min, the longest of this craft's items. Likely the culprit.`}>
              <span className="cstate note-warn">
                <Icon name="warn" />
                Unchanged · {s.unchanged_minutes} min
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
  if (!c) return 'No change figure yet (too little stock, or history too short)'
  return `${c.pct > 0 ? '+' : c.pct < 0 ? '−' : ''}${Math.abs(c.pct).toFixed(1)}% in ${WINDOW[hours]}`
}

// "−41.5%" in red, "+12.0%" in green, "0%" grey; "—" when the item had too little stock to compare.
function ChangeCell({ c, kind, hours }: { c: Change | null; kind: Kind; hours: ChangeHours }) {
  if (!c) return <span className="muted" title="No comparison yet: too little stock at the start, or the history is shorter than the window">—</span>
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
const MAX_PAGE_SIZE = 1000 // the server's cap
// Also used for the list view: on a table body, "columns" comes out as 1 and a row is a table row.
function useFitGrid() {
  const gridRef = useRef<HTMLElement>(null)
  // The pinned-favourites block above the grid (page 1 only). Its height is left out of the measurement, so the
  // page size is the same on every page; otherwise page 1 measured smaller, the page number flipped, and it looped.
  const pinnedRef = useRef<HTMLElement>(null)
  const [fit, setFit] = useState<{ cols: number; rows: number } | null>(null) // null until measured
  const latest = useRef<{ cols: number; rows: number } | null>(null) // newest measurement, applied or pending
  const timer = useRef<number | undefined>(undefined)
  useLayoutEffect(() => {
    const measure = () => {
      const el = gridRef.current
      if (!el) return
      const cols = getComputedStyle(el).gridTemplateColumns.split(' ').filter(Boolean).length || 1
      const rowH = (el.firstElementChild?.getBoundingClientRect().height ?? 40) + ROW_GAP
      const pin = pinnedRef.current
      const pinH = pin ? el.getBoundingClientRect().top - pin.getBoundingClientRect().top : 0
      const top = el.getBoundingClientRect().top + window.scrollY - pinH
      // leave room under the grid for the pager and the note
      const rows = Math.max(4, Math.floor((window.innerHeight - top - 90) / rowH))
      if (latest.current?.cols === cols && latest.current.rows === rows) return
      const first = latest.current === null
      latest.current = { cols, rows }
      clearTimeout(timer.current)
      // the first measurement is applied at once (so the first request has the right size);
      // later ones (resize, rotate, Grid/List) wait until they stop changing
      if (first) setFit({ cols, rows })
      else timer.current = window.setTimeout(() => setFit({ cols, rows }), 300)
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
  useEffect(() => () => clearTimeout(timer.current), [])
  return { gridRef, pinnedRef, pageSize: fit ? Math.min(MAX_PAGE_SIZE, fit.cols * fit.rows) : null }
}

const asRef = (r: InventoryRow): ItemRef => ({ item_key: r.item_key, label: r.label, kind: r.kind, size: r.size, name: r.name, craftable: r.craftable })

function Inventory({
  totals,
  now,
  onItem,
  selected,
}: {
  now: number
  totals: SummaryResponse['totals'] | null
  onItem: (item: ItemRef) => void
  selected: string | null
}) {
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState<Kind | 'all'>('all')
  const [sort, setSort] = useState<'label' | 'size' | 'change'>('label')
  const [hours, setHours] = useState<ChangeHours>(24)
  const [view, setView] = useState<'grid' | 'list'>('grid')
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [empty, setEmpty] = useState(readShowEmpty)
  const [favOnly, setFavOnly] = useState(false)
  const [showIgn, setShowIgn] = useState(false) // also list the ignored items, greyed out
  const prefs = usePrefs()
  // Index of the first slot shown, not a page number, so the view stays put when a resize changes the page size.
  const [start, setStart] = useState(0)
  const setPage = (p: number) => setStart((p - 1) * pageSize)
  const { gridRef, pinnedRef, pageSize: measured } = useFitGrid()
  const pageSize = measured ?? 72 // placeholder until measured; no request is made before that

  const page = Math.floor(start / pageSize) + 1
  //the change window is only used when sorting by change or in the list (it has the change column)
  const windowOff = sort !== 'change' && view !== 'list'
  const q = useDebounced(search.trim(), 250) // don't ask the server on every keystroke

  // Favourites and ignored items (see prefs.ts). Favourites are pinned above the main list on page 1 when no search is
  // active, and left out of the main list so nothing shows twice; ignored items are left out by the server, so pages stay full.
  const favKeys = prefs.keys.items.fav
  const ignoreAll = prefs.keys.items.ignore
  const ignoreKeys = ignoreAll.slice(-MAX_EXCLUDE) // the newest ones, if the list is longer than the server takes
  const pinOn = !favOnly && !q && favKeys.length > 0
  const pinned = pinOn && page === 1
  const exclude = [...(pinOn ? favKeys : []), ...(showIgn ? [] : ignoreKeys)].slice(0, MAX_EXCLUDE) // favourites first: they must never show twice
  const changeHours = windowOff ? undefined : hours

  // The main list. GET while nothing is excluded (so it works exactly as before), POST /inventory/query otherwise.
  const params = new URLSearchParams()
  if (q) params.set('search', q)
  if (kind !== 'all') params.set('kind', kind)
  params.set('sort', sort)
  params.set('order', order)
  if (changeHours) params.set('change_hours', String(changeHours))
  if (empty) params.set('include_empty', 'true')
  params.set('page', String(page))
  params.set('page_size', String(pageSize))
  const body: InventoryQueryBody = { sort, order, page, page_size: pageSize, ...(q ? { search: q } : {}), ...(kind !== 'all' ? { kind } : {}), ...(changeHours ? { change_hours: changeHours } : {}), ...(empty ? { include_empty: true } : {}), exclude }
  const mainId = measured === null || favOnly ? null : exclude.length === 0 ? '/inventory?' + params.toString() : '/inventory/query#' + JSON.stringify(body)
  const inv = usePollWith<InventoryResponse>(
    mainId,
    (signal) => (exclude.length === 0 ? getJson<InventoryResponse>('/inventory?' + params.toString(), signal) : postJson<InventoryResponse>('/inventory/query', body, signal)),
    5 * 60 * SECOND,
  )

  // The favourites: pinned on page 1, or the whole list in "Favourites only" (then paged here, in whole rows like the server does).
  // Always includes ones with none in stock. `missing` are favourites that aren't in the inventory at all.
  const favBody: InventoryQueryBody = { sort, order, page: 1, page_size: MAX_PAGE_SIZE, include_empty: true, ...(favOnly && q ? { search: q } : {}), ...(kind !== 'all' ? { kind } : {}), ...(changeHours ? { change_hours: changeHours } : {}) }
  const favOn = measured !== null && favKeys.length > 0 && (favOnly || pinned)
  const favPoll = usePollWith(
    favOn ? 'fav|' + JSON.stringify(favBody) + '|' + favKeys.join(',') : null,
    (signal) => queryByKeys(favBody, favKeys, signal),
    5 * 60 * SECOND,
  )
  const favRes = favPoll.data ? mergeChunks(favPoll.data, sort, order) : null
  const pinnedRows = pinned && favRes && !favPoll.stale ? favRes.items : [] // not the previous filter's favourites

  // How many ignored items match the current filter (hidden from this page).
  const hiddenBody: InventoryQueryBody = { page: 1, page_size: 1000, include_empty: empty, ...(q ? { search: q } : {}), ...(kind !== 'all' ? { kind } : {}) }
  const hiddenOn = measured !== null && !favOnly && !showIgn && ignoreKeys.length > 0
  const hiddenPoll = usePollWith(
    hiddenOn ? 'hidden|' + JSON.stringify(hiddenBody) + '|' + ignoreKeys.join(',') : null,
    (signal) => queryByKeys({ ...hiddenBody, keys_only: true }, ignoreKeys, signal),
    5 * 60 * SECOND,
  )
  // counts ignored keys that match (NBT variants share a key, so rows would over-count). A new server answers keys_only
  // with matched_keys and no rows; an old one ignores the flag and sends rows, whose keys matchedKeys() counts instead.
  // the last count is kept while a new one loads (poll data stays), so the line doesn't blink and move the grid
  const hiddenN = hiddenOn && hiddenPoll.data ? matchedKeys(hiddenPoll.data).size : null

  // What the grid or table shows: the server's page, or a page of the favourites.
  const favAll = favRes?.items ?? []
  const res = favOnly ? (favKeys.length === 0 ? null : favRes) : inv.data
  const items = favOnly ? favAll.slice(start, start + pageSize) : (inv.data?.items ?? [])
  // keyed by item, not by position: a new page must not reuse the previous page's tiles
  const itemKeys = rowKeys(items.map((r) => r.item_key))
  const pinnedKeys = rowKeys(pinnedRows.map((r) => r.item_key), 'p:')
  const changes = favOnly ? (favRes?.changes ?? {}) : (inv.data?.changes ?? {})
  const changeOf = (key: string) => changes[key] ?? null
  const total = favOnly ? favAll.length : (inv.data?.total ?? 0)
  const ready = favOnly ? favKeys.length === 0 || favRes !== null : inv.data !== null
  const feed = favOnly ? favPoll : inv // errors, staleness and age of whatever is on screen
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const cur = Math.min(page, pages)
  // Items vanished under a page that no longer exists (stock shrank, or the window got wider): go to the last page.
  const lost = ready && total > 0 && items.length === 0 && page > pages
  if (lost) setStart((pages - 1) * pageSize) // React re-renders at once with the new page
  const since = (favOnly ? favRes?.history_since : inv.data?.history_since) ?? null
  const sinceMs = since ? Date.parse(since) : null
  //history is shorter than the chosen window: every change is "—" until it has grown
  const historyShort = !windowOff && ready && (favOnly ? favRes !== null : inv.data?.change_hours === hours) && sinceMs !== null && now - sinceMs < hours * 3600_000
  const sortBy = (s: 'label' | 'size' | 'change') => {
    if (s === sort) setOrder(order === 'asc' ? 'desc' : 'asc')
    else {
      setSort(s)
      //name A-Z, amount biggest first, change biggest fall first
      setOrder(s === 'size' ? 'desc' : 'asc')
    }
    setPage(1)
  }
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

  const markOf = (key: string) => {
    const st = prefs.stateOf('items', key)
    return st === 'fav' ? 'fav' : st === 'ignore' ? 'ignored' : undefined
  }
  const slotOf = (r: InventoryRow, k: string) => (
    <Slot
      key={k}
      itemKey={r.item_key}
      label={r.label}
      size={r.size}
      kind={r.kind}
      craftable={r.craftable}
      name={r.name}
      //sorted by change: say the change in the slot's tooltip
      note={sort === 'change' ? changeText(changeOf(r.item_key), hours) : undefined}
      selected={selected === r.item_key}
      mark={markOf(r.item_key)}
      onClick={() => onItem(asRef(r))}
    />
  )
  const rowOf = (r: InventoryRow, k: string) => {
    const mark = markOf(r.item_key)
    return (
      <tr key={k} className={(selected === r.item_key ? 'selected' : '') + (mark === 'ignored' ? ' is-ignored' : '') || undefined} onClick={() => onItem(asRef(r))}>
        <td>
          {/* the row is clickable; this button is the keyboard / screen reader way in */}
          <button className="row-open" onClick={(e) => (e.stopPropagation(), onItem(asRef(r)))}>
            <Slot itemKey={r.item_key} label={r.label} size={r.size} kind={r.kind} craftable={r.craftable} name={r.name} px={32} noAmount />
            <span className="name" title={plain(r.label)}>
              {mark === 'fav' && <StarMark />}
              <McText text={r.label} />
            </span>
            {mark === 'ignored' && <IgnoredTag />}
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
    )
  }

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
        {totals ? (
          <>
            <span>{totals.items_in_stock.toLocaleString('en-US')} items</span>
            <span>{totals.fluids_in_stock.toLocaleString('en-US')} fluids</span>
            <span>{totals.craftables.toLocaleString('en-US')} craftable</span>
          </>
        ) : (
          <span>Loading totals…</span>
        )}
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
              writeShowEmpty(e.target.checked)
              setPage(1)
            }}
          />{' '}
          Out-of-stock craftables
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={favOnly}
            onChange={(e) => {
              setFavOnly(e.target.checked)
              setStart(0)
            }}
          />{' '}
          Favourites only
        </label>
      </div>
      {!favOnly && <HiddenLine id="inventory" list="items" n={hiddenN} noun="item" showing={showIgn} onToggle={() => (setShowIgn(!showIgn), setStart(0))} />}
      {/* same height as the line, while it has no count (yet) or nothing is hidden, so the grid doesn't move */}
      {!favOnly && !showIgn && !hiddenN && ignoreKeys.length > 0 && <p className="hidden-line placeholder" aria-hidden />}
      {(pinOn ? favKeys.length : 0) + (showIgn ? 0 : ignoreAll.length) > MAX_EXCLUDE && (
        <p className="hint warn">
          {((pinOn ? favKeys.length : 0) + (showIgn ? 0 : ignoreAll.length)).toLocaleString('en-US')} items are favourites or ignored, but the server can only leave out {MAX_EXCLUDE.toLocaleString('en-US')} at once, so some may show twice or not be hidden. Remove some in Manage.
        </p>
      )}

      {/* The grid (or table) is always rendered, so it can be measured while loading and the first request
          already has the right page size. Messages go under it, so the grid never moves when they come and go. */}
      {view === 'grid' ? (
        <>
          {pinnedRows.length > 0 && (
            <div className="pinned" ref={pinnedRef as React.RefObject<HTMLDivElement>}>
              <h3 className="pin-title">
                <StarMark /> Favourites
              </h3>
              <div className={'slots' + (favPoll.stale ? ' inv-busy' : '')}>{pinnedRows.map((r, i) => slotOf(r, pinnedKeys[i]))}</div>
            </div>
          )}
          <div className={'slots' + (feed.stale ? ' inv-busy' : '')} ref={gridRef as React.RefObject<HTMLDivElement>}>
            {items.length === 0 ? (
              <span className="slot-wrap ph-measure" aria-hidden>
                <span className="slot s48" />
              </span>
            ) : (
              items.map((r, i) => slotOf(r, itemKeys[i]))
            )}
          </div>
        </>
      ) : (
        <table className={'inv-table' + (feed.stale ? ' inv-busy' : '')}>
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
          {pinnedRows.length > 0 && (
            <tbody className="pinned-body" ref={pinnedRef as React.RefObject<HTMLTableSectionElement>}>
              <tr className="pin-head">
                <th colSpan={4} scope="colgroup">
                  <StarMark /> Favourites
                </th>
              </tr>
              {pinnedRows.map((r, i) => rowOf(r, pinnedKeys[i]))}
            </tbody>
          )}
          <tbody ref={gridRef as React.RefObject<HTMLTableSectionElement>}>
            {items.length === 0 ? (
              <tr className="ph-measure" aria-hidden>
                <td>
                  <span className="row-open">
                    <span className="slot s32" />
                  </span>
                </td>
                <td />
                <td />
                <td />
              </tr>
            ) : (
              items.map((r, i) => rowOf(r, itemKeys[i]))
            )}
          </tbody>
        </table>
      )}

      {!ready &&
        (feed.error ? (
          <p className="empty">Couldn't load the inventory ({feed.error.status === null ? 'no answer from the server' : feed.error.message}). Retrying.</p>
        ) : (
          <p className="loading" role="status">
            Loading inventory…
          </p>
        ))}
      {ready && favOnly && favKeys.length === 0 && (
        <p className="empty">No favourite items yet. Open an item (click it) and press Favourite.</p>
      )}
      {ready && items.length === 0 && !(favOnly && favKeys.length === 0) && (
        <p className="empty">
          {!favOnly && res?.updated_at === null ? 'No inventory has been reported yet.' : `No match${q ? ` for "${q}"` : ''}${favOnly ? ' among your favourites' : ''}.`}
        </p>
      )}
      {favOnly && favRes !== null && favRes.missing.length > 0 && (
        <p className="hint">
          {favRes.missing.length} {favRes.missing.length === 1 ? 'favourite is' : 'favourites are'} not in the inventory right now (see Watched on the Dashboard).
        </p>
      )}
      {pinOn && page === 1 && favPoll.error && favPoll.data === null && (
        <p className="net-note" role="status">
          <b>Couldn't load your favourites</b>, so they are missing from this page (retrying).
        </p>
      )}
      {ready && feed.error && (
        <p className="net-note" role="status">
          <b>Couldn't refresh</b>, showing {feed.stale ? 'earlier results, not for the current filter or page' : `results from ${clockAt(feed.at ?? now)}`} (retrying).
        </p>
      )}

      <div className="pager">
        <button className="btn" disabled={feed.stale || cur <= 1} onClick={() => setPage(cur - 1)}>
          Prev
        </button>
        <span>
          {!ready ? '…' : feed.stale ? 'Updating…' : `Page ${cur} of ${pages} (${total.toLocaleString('en-US')} entries${pinOn && favRes && favRes.items.length > 0 ? `, plus ${favRes.items.length} pinned ${favRes.items.length === 1 ? 'favourite' : 'favourites'}` : ''})`}
        </span>
        <button className="btn" disabled={feed.stale || cur >= pages} onClick={() => setPage(cur + 1)}>
          Next
        </button>
      </div>

      {historyShort && sinceMs !== null && (
        <p className="hint">
          Since {clockAt(sinceMs)}: change history only started then, so changes over {WINDOW[hours]} show "—" until it is that long.
        </p>
      )}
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
function ItemModal({ selected, onClose }: { selected: ItemRef | null; onClose: () => void }) {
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
    } else {
      // The slot that opened this may be gone now (the item was ignored): keep the keyboard user's place
      window.setTimeout(() => {
        if (document.activeElement === document.body || document.activeElement === null)
          document.querySelector<HTMLElement>('[data-hl="inventory"] button, [data-hl="drops"] button, input[type="search"]')?.focus()
      }, 80)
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
      {selected && <ItemHistory item={selected} onClose={onClose} />}
    </dialog>
  )
}

function ItemHistory({ item, onClose }: { item: ItemRef; onClose: () => void }) {
  const [endT] = useState(() => Date.now()) // the chart's right edge: when the window opened
  const [attempt, setAttempt] = useState(0)
  // fetched once when the window opens (and again on "Try again"; the #fragment is never sent, it only changes the key)
  const hist = usePoll<ItemHistoryResponse>(`/inventory/history?item_key=${encodeURIComponent(item.item_key)}&days=7#${attempt}`, null)
  // The chart and the numbers above it cover the picked range. The axis is always the full range,
  // even when the item's history is shorter (the line then starts part-way across).
  const [picked, setPicked] = useState<24 | 168 | null>(null) // null: choose by how much history there is

  const head = (
    <>
    <div className="ih-head">
      <Slot itemKey={item.item_key} label={item.label} size={item.size} kind={item.kind} craftable={item.craftable} name={item.name} noAmount />
      <h3>
        <McText text={item.label} /> <small>{item.kind === 'fluid' ? 'fluid, mB' : 'item'}</small>
      </h3>
      <button className="btn" onClick={onClose} autoFocus>
        Close
      </button>
    </div>
    <RequestButton item={item} />
    <PrefButtons
      list="items"
      entry={{ key: item.item_key, label: item.label, kind: item.kind }}
      ignoreHint="Ignored: hidden from the Inventory and Drops. Undo here, or in Manage."
    />
    </>
  )

  // Hourly history started 2026-12-07, and the server has none for an item that was never in stock (404).
  const rawPoints = hist.data?.points ?? []
  if (!hist.data || rawPoints.length === 0) {
    const none = hist.error?.status === 404 || (hist.data !== null && rawPoints.length === 0)
    return (
      <div className="itemhist">
        {head}
        {hist.loading ? (
          <p className="loading" role="status">
            Loading history…
          </p>
        ) : none ? (
          <p className="empty">
            No history yet. It is recorded hourly while an item is in stock, and started on 7 Dec 2026, so an item that was never in stock
            has none. Now: <b title={exact(item.size, item.kind)}>{item.size === 0 ? 'none in stock' : amount(item.size, item.kind)}</b>.
          </p>
        ) : (
          <p className="empty">
            Couldn't load the history ({hist.error?.status === null ? 'no answer from the server' : hist.error?.message}).{' '}
            <button className="btn" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </button>
          </p>
        )}
      </div>
    )
  }

  const all = rawPoints.map((p) => ({ t: Date.parse(p.t), v: p.size }))
  // The live amount may have moved since the last hourly point: end the line on it.
  if (all[all.length - 1].v !== item.size && endT > all[all.length - 1].t) all.push({ t: endT, v: item.size })
  // Hourly history only began on 2026-12-07, so open on 24h unless it covers about 2 days or more.
  const range: 24 | 168 = picked ?? (endT - all[0].t >= 48 * 3600_000 ? 168 : 24)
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
      {head}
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
            <button key={h} aria-pressed={range === h} onClick={() => setPicked(h)}>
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

