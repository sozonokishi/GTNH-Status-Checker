// Typed access to the backend and the small polling hooks built on it. Everything public is read-only; the only writes are
// the logged-in ones in control.tsx.
import { useEffect, useRef, useState } from 'react'
import type { CraftDetailResponse } from './types'
import { idle, useIdle } from './idle'
import { pollPlan } from './pollPlan'

export const API_BASE: string = (import.meta.env.VITE_API_BASE || 'https://gtnh-status-checker.onrender.com').replace(/\/+$/, '')

// Render's free tier can take close to a minute to wake up, so allow that long before giving up.
const TIMEOUT_MS = 60_000
const RETRY_MS = 15_000 // after a failed poll
const DEDUPE_MS = 10_000 // a craft detail fetched this recently is not fetched again by a tick refresh

export class ApiError extends Error {
  status: number | null // null: the request never got an answer (offline, timeout, CORS, DNS)
  retryAfter: number | null // seconds, on a 429 from /login
  constructor(status: number | null, message: string, retryAfter: number | null = null) {
    super(message)
    this.status = status
    this.retryAfter = retryAfter
  }
}

async function request<T>(path: string, body: unknown, signal?: AbortSignal, token?: string): Promise<T> {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS)
  const onAbort = () => ctrl.abort()
  signal?.addEventListener('abort', onAbort)
  try {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (token) headers.Authorization = `Bearer ${token}`
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    const init: RequestInit = { signal: ctrl.signal, headers, ...(body !== undefined ? { method: 'POST', body: JSON.stringify(body) } : {}) }
    const r = await fetch(API_BASE + path, init)
    if (!r.ok) {
      let msg = `HTTP ${r.status}`
      let retryAfter: number | null = null
      try {
        const body = await r.json()
        if (typeof body?.message === 'string') msg = body.message
        if (typeof body?.retry_after === 'number') retryAfter = body.retry_after
      } catch {
        // not JSON (e.g. a gateway error page): keep the status text
      }
      throw new ApiError(r.status, msg, retryAfter)
    }
    return (await r.json()) as T
  } catch (e) {
    if (e instanceof ApiError) throw e
    if (signal?.aborted) throw e // cancelled by us, not a failure
    throw new ApiError(null, 'No answer from the server')
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', onAbort)
  }
}

export const getJson = <T,>(path: string, signal?: AbortSignal) => request<T>(path, undefined, signal)
// Only for read-only queries whose input is too big for a URL (POST /inventory/query). It changes nothing on the server.
export const postJson = <T,>(path: string, body: unknown, signal?: AbortSignal) => request<T>(path, body, signal)
// With the control login's bearer token: GET when `body` is undefined, else POST. The browser's own cache does the
// ETag / 304 revalidation (the server marks these answers no-cache).
export const authJson = <T,>(path: string, token: string, body?: unknown, signal?: AbortSignal) => request<T>(path, body, signal, token)

// ---- hooks

export interface Poll<T> {
  stale: boolean // `data` is from an earlier path: nothing has succeeded yet for the current one
  data: T | null // last good answer for the last path that succeeded; kept while a refetch is running or failing
  error: ApiError | null // set when the latest attempt failed; cleared by the next success
  loading: boolean // no answer yet for the current path
  at: number | null // when `data` arrived
}

interface PollState<T> {
  data: T | null
  error: ApiError | null
  at: number | null
  donePath: string | null // the path of the latest finished attempt (success or failure)
  okPath: string | null // the path `data` belongs to
}

// Fetches `path` now, then every `everyMs` (null: once). Pauses while the tab is hidden. While the user is idle
// (see idle.ts) it polls every `idleEveryMs` instead, or pauses if that is null; any input refetches once.
// A one-shot request is never idle-paused. `path` null: does nothing. The last good data stays put when a refetch fails.
export function usePoll<T>(path: string | null, everyMs: number | null, idleEveryMs: number | null = null): Poll<T> {
  return usePollWith<T>(path, (signal) => getJson<T>(path!, signal), everyMs, idleEveryMs)
}

// Same, for any request: `id` says "this is the same request" (a new id fetches again and marks the old data
// stale), `fetcher` makes it. Only `id` is compared; the newest fetcher is the one used.
export function usePollWith<T>(id: string | null, fetcher: (signal: AbortSignal) => Promise<T>, everyMs: number | null, idleEveryMs: number | null = null): Poll<T> {
  const path = id
  const fetchRef = useRef(fetcher)
  useEffect(() => {
    fetchRef.current = fetcher
  })
  const [s, setS] = useState<PollState<T>>({ data: null, error: null, at: null, donePath: null, okPath: null })
  useEffect(() => {
    if (path == null) return
    let alive = true
    let inflight = false
    let retry: number | undefined
    const ctrl = new AbortController()
    const plan = () => pollPlan({ idle: idle.getState().paused, hidden: document.visibilityState === 'hidden', everyMs, idleEveryMs })
    const run = async () => {
      if (inflight || !plan().run) return
      clearTimeout(retry)
      inflight = true
      try {
        const data = await fetchRef.current(ctrl.signal)
        if (alive) setS({ data, error: null, at: Date.now(), donePath: path, okPath: path })
      } catch (e) {
        if (alive) {
          setS((p) => ({ ...p, error: e instanceof ApiError ? e : new ApiError(null, 'Request failed'), donePath: path }))
          // a polled feed retries sooner than its normal interval after a failure
          const every = plan().intervalMs
          if (every) retry = window.setTimeout(run, Math.min(every, RETRY_MS))
        }
      } finally {
        inflight = false
      }
    }
    void run()
    let timer: ReturnType<typeof setInterval> | undefined
    const setTimer = () => {
      clearInterval(timer)
      const every = plan().intervalMs
      timer = every ? setInterval(run, every) : undefined
    }
    setTimer()
    const onVisible = () => {
      if (document.visibilityState === 'visible') void run()
    }
    // a one-shot request (everyMs null) has nothing to refresh when the tab comes back
    if (everyMs) document.addEventListener('visibilitychange', onVisible)
    // idle on/off: switch to the idle (or normal) interval; on resume also refetch once (the store notifies once per
    // change, not once per input event)
    const offIdle = everyMs
      ? idle.subscribe(() => {
          setTimer()
          if (!idle.getState().paused) void run()
        })
      : undefined
    return () => {
      alive = false
      ctrl.abort()
      clearInterval(timer)
      clearTimeout(retry)
      document.removeEventListener('visibilitychange', onVisible)
      offIdle?.()
    }
  }, [path, everyMs, idleEveryMs])
  const current = s.donePath === path
  return {
    data: s.data,
    error: current ? s.error : null, // an error belongs to the path it happened on
    loading: path != null && !current,
    stale: path != null && s.data !== null && s.okPath !== path,
    at: s.at,
  }
}

// Details of the crafts in `ids`: fetched when the id list changes and again whenever `tick` changes
// (pass the craft feed's updated_at, so details refresh with each craft post). A craft whose detail
// can't be had (deleted, server down) is listed in `failed`; its earlier detail, if any, is kept.
export function useCraftDetails(ids: number[], tick: string | null) {
  const [details, setDetails] = useState<Record<number, CraftDetailResponse>>({})
  const [failed, setFailed] = useState<Record<number, true>>({})
  const have = useRef<Set<number>>(new Set()) // ids with a detail in hand
  const lastTick = useRef<string | null | undefined>(undefined)
  const key = ids.join(',')
  const fetchedAt = useRef<Map<number, number>>(new Map()) // when each id's detail last arrived
  const wasPaused = useRef(false)
  const { paused } = useIdle() // while idle nothing is fetched; resuming refreshes every listed id
  useEffect(() => {
    const resumed = wasPaused.current && !paused
    wasPaused.current = paused
    if (paused) return
    const list = key === '' ? [] : key.split(',').map(Number)
    // A new id list fetches only the ids not held yet; a new craft post (tick) refreshes all of them.
    have.current = new Set([...have.current].filter((id) => list.includes(id)))
    const tickChanged = lastTick.current !== tick
    lastTick.current = tick
    // A resume refreshes everything. The craft post that usually follows it right away (new tick) must not fetch the
    // same ids again: ids that arrived in the last DEDUPE_MS are skipped for a tick refresh.
    const recent = (id: number) => Date.now() - (fetchedAt.current.get(id) ?? 0) < DEDUPE_MS
    const queue = resumed ? [...list] : tickChanged ? list.filter((id) => !have.current.has(id) || !recent(id)) : list.filter((id) => !have.current.has(id))
    if (queue.length === 0) return
    let alive = true
    const ctrl = new AbortController()
    const worker = async () => {
      for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
        if (document.visibilityState === 'hidden') return
        try {
          const d = await getJson<CraftDetailResponse>(`/api/crafts/${id}`, ctrl.signal)
          if (!alive) return
          have.current.add(id)
          fetchedAt.current.set(id, Date.now())
          // keep only the ids still listed (plus this one), so the cache doesn't grow all session
          setDetails((p) => Object.fromEntries([...Object.entries(p).filter(([k]) => list.includes(Number(k))), [id, d]]))
          setFailed((p) => {
            if (!p[id]) return p
            const { [id]: _, ...rest } = p
            return rest
          })
        } catch {
          if (!alive) return
          setFailed((p) => ({ ...p, [id]: true }))
        }
      }
    }
    // a few at a time, so "show all" on a long list doesn't open dozens of connections at once
    for (let i = 0; i < Math.min(4, queue.length); i++) void worker()
    return () => {
      alive = false
      ctrl.abort()
    }
  }, [key, tick, paused])
  // Anything no longer listed is dropped from what the caller sees.
  const listed = new Set(ids)
  return {
    details: Object.fromEntries(Object.entries(details).filter(([k]) => listed.has(Number(k)))) as Record<number, CraftDetailResponse>,
    failed,
  }
}

// A value that follows `value` after it has stopped changing for `ms` (for the search box).
export function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const id = setTimeout(() => setV(value), ms)
    return () => clearTimeout(id)
  }, [value, ms])
  return v
}
