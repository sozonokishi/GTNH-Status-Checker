import { useRef, useState } from 'react'
import { exact, modName, slotAmount } from './format'
import { iconUrl, placeholder } from './icons'
import type { Kind } from './types'
import { McText, plain } from './mcText'
import { StarIcon } from './PrefsUi'

// The single place that decides how an item or fluid icon looks.
export function ItemIcon({ itemKey, label }: { itemKey: string; label: string }) {
  const url = iconUrl(itemKey, label)
  // remembers which URL failed, so a reused Slot showing another item tries again
  const [brokenUrl, setBrokenUrl] = useState<string>()
  // key={url}: a reused <img> keeps painting the previous item's picture until the new src has loaded
  if (url && url !== brokenUrl) return <img key={url} className="icon" src={url} alt="" draggable={false} loading="lazy" onError={() => setBrokenUrl(url)} />
  const p = placeholder(itemKey, label)
  return (
    <span className="icon ph" style={{ background: p.bg, color: p.fg }} aria-hidden>
      {p.text}
    </span>
  )
}

export interface SlotProps {
  itemKey: string
  label: string
  size: number
  kind?: Kind
  craftable?: boolean
  name?: string // internal id, used for the mod line
  note?: string // replaces the Craftable/Fluid line (e.g. "Remaining")
  px?: 32 | 48
  selected?: boolean
  onClick?: () => void
  noTip?: boolean // no hover tooltip (the row around it says it all)
  mark?: 'fav' | 'ignored' // a favourite gets a star in the corner; an ignored one is dimmed
  noAmount?: boolean // the row already shows the amount as text: don't repeat it on the icon
}

// In-game style slot: bevelled square, icon, amount bottom-right, "Craft" for
// craftable-but-empty, and a hover/focus/long-press tooltip like the game's.
export default function Slot({ itemKey, label, size, kind = 'item', craftable, name, note, px = 48, selected, onClick, noAmount, mark, noTip }: SlotProps) {
  const wrap = useRef<HTMLSpanElement>(null)
  const timer = useRef<number | undefined>(undefined)
  const hide = useRef<number | undefined>(undefined)
  const long = useRef(false)
  const [tip, setTip] = useState<{ x: number; y: number; above: boolean } | null>(null)

  const show = () => {
    const r = wrap.current!.getBoundingClientRect()
    const above = r.bottom + 130 > window.innerHeight && r.top > 130
    setTip({ x: Math.max(4, Math.min(r.left, window.innerWidth - 280)), y: above ? r.top - 6 : r.bottom + 6, above })
  }
  const empty = size === 0 && craftable
  const mod = modName(name ?? itemKey, kind)
  const cls = 'slot s' + px + (selected ? ' selected' : '') + (mark === 'ignored' ? ' ignored' : '') + (kind === 'fluid' ? ' fluid' : '')
  const inner = (
    <>
      <ItemIcon itemKey={itemKey} label={label} />
      {mark === 'fav' && <StarIcon />}
      {noAmount ? null : empty ? <b className="amt craft">Craft</b> : size > 0 || !craftable ? <b className="amt">{slotAmount(size)}</b> : null}
    </>
  )

  return (
    <span
      ref={wrap}
      className="slot-wrap"
      onPointerEnter={(e) => e.pointerType !== 'touch' && show()}
      onPointerLeave={() => {
        clearTimeout(timer.current)
        setTip(null)
      }}
      onFocus={show}
      onBlur={() => setTip(null)}
      onPointerDown={(e) => {
        if (e.pointerType !== 'touch') return
        long.current = false
        clearTimeout(hide.current)
        timer.current = window.setTimeout(() => {
          long.current = true
          show()
          hide.current = window.setTimeout(() => setTip(null), 3000)
        }, 450)
      }}
      onPointerUp={() => clearTimeout(timer.current)}
      onPointerCancel={() => clearTimeout(timer.current)}
      onContextMenu={(e) => long.current && e.preventDefault()}
    >
      {onClick ? (
        <button
          className={cls}
          aria-label={`${plain(label)}, ${exact(size, kind)}${mark === 'fav' ? ', favourite' : mark === 'ignored' ? ', ignored' : ''}`}
          onClick={() => {
            if (long.current) long.current = false
            else {
              setTip(null)
              onClick()
            }
          }}
        >
          {inner}
        </button>
      ) : (
        <span className={cls}>{inner}</span>
      )}
      {tip && !noTip && (
        <span className="tip" role="tooltip" style={{ left: tip.x, top: tip.y, transform: tip.above ? 'translateY(-100%)' : undefined }}>
          <span className="t-name">
            <McText text={label} />
          </span>
          <span className="t-amt">{empty ? 'Not in stock' : exact(size, kind)}</span>
          <span className="t-meta">{note ?? [craftable ? 'Craftable' : '', kind === 'fluid' ? 'Fluid' : ''].filter(Boolean).join(' / ')}</span>
          {mod && <span className="t-mod">{mod}</span>}
        </span>
      )}
    </span>
  )
}
