import { test } from 'node:test'
import assert from 'node:assert/strict'
import { answered, sending, unansweredId, awaitingAnswer, cancelBlock, cancelPending, commandsPollMs, gameWarning, MAX_AMOUNT, parseAmount, stateText } from './controlLogic.ts'
import type { Command, CraftRow } from './types'

const cmd = (p: Partial<Command>) => ({ kind: 'request', state: 'ended', cpu_name: null, ...p }) as Command
const row = (cpu_name: string | null | undefined, item_key: string | null = 'a:0') => ({ cpu_name, item_key }) as CraftRow

test('poll: fast only while a command is queued or starting', () => {
  assert.equal(commandsPollMs([]), 60_000)
  for (const state of ['running', 'ended', 'rejected', 'expired'] as const) assert.equal(commandsPollMs([cmd({ state })]), 60_000, state)
  for (const state of ['queued', 'starting'] as const) assert.equal(commandsPollMs([cmd({}), cmd({ state })]), 10_000, state)
})
test('awaiting an answer: queued and already sent', () => {
  assert.equal(awaitingAnswer(cmd({ state: 'queued', sent_at: '2026-12-24T00:00:00Z' })), true)
  assert.equal(awaitingAnswer(cmd({ state: 'queued', sent_at: null })), false)
  assert.equal(awaitingAnswer(cmd({ state: 'starting', sent_at: '2026-12-24T00:00:00Z' })), false)
})
test('cancel: needs a name', () => {
  for (const name of [null, undefined, '']) assert.match(cancelBlock(row(name), [row(name)])!, /Name this CPU/)
})
test('cancel: a name on two current crafts is refused, a unique one is not', () => {
  const rows = [row('CPU-1'), row('CPU-1'), row('CPU-2'), row(null)]
  assert.match(cancelBlock(rows[0], rows)!, /More than one/)
  assert.equal(cancelBlock(rows[2], rows), null)
})
test('cancel: no item key', () => {
  assert.ok(cancelBlock(row('CPU-1', null), [row('CPU-1', null)]))
})
test('cancel pending: only an unanswered cancel for that CPU', () => {
  assert.equal(cancelPending('CPU-1', [cmd({ kind: 'cancel', state: 'queued', cpu_name: 'CPU-1' })]), true)
  assert.equal(cancelPending('CPU-1', [cmd({ kind: 'cancel', state: 'rejected', cpu_name: 'CPU-1' })]), false)
  assert.equal(cancelPending('CPU-1', [cmd({ state: 'starting', cpu_name: 'CPU-1' })]), false)
})
test('amount', () => {
  assert.equal(parseAmount(' 64 ').amount, 64)
  assert.equal(parseAmount(String(MAX_AMOUNT)).amount, MAX_AMOUNT)
  for (const bad of ['', '0', '-1', '1.5', '1e3', '1,000', 'abc', String(MAX_AMOUNT + 1)]) assert.equal(parseAmount(bad).amount, null, bad)
})
test('game warning', () => {
  const game = { last_post_age_s: 60, commands_supported: true, ignore_missing_supported: false }
  assert.equal(gameWarning(game), null)
  assert.equal(gameWarning({ ...game, last_post_age_s: 180 })!.blocked, false)
  assert.match(gameWarning({ ...game, last_post_age_s: 600 })!.text, /10 min/)
  assert.equal(gameWarning({ ...game, commands_supported: false })!.blocked, true)
})
test('state text', () => {
  assert.equal(stateText(cmd({ state: 'running', cpu_name: 'CPU-9' })), 'running on CPU-9')
  assert.equal(stateText(cmd({ state: 'queued', cpu_name: 'CPU-9' })), 'queued')
})
test('client_request_id is kept until a definitive answer', () => {
  assert.equal(unansweredId('k'), null)
  for (const status of [null, 500, 502, 503, 401, 408, 429]) {
    sending('k', 'id-1')
    answered('k', 'id-1', status)
    assert.equal(unansweredId('k'), 'id-1', String(status))
  }
  for (const status of [200, 400, 409]) {
    sending('k', 'id-1')
    answered('k', 'id-1', status)
    assert.equal(unansweredId('k'), null, String(status))
  }
  sending('k', 'id-2')
  answered('k', 'id-1', 200) // a late answer for another id leaves this one
  assert.equal(unansweredId('k'), 'id-2')
  assert.equal(unansweredId('other'), null)
})
