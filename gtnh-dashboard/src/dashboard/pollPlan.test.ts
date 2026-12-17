import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pollPlan } from './pollPlan.ts'

const base = { idle: false, hidden: false, everyMs: 30_000, idleEveryMs: null }

test('active: runs at its own interval', () => {
  assert.deepEqual(pollPlan(base), { run: true, intervalMs: 30_000 })
})
test('hidden: does not run', () => {
  assert.equal(pollPlan({ ...base, hidden: true }).run, false)
})
test('idle with no idle interval: paused', () => {
  assert.deepEqual(pollPlan({ ...base, idle: true }), { run: false, intervalMs: null })
})
test('idle with an idle interval: a different idle interval', () => {
  assert.deepEqual(pollPlan({ ...base, idle: true, idleEveryMs: 120_000 }), { run: true, intervalMs: 120_000 })
})
test('idle with idleEveryMs equal to everyMs: keeps polling at its normal interval (alarm feeds)', () => {
  assert.deepEqual(pollPlan({ ...base, idle: true, idleEveryMs: 30_000 }), { run: true, intervalMs: 30_000 })
})
test('idle and hidden: does not run even with an idle interval', () => {
  assert.equal(pollPlan({ ...base, idle: true, hidden: true, idleEveryMs: 120_000 }).run, false)
})
test('one-shot requests are not idle-paused', () => {
  assert.deepEqual(pollPlan({ ...base, everyMs: null, idle: true }), { run: true, intervalMs: null })
})
