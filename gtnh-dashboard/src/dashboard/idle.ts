// "Is anyone here?": after IDLE_MS without input the dashboard goes into idle mode to save bandwidth: the heavy
// feeds pause, while the alarm feeds (/summary, /get-crafts) keep their normal interval (see pollPlan.ts).
// The next input resumes everything with one refetch. One shared store; usePollWith, useCraftDetails and the banner read it.
// The core is DOM-free (clock and timers are injected) so it can be unit-tested with `npm test`.
import { useSyncExternalStore } from 'react'

export const IDLE_MS = 10 * 60_000 // the one knob: no input for this long puts the dashboard in idle mode
const THROTTLE_MS = 1_000 // input is noted at most this often, so a stream of mousemoves costs almost nothing

export const ACTIVITY_EVENTS = ['mousemove', 'mousedown', 'keydown', 'wheel', 'touchstart', 'scroll'] as const

export interface IdleState {
  paused: boolean // idle: no input for IDLE_MS
}

export interface IdleDeps {
  now(): number
  setTimeout(fn: () => void, ms: number): unknown
  clearTimeout(handle: unknown): void
}

const realDeps: IdleDeps = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
}

export function createIdleStore(timeoutMs: number = IDLE_MS, deps: IdleDeps = realDeps) {
  let state: IdleState = { paused: false }
  let last = deps.now() // last input we counted
  let timer: unknown
  const subs = new Set<() => void>()

  const set = (next: IdleState) => {
    state = next // a new object only on change, as useSyncExternalStore needs
    for (const f of [...subs]) f()
  }
  // One timer, never reset per event: when it fires it checks how long ago the last input was and re-arms for the rest.
  const arm = (ms: number) => {
    deps.clearTimeout(timer)
    timer = deps.setTimeout(check, ms)
  }
  const check = () => {
    timer = undefined
    const left = last + timeoutMs - deps.now()
    if (left > 0) arm(left)
    else if (!state.paused) set({ ...state, paused: true })
  }

  return {
    getState: (): IdleState => state,
    subscribe(f: () => void) {
      subs.add(f)
      return () => void subs.delete(f)
    },
    // Called for every input event. Cheap: a clock read and a compare, unless it is the one that ends a pause.
    activity() {
      const t = deps.now()
      if (state.paused) {
        last = t
        set({ paused: false })
        arm(timeoutMs)
        return
      }
      if (t - last < THROTTLE_MS) return
      last = t
    },
    // Begin counting from now (also after stop()).
    start() {
      last = deps.now()
      if (state.paused) state = { ...state, paused: false }
      arm(timeoutMs)
    },
    stop() {
      deps.clearTimeout(timer)
      timer = undefined
    },
    subscriberCount: () => subs.size,
  }
}

export type IdleStore = ReturnType<typeof createIdleStore>

// Attaches the (passive, capturing, so scrolling inner panels counts) listeners; returns the detach function.
// A mousemove that is not the user: browsers fire one when content shifts under a still cursor (it has no movement and
// the same screen position). `last` is updated here.
export function isRealMove(e: { screenX: number; screenY: number; movementX?: number; movementY?: number }, last: { x: number; y: number } | null): boolean {
  const same = last !== null && last.x === e.screenX && last.y === e.screenY
  const still = e.movementX === 0 && e.movementY === 0
  return !(same || still)
}

export function attachActivity(target: Document, store: IdleStore): () => void {
  const on = () => store.activity()
  let last: { x: number; y: number } | null = null
  const onMove = (e: Event) => {
    const m = e as MouseEvent
    const real = isRealMove(m, last)
    last = { x: m.screenX, y: m.screenY }
    if (real) store.activity()
  }
  const onVisible = () => {
    if (target.visibilityState === 'visible') store.activity() // bringing the tab to the front is the user being here
  }
  for (const e of ACTIVITY_EVENTS) target.addEventListener(e, e === 'mousemove' ? onMove : on, { passive: true, capture: true })
  target.addEventListener('visibilitychange', onVisible)
  return () => {
    for (const e of ACTIVITY_EVENTS) target.removeEventListener(e, e === 'mousemove' ? onMove : on, { capture: true })
    target.removeEventListener('visibilitychange', onVisible)
  }
}

// The app-wide store. Listeners and the timer exist only while something is subscribed.
const store = createIdleStore()
let detach: (() => void) | null = null
export const idle = {
  getState: store.getState,
  subscribe(f: () => void) {
    const off = store.subscribe(f)
    if (!detach) {
      detach = attachActivity(document, store)
      store.start()
    }
    return () => {
      off()
      if (store.subscriberCount() === 0 && detach) {
        detach()
        detach = null
        store.stop()
      }
    }
  },
}

export function useIdle(): IdleState {
  return useSyncExternalStore(idle.subscribe, idle.getState)
}
