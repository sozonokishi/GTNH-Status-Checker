// Run with `npm test` (node's built-in runner; no extra dependency).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createIdleStore, isRealMove } from './idle.ts'
import { matchedKeys } from './matchedKeys.ts'

const MIN = 60_000

// A fake clock whose timers fire when advance() passes them.
function fake() {
  let t = 1_000_000
  let timers: { at: number; fn: () => void; id: number }[] = []
  let n = 0
  return {
    deps: {
      now: () => t,
      setTimeout: (fn: () => void, ms: number) => {
        const id = ++n
        timers.push({ at: t + ms, fn, id })
        return id
      },
      clearTimeout: (h: unknown) => void (timers = timers.filter((x) => x.id !== h)),
    },
    advance(ms: number) {
      const end = t + ms
      for (;;) {
        const next = timers.filter((x) => x.at <= end).sort((a, b) => a.at - b.at)[0]
        if (!next) break
        timers = timers.filter((x) => x !== next)
        t = next.at
        next.fn()
      }
      t = end
    },
  }
}

test('pauses after the timeout with no input, not before', () => {
  const f = fake()
  const s = createIdleStore(10 * MIN, f.deps)
  s.start()
  f.advance(10 * MIN - 1)
  assert.equal(s.getState().paused, false)
  f.advance(1)
  assert.equal(s.getState().paused, true)
})

test('input keeps it alive: the clock restarts from the last input', () => {
  const f = fake()
  const s = createIdleStore(10 * MIN, f.deps)
  s.start()
  f.advance(9 * MIN)
  s.activity()
  f.advance(9 * MIN)
  assert.equal(s.getState().paused, false)
  f.advance(1 * MIN)
  assert.equal(s.getState().paused, true)
})

test('a burst of input events is throttled and does not notify', () => {
  const f = fake()
  const s = createIdleStore(10 * MIN, f.deps)
  s.start()
  let calls = 0
  s.subscribe(() => calls++)
  for (let i = 0; i < 1000; i++) {
    s.activity()
    f.advance(1)
  }
  assert.equal(calls, 0)
})

test('input while paused resumes once; a storm of events notifies once', () => {
  const f = fake()
  const s = createIdleStore(10 * MIN, f.deps)
  s.start()
  f.advance(11 * MIN)
  assert.equal(s.getState().paused, true)
  let calls = 0
  s.subscribe(() => calls++)
  for (let i = 0; i < 50; i++) s.activity() // mousemove storm
  assert.equal(calls, 1)
  assert.equal(s.getState().paused, false)
})

test('it can pause again after a resume', () => {
  const f = fake()
  const s = createIdleStore(10 * MIN, f.deps)
  s.start()
  f.advance(11 * MIN)
  s.activity()
  f.advance(9 * MIN)
  assert.equal(s.getState().paused, false)
  f.advance(1 * MIN + 1)
  assert.equal(s.getState().paused, true)
})

test('isRealMove: ignores synthetic moves (same position or zero movement), accepts real ones', () => {
  assert.equal(isRealMove({ screenX: 10, screenY: 10, movementX: 3, movementY: 0 }, null), true)
  assert.equal(isRealMove({ screenX: 10, screenY: 10, movementX: 3, movementY: 0 }, { x: 10, y: 10 }), false) // same spot
  assert.equal(isRealMove({ screenX: 11, screenY: 10, movementX: 0, movementY: 0 }, { x: 10, y: 10 }), false) // no movement
  assert.equal(isRealMove({ screenX: 11, screenY: 10 }, { x: 10, y: 10 }), true) // no movement fields: position decides
})

test('matchedKeys: new server (matched_keys, no items), unioned across chunks', () => {
  const s = matchedKeys([{ matched_keys: ['a', 'b'] }, { matched_keys: ['b', 'c'] }])
  assert.deepEqual([...s].sort(), ['a', 'b', 'c'])
})

test('matchedKeys: old server (items only) counts distinct item_keys, not rows', () => {
  const row = (k: string) => ({ item_key: k })
  const s = matchedKeys([{ items: [row('a'), row('a'), row('b')] }, { items: [row('b'), row('c')] }])
  assert.equal(s.size, 3)
})

test('matchedKeys: mixed servers and empty answers', () => {
  assert.equal(matchedKeys([{ matched_keys: [] , items: [] }, { items: [{ item_key: 'x' }] }]).size, 1)
  assert.equal(matchedKeys([]).size, 0)
})
