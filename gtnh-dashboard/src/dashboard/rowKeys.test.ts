// Run with `npm test`.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { rowKeys } from './rowKeys.ts'

test('a row keeps its key when it moves position between two lists', () => {
  const before = rowKeys(['a:0', 'b:0', 'c:0'])
  const after = rowKeys(['d:0', 'e:0', 'b:0'])
  assert.equal(after[2], before[1])
  // and no other row takes over a key from the old list
  assert.deepEqual(after.filter((k) => before.includes(k)), [after[2]])
})

test('repeated item_keys still give unique React keys', () => {
  assert.deepEqual(rowKeys(['a:0', 'b:0', 'a:0', 'a:0']), ['a:0', 'b:0', 'a:0#1', 'a:0#2'])
})

test('a suffix never collides with a raw id that contains #', () => {
  assert.deepEqual(rowKeys(['label:X#1', 'label:X', 'label:X']), ['label:X#1', 'label:X', 'label:X#2'])
  assert.deepEqual(rowKeys(['label:X', 'label:X', 'label:X#1']), ['label:X', 'label:X#2', 'label:X#1'])
})

test('the prefix applies to every key', () => {
  assert.deepEqual(rowKeys(['a:0', 'a:0'], 'p:'), ['p:a:0', 'p:a:0#1'])
})
