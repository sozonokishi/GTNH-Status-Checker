// Small pieces of the favourites / ignore feature that several panels share, and the Manage dialog.
import { useEffect, useRef } from 'react'
import { useManage } from './manageContext'
import { refocus } from './focus'
import type { MouseEvent, ReactNode } from 'react'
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
export function HiddenLine({ id, n, noun, showing, onToggle }: { id: string; n: number | null; noun: string; showing: boolean; onToggle: () => void }) {
  const manage = useManage()
  if (!showing && !n) return null
  return (
    <p className="hidden-line" data-hl={id}>
      <span>{showing ? <>Showing ignored {noun}s, greyed out.</> : <>{plural(n!, 'ignored ' + noun)} hidden.</>}</span>
      <button className="linkbtn" aria-pressed={showing} onClick={onToggle}>
        {showing ? 'Hide them' : 'Show them'}
      </button>
      <button className="linkbtn" onClick={manage}>
        Manage
      </button>
    </p>
  )
}

// ------------------------------------------------------------------ manage

function Entries({ list, which, entries }: { list: ListId; which: Which; entries: PrefEntry[] }) {
  const p = usePrefs()
  const what = (list === 'items' ? 'item ' : 'craft ') + (which === 'fav' ? 'favourites' : 'ignore list')
  return (
    <div className="mg-block">
      <h5>
        {which === 'fav' ? 'Favourites' : 'Ignored'} <span className="count">{entries.length}</span>
      </h5>
      {entries.length === 0 ? (
        <p className="empty">None.</p>
      ) : (
        <ul>
          {[...entries].reverse().map((e) => (
            <li key={e.key} className="mg-row">
              <div className="mg-text">
                <span className="name" title={plain(e.label)}>
                  <McText text={e.label} />
                </span>
                <code>{e.key}</code>
              </div>
              <button
                className="btn mg-remove"
                aria-label={`Remove ${plain(e.label)} from the ${what}`}
                onClick={(ev) => {
                  // the row goes away: focus the next Remove button, else the previous one, else Close
                  const li = ev.currentTarget.closest('li')
                  const next = li?.nextElementSibling ?? li?.previousElementSibling
                  p.remove(list, which, e.key)
                  window.setTimeout(() => (next?.querySelector<HTMLElement>('button') ?? document.querySelector<HTMLElement>('.manage .ih-head button'))?.focus(), 60)
                }}
              >
                Remove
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

export function ManageDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const p = usePrefs()
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    if (!open && d.open) d.close()
  }, [open])
  const body: ReactNode = open && (
    <div className="manage">
      <div className="ih-head">
        <h3>Favourites and ignored</h3>
        <button className="btn" onClick={onClose} autoFocus>
          Close
        </button>
      </div>
      <p className="hint">
        Saved in this browser only, so a phone and a computer keep their own lists. Items and crafts have separate lists. Removing an entry undoes it at once.
      </p>
      {!p.persisted && <p className="net-note">This browser is not letting the page save anything (private mode, or storage is full or off). Your lists last until this tab is closed.</p>}
      <h4 className="mg-h">Items (inventory, drops, Watched)</h4>
      <div className="mg-cols">
        <Entries list="items" which="fav" entries={p.prefs.items.fav} />
        <Entries list="items" which="ignore" entries={p.prefs.items.ignore} />
      </div>
      <h4 className="mg-h">Crafts (in progress, stuck, ended)</h4>
      <div className="mg-cols">
        <Entries list="crafts" which="fav" entries={p.prefs.crafts.fav} />
        <Entries list="crafts" which="ignore" entries={p.prefs.crafts.ignore} />
      </div>
      <p className="hint">An ignored craft that gets stuck is still shown, greyed out and counted, so a real jam is never hidden.</p>
    </div>
  )
  return (
    <dialog
      ref={ref}
      className="modal"
      aria-label="Favourites and ignored"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      {body}
    </dialog>
  )
}
