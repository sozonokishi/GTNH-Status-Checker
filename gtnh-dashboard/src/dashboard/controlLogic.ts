// Pure rules for craft requests and cancels (no DOM, no React), tested in controlLogic.test.ts.
import type { Command, CraftRow, GameInfo } from './types'

// The most a request can carry exactly (2^53-1). The server's limit, which may be lower, is game.max_request.
export const MAX_AMOUNT = 9_007_199_254_740_991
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

// The Amount field shows thousands separators. String work only, never Number, so long input keeps every digit.
export function groupDigits(digits: string): string {
  const head = digits.length % 3 || 3
  let out = digits.slice(0, head)
  for (let i = head; i < digits.length; i += 3) out += ',' + digits.slice(i, i + 3)
  return out
}

const SEPARATORS = /[, _]/g
const stripZeros = (digits: string) => digits.replace(/^0+(?=\d)/, '') // a lone "0" stays, for the "at least 1" message
const SUFFIX_ZEROS = { k: 3, m: 6, g: 9, t: 12, p: 15 }
const MAX_DIGITS = 20 // no edit may make the number longer, so a stray "999999G" or a huge paste can't fill the field
export const MAX_AMOUNT_LENGTH = 32 // MAX_DIGITS, its commas, and room for a '.' or a suffix
// Commas only as thousands separators, before any '.': "2,5" is a European decimal, not 25.
const GROUPED = /^\d{1,3}(,\d{3})*(\.\d*)?[kmgtp]?$/i
const commasOk = (text: string) => !text.includes(',') || GROUPED.test(text)

// "2.5M" -> "2500000" (separators already removed). Null: not one number with one suffix at the end, not a whole
// number, or too long. String work only: no rounding.
function expandSuffix(text: string): string | null {
  const m = /^(\d*)(?:\.(\d*))?([kmgtp])$/i.exec(text)
  if (!m) return null
  const [, whole, decimals = '', suffix] = m
  const zeros = SUFFIX_ZEROS[suffix.toLowerCase() as keyof typeof SUFFIX_ZEROS]
  const fraction = decimals.replace(/0+$/, '')
  if (whole + decimals === '' || fraction.length > zeros) return null
  const digits = stripZeros(whole + fraction.padEnd(zeros, '0'))
  return digits.length > MAX_DIGITS ? null : digits
}

// What an edit put in: whatever sits before the caret that `prev` didn't already have there. '' for a deletion.
function insertedText(prev: string, next: string, caret: number): string {
  const end = Math.min(caret, prev.length - (next.length - caret))
  let start = 0
  while (start < end && prev[start] === next[start]) start += 1
  return next.slice(start, caret)
}

// One edit of the Amount field. `prev`: the text shown before it; `next`, `caret`, `inputType`: what the browser now
// reports; `inserted`: the typed or pasted text, where the browser tells it. Returns the text to show and the caret.
export function editAmount(prev: string, next: string, caret: number, inputType?: string, inserted?: string): { text: string; caret: number } {
  // A refused edit: the caret goes back to where it started from (the end of the selection, if one was replaced).
  const refused = { text: prev, caret: Math.min(prev.length, Math.max(0, prev.length - (next.length - caret))) }
  // Anything else is refused, not stripped: stripping the '-' of a pasted "-5" would ask for 5.
  if (next.length > MAX_AMOUNT_LENGTH || /[^0-9, _.kmgtp]/i.test(next)) return refused
  // Separators are added here, so a typed comma is meant as something else, and a pasted one must be a separator.
  if (inputType === undefined || inputType.startsWith('insert')) {
    const added = (inserted ?? insertedText(prev, next, caret)).replace(/[\s_]/g, '')
    if (added.includes(',') && (inputType === 'insertText' || !GROUPED.test(added))) return refused
  }

  let raw = next
  let at = caret
  // Backspace or Delete that removed only a comma would seem to do nothing: take the digit beside it too.
  if (prev[at] === ',' && raw === prev.slice(0, at) + prev.slice(at + 1)) {
    if (inputType === 'deleteContentBackward') {
      raw = raw.slice(0, at - 1) + raw.slice(at)
      at -= 1
    } else if (inputType === 'deleteContentForward') raw = raw.slice(0, at) + raw.slice(at + 1)
  }
  const compact = raw.replace(SEPARATORS, '')
  if (/[kmgtp]/i.test(compact)) {
    // The whole value too: replacing "2,500" with "2,5M" looks like only an "M" went in when the text isn't known.
    const digits = commasOk(raw.replace(/[ _]/g, '')) ? expandSuffix(compact) : null
    if (digits === null) return refused
    const text = groupDigits(digits)
    return { text, caret: text.length }
  }
  const [whole, decimals, ...more] = compact.split('.')
  if (more.length > 0 || whole.length + (decimals?.length ?? 0) > MAX_DIGITS) return refused
  // Leading zeros stay after a delete: removing the 5 of 5,000 to type a 6 must not lose the zeros. An insert that
  // leaves only zeros keeps them too, as does a decimal waiting for its suffix.
  const kept = decimals !== undefined || inputType?.startsWith('delete') || /^0*$/.test(whole) ? whole : stripZeros(whole)
  const text = groupDigits(kept) + (decimals === undefined ? '' : '.' + decimals)
  // the caret keeps the same number of digits (and the '.') to its left
  let left = Math.max(0, raw.slice(0, at).replace(SEPARATORS, '').length - (whole.length - kept.length))
  let pos = 0
  while (left > 0) if (text[pos++] !== ',') left -= 1
  return { text, caret: pos }
}

// Text dropped on the field replaces the whole value, wherever in it it lands: a paste over everything. Text with
// nothing in it (a dragged file) changes nothing.
export function dropAmount(prev: string, dropped: string) {
  const text = dropped.trim() // the browser strips a paste's line break; here that is up to us
  return text ? editAmount(prev, text, text.length, 'insertFromDrop', text) : { text: prev, caret: prev.length }
}

// The end of an IME composition (some phone keyboards compose even digits), as one edit of the text from before it.
export function editComposition(before: string, value: string, caret: number) {
  const removed = value.length < before.length && insertedText(before, value, caret) === ''
  return editAmount(before, value, caret, removed ? 'deleteContentBackward' : 'insertCompositionText')
}

// On leaving the field: no leading zeros, grouped. Anything that isn't a whole number stays as typed, with its error.
export function normalizeAmount(text: string): string {
  const digits = text.replace(SEPARATORS, '')
  return commasOk(text) && /^\d+$/.test(digits) ? groupDigits(stripZeros(digits)) : text
}

// `max`: game.max_request as it came from the server. Anything but a whole number of at least 1 falls back to MAX_AMOUNT.
export function parseAmount(text: string, max?: number | null): { amount: number; error: null } | { amount: null; error: string } {
  const limit = typeof max === 'number' && Number.isSafeInteger(max) && max >= 1 ? max : MAX_AMOUNT
  const shown = text.trim()
  const t = commasOk(shown) ? shown.replaceAll(',', '') : shown // a misplaced comma stays, and fails below
  if (t === '') return { amount: null, error: 'Enter an amount.' }
  if (/^[0-9]*\.[0-9]*$/.test(t)) return { amount: null, error: 'Add k, M, G, T or P after a decimal (2.5M), or use a whole number.' }
  if (!/^[0-9]+$/.test(t)) return { amount: null, error: 'Digits only: a whole number of at least 1.' }
  // compared as BigInt: Number() would round 9,007,199,254,740,993 down past the check
  const n = BigInt(t)
  if (n < 1) return { amount: null, error: 'The amount must be at least 1.' }
  if (n > BigInt(limit)) return { amount: null, error: `The most that can be asked for is ${limit.toLocaleString('en-US')}.` }
  return { amount: Number(n), error: null }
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
