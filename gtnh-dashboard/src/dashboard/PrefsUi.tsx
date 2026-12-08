// Small pieces of the favourites / ignore feature that several panels share, and the Manage dialog.
import { useEffect, useRef, useState } from 'react'
import Slot from './Slot'
import { useManage } from './manageContext'
import { refocus } from './focus'
import type { KeyboardEvent, MouseEvent, RefObject } from 'react'
import { McText, plain } from './mcText'
import { MAX_EXCLUDE, usePrefs } from './prefs'
import type { ListId, PrefEntry, Which } from './prefs'

export function StarIcon({ filled = true }: { filled?: boolean }) {
  return (
    <svg className="star-ico" viewBox="0 0 16 16" width="14" height="14" aria-hidden focusable="false">
      <path
        d="M8 1.4l2 4.3 4.7.5-3.5 3.2 1 4.6L8 11.6 3.8 14l1-4.6L1.3 6.2 6 5.7z"
        fill={filled ? 'currentColor' : 'none'}
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinejoin="miter"
      />
    </svg>
  )
}
// "Eye with a slash": ignored
export function HideIcon() {
  return (
    <svg className="star-ico" viewBox="0 0 16 16" width="14" height="14" aria-hidden focusable="false">
      <path d="M1 8s2.6-4.5 7-4.5S15 8 15 8s-2.6 4.5-7 4.5S1 8 1 8z" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <circle cx="8" cy="8" r="1.8" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <path d="M2.5 13.5l11-11" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  )
}

// A favourite's marker in front of a name (not interactive).
export function StarMark() {
  return (
    <span className="star-mark">
      <StarIcon />
      <span className="sr-only">Favourite: </span>
    </span>
  )
}
export function IgnoredTag() {
  return <span className="tag ignored">ignored</span>
}

// Icon-only toggle (a real button, 32px square) for rows that have room for one: the Ended list, the Watched panel.
export function IconToggle({ kind, pressed, label, onClick }: { kind: Which; pressed: boolean; label: string; onClick: (e: MouseEvent<HTMLButtonElement>) => void }) {
  return (
    <button className={'icobtn ' + kind} aria-pressed={pressed} aria-label={label} title={label} onClick={onClick}>
      {kind === 'fav' ? <StarIcon filled={pressed} /> : <HideIcon />}
    </button>
  )
}

// "Favourite" and "Ignore" for one item or craft: the item window and a craft's expanded detail.
export function PrefButtons({ list, entry, ignoreHint, hiddenLine }: { list: ListId; entry: PrefEntry; ignoreHint: string; hiddenLine?: string }) {
  const p = usePrefs()
  const st = p.stateOf(list, entry.key)
  return (
    <div className="pref-btns">
      <button className="pbtn" aria-pressed={st === 'fav'} onClick={() => p.toggle(list, 'fav', entry)}>
        <StarIcon filled={st === 'fav'} /> Favourite
      </button>
      <button
        className="pbtn"
        aria-pressed={st === 'ignore'}
        onClick={(e) => {
          p.toggle(list, 'ignore', entry)
          if (hiddenLine) refocus(e.currentTarget, `[data-hl="${hiddenLine}"] button`)
        }}
      >
        <HideIcon /> Ignore
      </button>
      {st === 'ignore' && <span className="pref-hint">{ignoreHint}</span>}
      {!p.persisted && <span className="pref-hint warn">This browser won't save it; it lasts until the tab is closed.</span>}
    </div>
  )
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`

// "3 ignored crafts hidden · Show · Manage". `n` null: not counted yet (nothing is shown).
export function HiddenLine({ id, list, n, noun, showing, onToggle }: { id: string; list: ListId; n: number | null; noun: string; showing: boolean; onToggle: () => void }) {
  const manage = useManage()
  if (!showing && !n) return null
  return (
    <p className="hidden-line" data-hl={id}>
      <span>{showing ? <>Showing ignored {noun}s, greyed out.</> : <>{plural(n!, 'ignored ' + noun)} hidden.</>}</span>
      <button className="linkbtn" aria-pressed={showing} onClick={onToggle}>
        {showing ? 'Hide them' : 'Show them'}
      </button>
      <button className="linkbtn" onClick={() => manage(list)}>
        Manage
      </button>
    </p>
  )
}

// ------------------------------------------------------------------ manage

const matches = (e: PrefEntry, q: string) => !q || plain(e.label).toLowerCase().includes(q) || e.key.toLowerCase().includes(q)

function Entries({ list, which, entries, q, searchRef }: { list: ListId; which: Which; entries: PrefEntry[]; q: string; searchRef: RefObject<HTMLInputElement | null> }) {
  const p = usePrefs()
  const [open, setOpen] = useState<string | null>(null) // the row whose item_key is showing (tap or Enter on the name)
  const what = (list === 'items' ? 'item ' : 'craft ') + (which === 'fav' ? 'favourites' : 'ignore list')
  const keyId = (k: string) => `mg-key-${list}-${which}-${encodeURIComponent(k)}`
  const shown = [...entries].reverse().filter((e) => matches(e, q))
  return (
    <div className="mg-block">
      <h5>
        {which === 'fav' ? 'Favourites' : 'Ignored'}{' '}
        <span className="count">{q ? `${shown.length} of ${entries.length}` : entries.length}</span>
      </h5>
      {shown.length === 0 ? (
        <p className="empty">{entries.length === 0 ? 'None.' : 'No matches.'}</p>
      ) : (
        <ul>
          {shown.map((e) => (
            <li key={e.key} className="mg-row">
              <Slot itemKey={e.key} label={e.label} size={0} kind={e.kind ?? 'item'} px={32} noAmount noTip />
              <div className="mg-text">
                <button
                  className="mg-name"
                  title={`${plain(e.label)}\n${e.key}`}
                  aria-expanded={open === e.key}
                  aria-controls={open === e.key ? keyId(e.key) : undefined}
                  onClick={() => setOpen(open === e.key ? null : e.key)}
                >
                  <span className="name">
                    <McText text={e.label} />
                  </span>
                </button>
                {open === e.key && <code id={keyId(e.key)}>{e.key}</code>}
              </div>
              <button
                className="mg-remove"
                aria-label={`Remove ${plain(e.label)} from the ${what}`}
                title="Remove"
                onClick={(ev) => {
                  // the row goes away: focus the next Remove button, else the previous one, else the search box
                  const li = ev.currentTarget.closest('li')
                  const near = li?.nextElementSibling ?? li?.previousElementSibling
                  p.remove(list, which, e.key)
                  window.setTimeout(() => (near?.querySelector<HTMLElement>('.mg-remove') ?? searchRef.current)?.focus(), 60)
                }}
              >
                <span aria-hidden>&times;</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {list === 'items' && which === 'ignore' && entries.length > MAX_EXCLUDE && (
        <p className="hint warn">The inventory can only leave out {MAX_EXCLUDE.toLocaleString('en-US')} items at a time, so only the newest {MAX_EXCLUDE.toLocaleString('en-US')} here are hidden. Remove some.</p>
      )}
    </div>
  )
}

const TABS: { id: ListId; label: string; sub: string }[] = [
  { id: 'items', label: 'Items', sub: 'inventory, drops, Watched' },
  { id: 'crafts', label: 'Crafts', sub: 'in progress, stuck, ended' },
]

function ManageBody({ initial, onClose }: { initial: ListId; onClose: () => void }) {
  const p = usePrefs()
  const [tab, setTab] = useState<ListId>(initial)
  const [q, setQ] = useState('')
  const searchRef = useRef<HTMLInputElement>(null)
  const needle = q.trim().toLowerCase()
  const count = (l: ListId) => p.prefs[l].fav.length + p.prefs[l].ignore.length
  const onKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const i = TABS.findIndex((t) => t.id === tab)
    const to = e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? TABS.length - 1 : null
    if (to === null) return
    e.preventDefault()
    const t = TABS[(to + TABS.length) % TABS.length]
    setTab(t.id)
    document.getElementById('mg-tab-' + t.id)?.focus()
  }
  const t = TABS.find((x) => x.id === tab)!
  return (
    <div
      className="manage"
      onKeyDown={(e) => {
        // Esc clears the search first, wherever focus is in the dialog; with it empty, Esc closes the dialog as usual
        if (e.key === 'Escape' && q) {
          e.preventDefault()
          e.stopPropagation()
          setQ('')
        }
      }}
    >
      <div className="mg-head">
        <div className="ih-head">
          <h3>Favourites and ignored</h3>
          <button className="btn" onClick={onClose}>
            Close
          </button>
        </div>
        <div className="mg-tools">
          <div className="mg-tabs" role="tablist" aria-label="Which lists">
            {TABS.map((x) => (
              <button
                key={x.id}
                id={'mg-tab-' + x.id}
                role="tab"
                aria-selected={tab === x.id}
                aria-controls="mg-panel"
                tabIndex={tab === x.id ? 0 : -1}
                onClick={() => setTab(x.id)}
                onKeyDown={onKey}
              >
                {x.label} <span className="count">{count(x.id)}</span>
              </button>
            ))}
          </div>
          <input
            ref={searchRef}
            type="search"
            className="mg-search"
            placeholder="Search name or key"
            aria-label="Search the lists by name or key"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
      </div>
      <div className="mg-body" role="tabpanel" id="mg-panel" aria-labelledby={'mg-tab-' + tab}>
        <p className="hint">
          Saved in this browser only (a phone and a computer keep their own). Used for: {t.sub}. Remove undoes an entry at once.
          {tab === 'crafts' && ' An ignored craft that gets stuck is still shown, greyed out and counted.'}
        </p>
        {!p.persisted && <p className="net-note">This browser is not letting the page save anything (private mode, or storage is full or off). Your lists last until this tab is closed.</p>}
        <div className="mg-cols">
          <Entries list={tab} which="fav" entries={p.prefs[tab].fav} q={needle} searchRef={searchRef} />
          <Entries list={tab} which="ignore" entries={p.prefs[tab].ignore} q={needle} searchRef={searchRef} />
        </div>
      </div>
    </div>
  )
}

export function ManageDialog({ open, tab, onClose }: { open: boolean; tab: ListId; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog
      ref={ref}
      className="modal manage-modal"
      aria-label="Favourites and ignored"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      {open && <ManageBody initial={tab} onClose={onClose} />}
    </dialog>
  )
}
