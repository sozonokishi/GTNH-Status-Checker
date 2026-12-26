// Craft requests and cancels: the header login control, the dialogs, the Cancel button and the Requests panel.
import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, ReactNode } from 'react'
import { ApiError, authJson, usePollWith } from './api'
import { ControlContext, login, logout, newId, useControl, useSession } from './control'
import type { Control } from './control'
import { answered, awaitingAnswer, cancelBlock, cancelPending, commandsPollMs, dropAmount, editAmount, editComposition, gameWarning, MAX_AMOUNT_LENGTH, normalizeAmount, parseAmount, sending, SLOW_POLL_MS, stateText, unansweredId } from './controlLogic'
import { ago, exact } from './format'
import { McText, plain } from './mcText'
import { keyOf } from './prefs'
import Slot from './Slot'
import { Tip } from './Tip'
import { queryByKeys } from './invQuery'
import type { Command, CommandReply, CommandsResponse, CraftRow, ItemRef } from './types'

// ------------------------------------------------------------------ provider

type Open = { type: 'login'; notice?: string } | { type: 'request'; item: ItemRef } | { type: 'cancel'; craft: CraftRow } | null

export function ControlProvider({ children }: { children: ReactNode }) {
  const session = useSession()
  const [open, setOpen] = useState<Open>(null)
  const [opens, setOpens] = useState(0) // a new dialog body (and client_request_id) each time one opens
  const [nonce, setNonce] = useState(0)
  const [every, setEvery] = useState(SLOW_POLL_MS)
  const token = session.token
  const commands = usePollWith<CommandsResponse>(
    token ? `commands|${session.n}|${nonce}` : null,
    (signal) =>
      authJson<CommandsResponse>('/commands', token!, undefined, signal).catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 401) expired(token!)
        throw e
      }),
    every,
    null, // paused while idle, like the other big panels
  )
  const want = commandsPollMs(commands.data?.commands ?? [])
  if (want !== every) setEvery(want)

  const show = (o: Open) => {
    setOpens((n) => n + 1)
    setOpen(o)
  }
  function expired(used: string) {
    if (used !== token) return
    logout()
    show({ type: 'login', notice: 'Your login is no longer valid. Log in again.' })
  }

  const control: Control = {
    loggedIn: token !== null,
    token,
    commands,
    openLogin: () => show({ type: 'login' }),
    openRequest: (item) => show({ type: 'request', item }),
    openCancel: (craft) => show({ type: 'cancel', craft }),
    refresh: () => setNonce((n) => n + 1),
    expired,
  }
  const close = () => setOpen(null)
  // logged out in another tab while a command dialog was open
  const shown = open && open.type !== 'login' && !token ? null : open
  return (
    <ControlContext.Provider value={control}>
      {children}
      <Modal open={shown?.type === 'login'} label="Log in" onClose={close}>
        {shown?.type === 'login' && <LoginForm key={opens} notice={shown.notice} onClose={close} />}
      </Modal>
      <Modal open={shown?.type === 'request'} label="Request a craft" onClose={close}>
        {shown?.type === 'request' && <RequestForm key={opens} item={shown.item} onClose={close} />}
      </Modal>
      <Modal open={shown?.type === 'cancel'} label="Cancel a craft" onClose={close}>
        {shown?.type === 'cancel' && <CancelForm key={opens} craft={shown.craft} onClose={close} />}
      </Modal>
    </ControlContext.Provider>
  )
}

// A native modal <dialog>, like the item and Manage windows: Esc and a backdrop click close it, focus stays inside.
function Modal({ open, label, onClose, children }: { open: boolean; label: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) {
      d.showModal()
      const first = d.querySelector<HTMLElement>('[data-autofocus]')
      first?.focus()
      if (first instanceof HTMLInputElement) first.select()
    }
    if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog
      ref={ref}
      className="modal control-modal"
      aria-label={label}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      {children}
    </dialog>
  )
}

// ------------------------------------------------------------------ login

export function LoginControl() {
  const c = useControl()
  return (
    <button className="btn login-btn" onClick={c.loggedIn ? logout : c.openLogin}>
      {c.loggedIn ? 'Log out' : 'Log in to request crafts'}
    </button>
  )
}

function loginError(e: ApiError): string {
  if (e.status === 401) return 'Wrong key.'
  if (e.status === 503) return 'Requesting and cancelling is not switched on on this server.'
  if (e.status === null) return 'No answer from the server. Try again.'
  return e.message
}

function LoginForm({ notice, onClose }: { notice?: string; onClose: () => void }) {
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [until, setUntil] = useState(0) // lockout end (ms)
  const [now, setNow] = useState(() => Date.now())
  const wait = Math.max(0, Math.ceil((until - now) / 1000))
  useEffect(() => {
    if (!wait) return
    const id = setInterval(() => setNow(Date.now()), 500)
    return () => clearInterval(id)
  }, [wait])
  const submit = async () => {
    if (busy || wait || !key.trim()) return
    setBusy(true)
    setError(null)
    try {
      await login(key.trim())
      setKey('')
      onClose()
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError(null, 'Request failed')
      if (err.status === 429) {
        const t = Date.now()
        setNow(t)
        setUntil(t + (err.retryAfter ?? 60) * 1000)
      } else setError(loginError(err))
      setBusy(false)
    }
  }
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <h3 className="dlg-title">Log in</h3>
      {notice && <p className="net-note">{notice}</p>}
      <label className="field">
        Control key
        <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} data-autofocus />
      </label>
      <p className="hint">Only needed to request or cancel crafts. The key is not saved; this browser stays logged in for 7 days.</p>
      <p className="dlg-error" role="alert">
        {wait ? `Too many failed attempts. Try again in ${wait} s.` : error}
      </p>
      <div className="dlg-actions">
        <button type="button" className="btn" onClick={onClose}>
          Close
        </button>
        <button type="submit" className="btn primary" disabled={busy || wait > 0 || !key.trim()}>
          {busy ? 'Logging in…' : 'Log in'}
        </button>
      </div>
    </form>
  )
}

// ------------------------------------------------------------------ sending a command

// One client_request_id per `target` (what is being asked for) until the server answers for certain, so a double
// click, a retry, or closing and reopening the dialog can't create two commands.
function useSend(path: string, target: string) {
  const c = useControl()
  const key = path + '|' + target
  const [earlier] = useState(() => unansweredId(key)) // left over from a dialog closed without an answer
  const [id] = useState(() => earlier ?? newId())
  const inFlight = useRef(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sent, setSent] = useState<Command | null>(null)
  const send = async (body: object) => {
    const token = c.token
    if (inFlight.current || !token) return
    inFlight.current = true
    setBusy(true)
    setError(null)
    sending(key, id)
    try {
      const r = await authJson<CommandReply>(path, token, { ...body, client_request_id: id })
      answered(key, id, 200)
      setSent(r.command)
      c.refresh()
    } catch (e) {
      answered(key, id, e instanceof ApiError ? e.status : null)
      if (e instanceof ApiError && e.status === 401) c.expired(token)
      else if (e instanceof ApiError && e.status !== null) setError(e.message)
      else setError('No answer from the server. It may or may not have arrived; pressing the button again is safe.')
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }
  return { send, busy, error, sent, earlier: earlier !== null }
}

function EarlierNote() {
  return <p className="hint">An earlier attempt has had no answer. Sending again can't make a second one: if that one arrived, you are shown it instead.</p>
}

function GameNote() {
  const { commands } = useControl()
  if (!commands.data) return <p className="hint">{commands.error ? "Couldn't check whether the game is reporting." : 'Checking whether the game is reporting…'}</p>
  const w = gameWarning(commands.data.game)
  return w ? (
    <p className="net-note" role="status">
      {w.text}
    </p>
  ) : null
}

// The command as the latest /commands answer has it (the POST's reply until then).
function Sent({ command, onClose }: { command: Command; onClose: () => void }) {
  const { commands } = useControl()
  const live = commands.data?.commands.find((x) => x.id === command.id) ?? command
  const done = useRef<HTMLButtonElement>(null)
  useEffect(() => done.current?.focus(), [])
  return (
    <>
      <p role="status">
        Sent: <StateChip command={live} />
      </p>
      <Message command={live} />
      <p className="hint">It is listed under Requests. {awaitingAnswer(live) ? 'The game has it and has not answered yet.' : live.state === 'queued' ? 'The game picks it up with its next report, up to about a minute.' : ''}</p>
      <div className="dlg-actions">
        <button ref={done} type="button" className="btn primary" onClick={onClose}>
          Done
        </button>
      </div>
    </>
  )
}

function ItemHead({ itemKey, label, kind = 'item', children }: { itemKey: string; label: string; kind?: ItemRef['kind']; children?: ReactNode }) {
  return (
    <div className="dlg-item">
      <Slot itemKey={itemKey} label={label} size={0} kind={kind} noAmount noTip />
      <div className="hl-text">
        <b className="dlg-name" title={plain(label)}>
          <McText text={label} />
        </b>
        {children}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ request

// "Request craft" in the item window. Where the window was opened without knowing whether the item is craftable
// (a drop row), it asks, once, and only while logged in.
export function RequestButton({ item }: { item: ItemRef }) {
  const c = useControl()
  const ask = c.loggedIn && item.craftable === undefined
  const q = usePollWith(ask ? 'craftable|' + item.item_key : null, (signal) => queryByKeys({ page: 1, page_size: 1000 }, [item.item_key], signal), null)
  const craftable = item.craftable ?? (!q.stale && !!q.data?.[0]?.items.some((r) => r.craftable))
  if (!c.loggedIn || !craftable) return null
  return (
    <button className="btn primary request-btn" onClick={() => c.openRequest(item)}>
      Request craft
    </button>
  )
}

function RequestForm({ item, onClose }: { item: ItemRef; onClose: () => void }) {
  const { commands } = useControl()
  const [text, setText] = useState('1')
  const [ignore, setIgnore] = useState(false)
  const { send, busy, error, sent, earlier } = useSend('/commands/request', item.item_key)
  const game = commands.data?.game
  const canIgnore = game?.ignore_missing_supported === true
  const blocked = game ? !!gameWarning(game)?.blocked : false
  const parsed = parseAmount(text, game?.max_request)
  // a retry after a lost answer returns the FIRST attempt, which may not be what the fields say now
  const differs = sent !== null && sent.amount !== parsed.amount
  // Written to the input right here, so the caret can be placed at once. React then finds the value it expects and
  // leaves the caret alone, also after a refused edit, where the state does not change.
  const show = (input: HTMLInputElement, next: { text: string; caret: number }) => {
    input.value = next.text
    input.setSelectionRange(next.caret, next.caret)
    setText(next.text)
  }
  const pasted = useRef('') // browsers don't always put pasted text on the input event
  const draggingOwnText = useRef(false)
  const beforeComposition = useRef(text)
  const onAmount = (e: ChangeEvent<HTMLInputElement>) => {
    const input = e.target
    const { inputType, data, isComposing } = e.nativeEvent as InputEvent
    // Rewriting the value mid-composition loses or doubles characters; it is tidied when the composition ends.
    if (isComposing) return setText(input.value)
    // The recorded text belongs to the paste that set it, and to nothing later. Other insertFrom* types (yank,
    // Safari's composition) record none, so editAmount works it out from the two values.
    let inserted = inputType?.startsWith('insertFrom') ? undefined : (data ?? undefined)
    if (inputType === 'insertFromPaste') {
      inserted = pasted.current || undefined
      pasted.current = ''
    }
    show(input, editAmount(text, input.value, input.selectionStart ?? input.value.length, inputType, inserted))
  }
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        if (parsed.amount !== null && !blocked) void send({ item_key: item.item_key, amount: parsed.amount, ignore_missing: canIgnore && ignore })
      }}
    >
      <h3 className="dlg-title">Request a craft</h3>
      <ItemHead itemKey={item.item_key} label={item.label} kind={item.kind} />
      {sent ? (
        <>
          {differs && <p className="net-note">Your first attempt had already arrived, asking for {sent.amount?.toLocaleString('en-US')}. Nothing new was sent.</p>}
          <Sent command={sent} onClose={onClose} />
        </>
      ) : (
        <>
          <label className="field">
            {item.kind === 'fluid' ? 'Amount (mB)' : 'Amount'}
            <input
              type="text"
              inputMode="numeric"
              autoComplete="off"
              value={text}
              maxLength={MAX_AMOUNT_LENGTH}
              onChange={onAmount}
              onPaste={(e) => (pasted.current = e.clipboardData.getData('text'))}
              onDragStart={() => (draggingOwnText.current = true)}
              onDragEnd={() => (draggingOwnText.current = false)}
              onDrop={(e) => {
                e.preventDefault() // or the browser inserts it where it lands
                // part of the amount dragged within the field must not replace the whole of it
                if (draggingOwnText.current) return
                const input = e.currentTarget
                const next = dropAmount(text, e.dataTransfer.getData('text'))
                input.focus()
                show(input, next)
              }}
              onCompositionStart={() => (beforeComposition.current = text)}
              onCompositionEnd={(e) => {
                const input = e.currentTarget
                show(input, editComposition(beforeComposition.current, input.value, input.selectionStart ?? input.value.length))
              }}
              onBlur={() => setText(normalizeAmount)}
              aria-invalid={parsed.error !== null}
              data-autofocus
            />
          </label>
          {canIgnore && (
            <label className="check">
              <input type="checkbox" checked={ignore} onChange={(e) => setIgnore(e.target.checked)} /> Ignore missing ingredients
            </label>
          )}
          <p className="hint">
            {canIgnore && ignore
              ? 'The game runs this up to about a minute later and starts the craft even if ingredients are missing.'
              : 'The game checks ingredients when it runs the request (up to about a minute later) and refuses it if anything is missing.'}
          </p>
          {earlier && <EarlierNote />}
          <GameNote />
          <p className="dlg-error" role="alert">
            {parsed.error ?? error}
          </p>
          <div className="dlg-actions">
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
            <button type="submit" className="btn primary" disabled={busy || blocked || parsed.amount === null}>
              {busy ? 'Sending…' : 'Request'}
            </button>
          </div>
        </>
      )}
    </form>
  )
}

// ------------------------------------------------------------------ cancel

// Nothing when logged out. Disabled with the reason when this craft can't be cancelled from here.
export function CancelButton({ craft, rows }: { craft: CraftRow; rows: CraftRow[] }) {
  const c = useControl()
  if (!c.loggedIn) return null
  const why = cancelBlock(craft, rows)
  const pending = why === null && cancelPending(craft.cpu_name!, c.commands.data?.commands ?? [])
  const button = (
    <button
      className="btn cancel-btn"
      disabled={why !== null || pending}
      aria-label={`${pending ? 'Cancel sent for' : 'Cancel'} ${plain(craft.output_label)}${craft.cpu_name ? ' on ' + craft.cpu_name : ''}`}
      onClick={() => c.openCancel(craft)}
    >
      {pending ? 'Cancel sent' : 'Cancel'}
    </button>
  )
  return (
    <span className="cancel-wrap">
      <Tip off={why === null} align="end" tip={why}>
        {button}
      </Tip>
    </span>
  )
}

function CancelForm({ craft, onClose }: { craft: CraftRow; onClose: () => void }) {
  const { commands } = useControl()
  const { send, busy, error, sent, earlier } = useSend('/commands/cancel', craft.cpu_name + '|' + craft.item_key)
  const game = commands.data?.game
  const blocked = game ? !!gameWarning(game)?.blocked : false
  return (
    <div>
      <h3 className="dlg-title">Cancel this craft?</h3>
      <ItemHead itemKey={keyOf(craft, craft.output_label)} label={craft.output_label}>
        <span className="sub2">
          {exact(craft.remaining_size, 'item')} left on {craft.cpu_name}
        </span>
      </ItemHead>
      {sent ? (
        <Sent command={sent} onClose={onClose} />
      ) : (
        <>
          <p>
            This stops the whole craft on <b>{craft.cpu_name}</b>.
          </p>
          {earlier && <EarlierNote />}
          <GameNote />
          <p className="dlg-error" role="alert">
            {error}
          </p>
          <div className="dlg-actions">
            <button type="button" className="btn" onClick={onClose} data-autofocus>
              Keep it
            </button>
            <button type="button" className="btn danger" disabled={busy || blocked} onClick={() => void send({ cpu_name: craft.cpu_name, item_key: craft.item_key })}>
              {busy ? 'Sending…' : 'Cancel craft'}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ requests panel

function StateChip({ command }: { command: Command }) {
  return <span className={'state-chip ' + command.state}>{stateText(command)}</span>
}
// The server's (or the game's) own words, as they are. Highlighted when the command failed.
function Message({ command: c }: { command: Command }) {
  const failed = c.state === 'rejected' || c.state === 'expired'
  if (c.message) return <span className={'cmd-msg' + (failed ? ' failed' : '')}>{c.message}</span>
  return awaitingAnswer(c) ? <span className="cmd-msg">sent to the game, no answer yet</span> : null
}

const SHOWN = 3

export function RequestsPanel({ now }: { now: number }) {
  const c = useControl()
  const [all, setAll] = useState(false)
  if (!c.loggedIn) return null
  const { data, error } = c.commands
  const list = data?.commands ?? []
  const warning = data ? gameWarning(data.game) : null
  return (
    <section className="panel requests" aria-labelledby="requests-title">
      <h2 className="ptitle" id="requests-title">
        Requests
      </h2>
      {warning && (
        <p className="net-note" role="status">
          {warning.blocked ? warning.text.replace("this can't be sent", "requests and cancels can't be sent") : warning.text}
        </p>
      )}
      {error && error.status !== 401 && (
        <p className="net-note" role="status">
          <b>Couldn't {data ? 'refresh' : 'load'} requests</b> ({error.status === null ? 'no answer from the server' : error.message}). Retrying.
        </p>
      )}
      {!data && !error && (
        <p className="loading" role="status">
          Loading…
        </p>
      )}
      {data && list.length === 0 && <p className="empty">No requests or cancels in the last 24 hours.</p>}
      {list.length > 0 && (
        <ul className={all ? 'cmd-list expanded' : 'cmd-list'}>
          {(all ? list : list.slice(0, SHOWN)).map((x) => {
            const label = x.label ?? x.item_key ?? 'Unknown item'
            return (
              <li key={x.id} className="cmd-row">
                <Slot itemKey={x.item_key ?? 'label:' + label} label={label} size={0} px={32} noAmount noTip />
                <div className="hl-text">
                  <span className="name" title={plain(label)}>
                    <McText text={label} />
                  </span>
                  <span className="sub2">
                    {x.kind === 'request' ? `Request ${x.amount?.toLocaleString('en-US') ?? ''}${x.ignore_missing ? ', ignoring missing' : ''}` : `Cancel on ${x.cpu_name}`}
                    {' · '}
                    {ago(Math.max(0, now - Date.parse(x.created_at)))}
                  </span>
                  <Message command={x} />
                </div>
                <StateChip command={x} />
              </li>
            )
          })}
        </ul>
      )}
      {list.length > SHOWN && (
        <button className="show-all" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? 'Show fewer' : `Show all ${list.length}`}
          <span className={'chev' + (all ? ' open' : '')} aria-hidden />
        </button>
      )}
    </section>
  )
}
