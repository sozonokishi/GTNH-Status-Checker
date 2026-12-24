// Pure rules for craft requests and cancels (no DOM, no React), tested in controlLogic.test.ts.
import type { Command, CraftRow, GameInfo } from './types'

export const MAX_AMOUNT = 2_147_483_647 // the server's ceiling; it may set a lower one and says so when refusing
export const OFFLINE_AFTER_S = 3 * 60
export const FAST_POLL_MS = 10_000
export const SLOW_POLL_MS = 60_000

// GET /commands: often while the game still owes a first answer, otherwise rarely. 'running' can go on for hours, and a
// timed-out 'rejected' that the game answers late shows up at the slow interval. No state is treated as final here:
// the page always shows what the server last said.
export const commandsPollMs = (commands: Command[]) => (commands.some((c) => c.state === 'queued' || c.state === 'starting') ? FAST_POLL_MS : SLOW_POLL_MS)

// 'queued' with sent_at: the game has the command and hasn't said anything yet (the 10 min expiry no longer applies).
export const awaitingAnswer = (c: Command) => c.state === 'queued' && c.sent_at !== null

// Why this craft can't be cancelled, or null when it can. `rows`: every craft in the latest report.
// (The server also refuses a name shared with an idle CPU, which the page can't see.)
export function cancelBlock(craft: CraftRow, rows: CraftRow[]): string | null {
  if (!craft.cpu_name) return 'Name this CPU in-game to cancel it'
  if (rows.filter((r) => r.cpu_name === craft.cpu_name).length > 1) return `More than one CPU is called ${craft.cpu_name}. Give each its own name in-game to cancel`
  if (!craft.item_key) return 'This craft has no item key yet, so it can’t be cancelled from here'
  return null
}

// A cancel for this CPU that the game has not answered yet.
export const cancelPending = (cpu: string, commands: Command[]) => commands.some((c) => c.kind === 'cancel' && c.cpu_name === cpu && (c.state === 'queued' || c.state === 'starting'))

// client_request_ids of commands sent without a definitive answer, by what was asked for. Closing a dialog and opening
// it again must reuse the id: the server then returns the first command instead of creating a second one.
const unanswered = new Map<string, string>()
export const unansweredId = (key: string) => unanswered.get(key) ?? null
export const sending = (key: string, id: string) => void unanswered.set(key, id)
// `status` of the answer (null: none came). Success and a 4xx say for certain whether a command exists, because the
// server looks the id up before anything else. A 5xx or a timeout does not, and a 401/408/429 never got that far.
export function answered(key: string, id: string, status: number | null) {
  const definitive = status !== null && status < 500 && ![401, 408, 429].includes(status)
  if (definitive && unanswered.get(key) === id) unanswered.delete(key)
}

export function parseAmount(text: string): { amount: number; error: null } | { amount: null; error: string } {
  const t = text.trim()
  if (t === '') return { amount: null, error: 'Enter an amount.' }
  if (!/^[0-9]+$/.test(t)) return { amount: null, error: 'Digits only: a whole number of at least 1.' }
  const n = Number(t)
  if (n < 1) return { amount: null, error: 'The amount must be at least 1.' }
  if (n > MAX_AMOUNT) return { amount: null, error: `The most that can be asked for is ${MAX_AMOUNT.toLocaleString('en-US')}.` }
  return { amount: n, error: null }
}

// What to say before sending a command. `blocked`: the server would refuse it.
export function gameWarning(game: GameInfo): { text: string; blocked: boolean } | null {
  const age = game.last_post_age_s
  const quiet = age === null ? 'The game has never reported.' : age >= OFFLINE_AFTER_S ? `The game hasn't reported for ${Math.floor(age / 60)} min.` : null
  if (!game.commands_supported)
    return { text: `${quiet ? quiet + ' ' : ''}The in-game script has not said it can run commands (not updated, or not running), so this can't be sent.`, blocked: true }
  return quiet ? { text: `${quiet} A command the game doesn't pick up within 10 min expires.`, blocked: false } : null
}

export const stateText = (c: Command) => (c.state === 'running' && c.cpu_name ? `running on ${c.cpu_name}` : c.state)
