// Control login (one shared key traded for a token) and the command API. The key is never stored or logged; only the
// token is kept, in localStorage (in memory if the browser refuses). Logged out, nothing here makes a request.
import { createContext, useContext, useSyncExternalStore } from 'react'
import { postJson } from './api'
import type { CommandsResponse, CraftRow, ItemRef } from './types'
import type { Poll } from './api'

export const TOKEN_KEY = 'gtnh.control.v1'

interface Session {
  token: string | null
  n: number // changes with every login/logout, so polls restart without the token appearing in their id
}

const read = (): string | null => {
  try {
    return window.localStorage.getItem(TOKEN_KEY) || null
  } catch {
    return null
  }
}

let session: Session = { token: read(), n: 0 }
const subs = new Set<() => void>()
function set(token: string | null, persist: boolean) {
  if (persist) {
    try {
      if (token) window.localStorage.setItem(TOKEN_KEY, token)
      else window.localStorage.removeItem(TOKEN_KEY)
    } catch {
      // kept in memory until the tab closes
    }
  }
  if (token === session.token) return
  session = { token, n: session.n + 1 }
  subs.forEach((f) => f())
}
// logged in or out in another tab
window.addEventListener('storage', (e) => {
  if (e.key === null || e.key === TOKEN_KEY) set(read(), false)
})

export async function login(key: string): Promise<void> {
  const r = await postJson<{ token: string }>('/login', { key })
  set(r.token, true)
}
export const logout = () => set(null, true)

const subscribe = (f: () => void) => {
  subs.add(f)
  return () => void subs.delete(f)
}
export const useSession = () => useSyncExternalStore(subscribe, () => session)

// A UUID for client_request_id. crypto.randomUUID needs https or localhost; getRandomValues does not.
export function newId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('')
}

export interface Control {
  loggedIn: boolean
  token: string | null
  commands: Poll<CommandsResponse> // only meaningful while logged in
  openLogin: () => void
  openRequest: (item: ItemRef) => void
  openCancel: (craft: CraftRow) => void
  refresh: () => void // fetch /commands now (after sending a command)
  expired: (token: string) => void // the server answered 401 to this token
}

export const ControlContext = createContext<Control | null>(null)
export function useControl(): Control {
  const c = useContext(ControlContext)
  if (!c) throw new Error('No ControlContext')
  return c
}
