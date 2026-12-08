// The Watched panel on the Dashboard: how each favourite item and each favourite craft is doing right now.
import type { ReactNode } from 'react'
import { ago, amount, compact, exact } from './format'
import { usePollWith } from './api'
import type { Poll } from './api'
import { mergeChunks, queryByKeys } from './invQuery'
import { McText, plain } from './mcText'
import { IconToggle } from './PrefsUi'
import { useManage } from './manageContext'
import { refocusSibling } from './focus'
import { keyOf, usePrefs } from './prefs'
import type { PrefEntry } from './prefs'
import Slot from './Slot'
import Sparkline from './Sparkline'
import { InfoTip } from './Tip'
import type { Change, CompletedCraftsResponse, CraftsResponse, InventoryRow, ItemRef } from './types'

const FIVE_MIN = 5 * 60_000

function ChangeText({ c, kind }: { c: Change | null | undefined; kind: InventoryRow['kind'] }) {
  if (!c) return <span className="muted">no 24h figure</span>
  const flat = Math.abs(c.pct) < 0.5
  return (
    <span className={'chg ' + (flat ? 'flat' : c.pct < 0 ? 'neg' : 'pos')} title={`${amount(c.before, kind)} 24h ago`}>
      {flat ? '0%' : `${c.pct > 0 ? '+' : '−'}${Math.abs(c.pct).toFixed(1)}%`} <span className="muted">24h</span>
    </span>
  )
}

export default function Watched({
  crafts,
  completed,
  threshold,
  now,
  inventoryTick,
  itemsNote,
  craftsNote,
  onItem,
}: {
  crafts: Poll<CraftsResponse>
  completed: Poll<CompletedCraftsResponse>
  threshold: number
  now: number
  inventoryTick: string | null // the newest inventory report; a new one refetches at once
  itemsNote?: ReactNode // e.g. "Last known: 20 min ago" while the inventory feed is silent
  craftsNote?: ReactNode
  onItem: (item: ItemRef) => void
}) {
  const p = usePrefs()
  const manage = useManage()
  const favItems = p.prefs.items.fav
  const favCrafts = p.prefs.crafts.fav
  const keys = p.keys.items.fav
  // One request per 500 favourites. Refetched when the list changes, when a new inventory report arrives, and every 5 minutes.
  const inv = usePollWith(
    keys.length ? `watched|${inventoryTick ?? ''}|${keys.join('\n')}` : null,
    (signal) => queryByKeys({ sort: 'label', order: 'asc', change_hours: 24, include_empty: true, page: 1, page_size: 1000, sparkline: true }, keys, signal),
    FIVE_MIN,
  )
  const merged = inv.data ? mergeChunks(inv.data, 'label', 'asc') : null
  const rowOf = new Map<string, InventoryRow>()
  // NBT variants share a key: the first row stands for it and the amounts are added up (same unit)
  merged?.items.forEach((r) => {
    const have = rowOf.get(r.item_key)
    if (have) rowOf.set(r.item_key, { ...have, size: have.size + r.size })
    else rowOf.set(r.item_key, r)
  })
  // Once the server sends sparkline data at all, rows without any keep the same gap so the badges line up.
  const sparkSlot = !!merged?.points_until
  const missing = new Set(merged?.missing ?? [])
  const craftRows = crafts.data?.data ?? []

  const itemRows = [...favItems].sort((a, b) => plain(a.label).localeCompare(plain(b.label)))

  type CraftState = { order: number; text: ReactNode; cls: string; edge?: string }
  const craftState = (e: PrefEntry): CraftState => {
    const mine = craftRows.filter((c) => keyOf(c, c.output_label) === e.key)
    const stuck = mine.filter((c) => c.stuck_count >= threshold).sort((a, b) => b.stuck_count - a.stuck_count)[0]
    if (stuck) return { order: 0, cls: 'bad', edge: 'var(--bad)', text: `Stuck · ${stuck.stuck_count} min` }
    if (mine.length) {
      const run = mine.find((c) => c.stuck_count === 0)
      if (run) return { order: 1, cls: 'good', text: `Crafting · ${compact(run.remaining_size)} left` }
      const slow = [...mine].sort((a, b) => b.stuck_count - a.stuck_count)[0]
      return { order: 1, cls: 'warn', text: `Crafting · no progress for ${slow.stuck_count} min` }
    }
    if (crafts.data === null) return { order: 4, cls: 'muted', text: crafts.error ? 'Not loaded' : '…' }
    const ended = (completed.data?.data ?? []).filter((c) => keyOf(c, c.output_label) === e.key).sort((a, b) => Date.parse(b.completed_at) - Date.parse(a.completed_at))[0]
    if (ended) return { order: 2, cls: 'muted', text: `Ended ${ago(now - Date.parse(ended.completed_at))}` }
    return { order: 3, cls: 'muted', text: 'Idle / not running' }
  }
  const craftList = favCrafts
    .map((e) => ({ e, s: craftState(e) }))
    .sort((a, b) => a.s.order - b.s.order || plain(a.e.label).localeCompare(plain(b.e.label)))

  const none = favItems.length + favCrafts.length === 0
  return (
    <section className="dash-group" aria-labelledby="grp-watched">
      <header className="group-head">
        <h2 id="grp-watched">Watched</h2>
        <button className="group-link linkbtn" onClick={() => manage('items')}>
          Manage favourites
        </button>
      </header>
      <div className="panel watched">
        {none ? (
          <p className="empty compact">
            Nothing watched yet — favourite an item or craft to follow it here.
            <InfoTip>
              To follow an item, open it (click it in Inventory or Drops) and press <b>Favourite</b>. To follow a craft, open it on the Crafts page (or in Stuck) and press <b>Favourite</b>.
              Favourites stay on top of their lists, and show up here.
            </InfoTip>
          </p>
        ) : (
          <>
            <div className="sublist">
              <h4>
                Items <span className="count">{favItems.length}</span> {itemsNote}
              </h4>
              {favItems.length === 0 && <p className="empty">No favourite items. Open an item and press Favourite.</p>}
              {keys.length > 0 && inv.data === null && (inv.error ? <p className="empty">Couldn't load these (retrying). Showing the names only.</p> : <p className="loading" role="status">Loading…</p>)}
              {keys.length > 0 && inv.data !== null && inv.error && <p className="hint">Couldn't refresh these just now; showing the last answer.</p>}
              <ul className="watch-list">
                {itemRows.map((e) => {
                  const r = rowOf.get(e.key)
                  const kind = r?.kind ?? e.kind ?? 'item'
                  const label = r?.label ?? e.label
                  const known = merged !== null
                  const state: { text: string; cls: string } | null = !known
                    ? null
                    : missing.has(e.key) || !r
                      ? { text: 'not in inventory', cls: 'muted' }
                      : r.size === 0
                        ? { text: 'out of stock', cls: 'warn' }
                        : { text: 'in stock', cls: 'good' }
                  const mine = craftRows.filter((c) => keyOf(c, c.output_label) === e.key)
                  const jam = mine.some((c) => c.stuck_count >= threshold)
                  const size = r?.size ?? 0
                  const pts = merged?.points[e.key]
                  const until = merged?.points_until ? Date.parse(merged.points_until) : NaN
                  return (
                    <li key={e.key} className={'watch-row' + (jam ? ' jam' : '')}>
                      <button
                        className="hl-row"
                        onClick={() => onItem({ item_key: e.key, label, kind, size, name: r?.name, craftable: r?.craftable })}
                      >
                        <Slot itemKey={e.key} label={label} size={size} kind={kind} craftable={r?.craftable} name={r?.name} px={32} noAmount note={r ? undefined : 'Not in the inventory right now'} />
                        <span className="hl-text">
                          <span className="name" title={plain(label)}>
                            <McText text={label} />
                          </span>
                          <span className="sub2">
                            {r ? (
                              <>
                                <b className="amt-text" title={exact(r.size, kind)}>
                                  {r.size === 0 ? 'none' : amount(r.size, kind)}
                                </b>{' · '}
                                <ChangeText c={merged?.changes[e.key]} kind={kind} />
                              </>
                            ) : (
                              <>&nbsp;</>
                            )}
                          </span>
                        </span>
                        {pts && pts.length > 0 && !Number.isNaN(until) ? (
                          <Sparkline points={pts} endT={until} label={`Last 24 hours of ${plain(label)}`} />
                        ) : (
                          sparkSlot && <span className="spark-empty" aria-hidden="true" />
                        )}
                        <span className="badges">
                          {mine.length > 0 && <span className={'wbadge ' + (jam ? 'bad' : 'good')}>{jam ? 'stuck' : 'crafting'}</span>}
                          {state && <span className={'wbadge ' + state.cls}>{state.text}</span>}
                        </span>
                      </button>
                      <IconToggle kind="fav" pressed label={`Remove ${plain(label)} from favourites`} onClick={(ev) => (refocusSibling(ev.currentTarget), p.toggle('items', 'fav', e))} />
                    </li>
                  )
                })}
              </ul>
            </div>

            <div className="sublist">
              <h4>
                Crafts <span className="count">{favCrafts.length}</span> {craftsNote}
              </h4>
              {favCrafts.length === 0 && <p className="empty">No favourite crafts. Open a craft on the Crafts page and press Favourite.</p>}
              <ul className="watch-list">
                {craftList.map(({ e, s }) => (
                  <li key={e.key} className="watch-row" style={s.edge ? { boxShadow: `inset 3px 0 0 0 ${s.edge}` } : undefined}>
                    <div className="hl-row">
                      <Slot itemKey={e.key} label={e.label} size={0} kind={e.kind ?? 'item'} px={32} noAmount note="Craft" />
                      <span className="hl-text">
                        <span className="name" title={plain(e.label)}>
                          <McText text={e.label} />
                        </span>
                        <span className={'sub2 wstate ' + s.cls}>{s.text}</span>
                      </span>
                    </div>
                    <IconToggle kind="fav" pressed label={`Remove ${plain(e.label)} from favourites`} onClick={(ev) => (refocusSibling(ev.currentTarget), p.toggle('crafts', 'fav', e))} />
                  </li>
                ))}
              </ul>
            </div>
          </>
        )}
      </div>
    </section>
  )
}
