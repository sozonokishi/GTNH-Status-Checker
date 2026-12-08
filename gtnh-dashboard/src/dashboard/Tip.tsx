// Small hover tooltip, used for explanations that would otherwise sit on the page as a line of grey text.
// Opens on mouse hover, keyboard focus (Tab) and tap (phones have no hover). Esc closes it.
//
//   <Tip tip="Explanation">anything</Tip>   wraps something that already exists (a chip, a tag)
//   <InfoTip>Explanation</InfoTip>          a small (i) icon to put after a heading

import { cloneElement, isValidElement, useId, useRef, useState } from 'react'
import type { ReactElement, ReactNode } from 'react'

export function Tip({
  tip,
  children,
  className,
  align = 'start',
  label,
  off,
  focusable = true,
}: {
  tip: ReactNode
  children: ReactNode
  className?: string
  align?: 'start' | 'end' // start: opens from the left edge towards the right; end: the other way
  label?: string // accessible name, when the wrapped thing has no text of its own
  off?: boolean // no tooltip and no extra Tab stop right now; the wrapper stays so the layout doesn't change
  focusable?: boolean // false: the wrapped thing is already focusable (a button), so the wrapper adds no Tab stop
}) {
  const id = useId()
  const [closed, setClosed] = useState(false)
  const [tapped, setTapped] = useState(false) // phones: a tap opens it, a tap elsewhere closes it
  const [side, setSide] = useState(align)
  const box = useRef<HTMLSpanElement>(null)
  if (off) return <span className={'has-tip' + (className ? ' ' + className : '')}>{children}</span>
  //Just before it shows: if it would run off either edge of the screen, open it the other way.
  const place = (e: { currentTarget: HTMLElement }) => {
    const t = e.currentTarget.getBoundingClientRect()
    const w = box.current?.offsetWidth || 280 // hidden boxes measure 0: assume the max width
    const fitsStart = t.left + w <= window.innerWidth - 8
    const fitsEnd = t.right - w >= 8
    setSide(align === 'start' ? (fitsStart || !fitsEnd ? 'start' : 'end') : fitsEnd || !fitsStart ? 'end' : 'start')
  }
  return (
    <span
      className={'has-tip' + (closed ? ' tip-closed' : '') + (tapped ? ' tip-open' : '') + (className ? ' ' + className : '')}
      onMouseEnter={place}
      onFocus={place}
      onPointerDown={(e) => {
        if (focusable && e.pointerType === 'touch') {
          place(e)
          setTapped(!tapped)
        }
      }}
      tabIndex={focusable ? 0 : undefined}
      aria-label={label}
      aria-describedby={focusable ? id : undefined}
      onKeyDown={(e) => {
        //first Esc closes the tooltip only (not the item window it may sit in); the next one goes on as usual
        if (e.key === 'Escape' && !closed) {
          e.preventDefault()
          e.stopPropagation()
          setClosed(true)
        }
      }}
      onMouseLeave={() => setClosed(false)}
      onBlur={() => {
        setClosed(false)
        setTapped(false)
      }}
    >
      {!focusable && isValidElement(children)
        ? cloneElement(children as ReactElement<{ 'aria-describedby'?: string }>, { 'aria-describedby': id })
        : children}
      <span ref={box} className={'tip-box ' + side} role="tooltip" id={id}>
        {tip}
      </span>
    </span>
  )
}

// A filled dot with a cut-out "i": reads as "info", not as a round button or radio box.
export function InfoTip({ children, align }: { children: ReactNode; align?: 'start' | 'end' }) {
  return (
    <Tip tip={children} className="info" align={align} label="More info">
      <svg viewBox="0 0 16 16" aria-hidden>
        <circle cx="8" cy="8" r="8" fill="currentColor" />
        <path d="M8 7v5M8 4v1.6" stroke="var(--surface)" strokeWidth="2" />
      </svg>
    </Tip>
  )
}
