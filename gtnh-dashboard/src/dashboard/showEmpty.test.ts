// Run with `npm test`.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readShowEmpty, SHOW_EMPTY_KEY, writeShowEmpty } from './showEmpty.ts'

const setStorage = (localStorage: unknown) => void Object.assign(globalThis, { window: { localStorage } })

function memory(initial?: string) {
  const data = new Map<string, string>(initial === undefined ? [] : [[SHOW_EMPTY_KEY, initial]])
  setStorage({ getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v) })
}

test('out-of-stock box is on when nothing is saved', () => {
  memory()
  assert.equal(readShowEmpty(), true)
})

test('a saved choice is read back', () => {
  memory('false')
  assert.equal(readShowEmpty(), false)
  writeShowEmpty(true)
  assert.equal(readShowEmpty(), true)
  writeShowEmpty(false)
  assert.equal(readShowEmpty(), false)
})

test('a junk value counts as on', () => {
  for (const junk of ['', '0', 'no', '{bad', 'null']) {
    memory(junk)
    assert.equal(readShowEmpty(), true, junk)
  }
})

test('storage that throws: on, and saving does not throw', () => {
  const boom = () => {
    throw new Error('blocked')
  }
  setStorage({ getItem: boom, setItem: boom })
  assert.equal(readShowEmpty(), true)
  assert.doesNotThrow(() => writeShowEmpty(false))
  // the localStorage property itself can throw too
  Object.assign(globalThis, {
    window: {
      get localStorage(): never {
        return boom()
      },
    },
  })
  assert.equal(readShowEmpty(), true)
  assert.doesNotThrow(() => writeShowEmpty(false))
})
