import { test } from 'node:test'
import assert from 'node:assert/strict'
import { answered, sending, unansweredId, awaitingAnswer, cancelBlock, cancelPending, commandsPollMs, dropAmount, editAmount, editComposition, gameWarning, groupDigits, MAX_AMOUNT, MAX_AMOUNT_LENGTH, normalizeAmount, parseAmount, stateText } from './controlLogic.ts'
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
  for (const bad of ['', '0', '-1', '1.5', '1e3', 'abc', String(MAX_AMOUNT + 1)]) assert.equal(parseAmount(bad).amount, null, bad)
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

test('digit grouping is exact at any length', () => {
  for (const [digits, shown] of [
    ['', ''],
    ['7', '7'],
    ['64', '64'],
    ['999', '999'],
    ['1000', '1,000'],
    ['1234567', '1,234,567'],
    ['5000000000', '5,000,000,000'],
    ['9007199254740993', '9,007,199,254,740,993'],
    ['12345678901234567890', '12,345,678,901,234,567,890'],
  ])
    assert.equal(groupDigits(digits), shown, digits)
})

test('amount with separators', () => {
  assert.equal(parseAmount('5,000,000').amount, 5_000_000)
  assert.equal(parseAmount('9,007,199,254,740,991').amount, MAX_AMOUNT)
  assert.equal(parseAmount('0').error, 'The amount must be at least 1.')
  assert.equal(parseAmount('5,000,000,000').amount, 5_000_000_000)
  assert.equal(parseAmount('').error, 'Enter an amount.')
})

// '|' marks the caret. `raw` is the input as the browser leaves it, before formatting.
function edit(prev: string, raw: string, inputType?: string) {
  const r = editAmount(prev, raw.replace('|', ''), raw.indexOf('|'), inputType)
  return r.text.slice(0, r.caret) + '|' + r.text.slice(r.caret)
}

test('amount edit: typing', () => {
  assert.equal(edit('1', '10|', 'insertText'), '10|')
  assert.equal(edit('100', '1000|', 'insertText'), '1,000|')
  assert.equal(edit('1,000', '1,0005|', 'insertText'), '10,005|')
  assert.equal(edit('1,234', '19|,234', 'insertText'), '19|,234')
  assert.equal(edit('123,456', '1239|,456', 'insertText'), '1,239|,456')
  assert.equal(edit('1,234', '9|1,234', 'insertText'), '9|1,234')
})

test('amount edit: paste and replace', () => {
  for (const pasted of ['5,000,000', '5000000', '5 000 000', '5_000_000']) assert.equal(edit('', pasted + '|', 'insertFromPaste'), '5,000,000|', pasted)
  assert.equal(edit('12', '15,000,000|2', 'insertFromPaste'), '150,000,00|2')
  assert.equal(edit('12', '15000000|2', 'insertFromPaste'), '150,000,00|2')
  // select all, then type
  assert.equal(edit('5,000,000', '7|', 'insertText'), '7|')
})

test('amount edit: other characters are refused', () => {
  assert.equal(edit('1,234', '1,2a|34', 'insertText'), '1,2|34')
  assert.equal(edit('5', '5E|', 'insertText'), '5|')
  assert.equal(edit('1,234', '-|1,234', 'insertText'), '|1,234')
  assert.equal(edit('', '-1.5|', 'insertFromPaste'), '|')
  // a refused paste over a selection leaves the caret at the selection's end
  assert.equal(edit('1,234', '1e3|', 'insertFromPaste'), '1,234|')
})

test('amount edit: deleting', () => {
  assert.equal(edit('1,234', '1,23|', 'deleteContentBackward'), '123|')
  // Backspace over a comma takes the digit on its left
  assert.equal(edit('12,345', '12|345', 'deleteContentBackward'), '1|,345')
  assert.equal(edit('1,234,567', '1,234|567', 'deleteContentBackward'), '123|,567')
  // Delete over a comma takes the digit on its right
  assert.equal(edit('12,345', '12|345', 'deleteContentForward'), '1,2|45')
  assert.equal(edit('1,000', '1|000', 'deleteContentForward'), '1|00')
  // cutting a comma alone removes no digit
  assert.equal(edit('12,345', '12|345', 'deleteByCut'), '12|,345')
  assert.equal(edit('1', '|', 'deleteContentBackward'), '|')
})

test('amount edit: leading zeros on insert', () => {
  assert.equal(edit('', '0|', 'insertText'), '0|')
  assert.equal(edit('0', '00|', 'insertText'), '00|')
  assert.equal(edit('0', '05|', 'insertText'), '5|')
  assert.equal(edit('5', '0|5', 'insertText'), '|5')
  assert.equal(edit('', '000,123|', 'insertFromPaste'), '123|')
})

test('amount edit: a delete keeps leading zeros, so the first digit can be retyped', () => {
  assert.equal(edit('5,000,000,000', '|,000,000,000', 'deleteContentBackward'), '|000,000,000')
  assert.equal(edit('000,000,000', '6|000,000,000', 'insertText'), '6|,000,000,000')
  // Backspace over the comma after the first digit does the same
  assert.equal(edit('5,000', '5|000', 'deleteContentBackward'), '|000')
  assert.equal(edit('5,005', '|,005', 'deleteContentBackward'), '|005')
  assert.equal(edit('005', '0025|', 'insertText'), '25|')
  assert.equal(parseAmount('000,000').error, 'The amount must be at least 1.')
  assert.equal(parseAmount('005').amount, 5)
})

test('amount edit: suffixes expand at once, caret at the end', () => {
  for (const [typed, shown] of [
    ['10k', '10,000'],
    ['10K', '10,000'],
    ['3m', '3,000,000'],
    ['3M', '3,000,000'],
    ['5g', '5,000,000,000'],
    ['5G', '5,000,000,000'],
    ['2.5M', '2,500,000'],
    ['.5k', '500'],
    ['5.k', '5,000'],
    ['1.000500k', null],
    ['1.2345678g', '1,234,567,800'],
    ['2,500k', '2,500,000'],
    ['5 G', '5,000,000,000'],
    ['0k', '0'],
    ['9007199254740993k', '9,007,199,254,740,993,000'],
  ] as const)
    assert.equal(edit('', typed + '|', 'insertFromPaste'), shown === null ? '|' : shown + '|', typed)
  assert.equal(edit('2.5', '2.5M|', 'insertText'), '2,500,000|')
  assert.equal(parseAmount('10,000,000,000,000,000').error, 'The most that can be asked for is 9,007,199,254,740,991.')
})

test('amount edit: refused suffixes', () => {
  // not a whole number
  assert.equal(edit('1.0005', '1.0005k|', 'insertText'), '1.0005|')
  // not at the end, twice, or with no number
  assert.equal(edit('12', '1k|2', 'insertText'), '1|2')
  assert.equal(edit('12', '12kk|', 'insertFromPaste'), '12|')
  assert.equal(edit('', 'k|', 'insertText'), '|')
  assert.equal(edit('', '.k|', 'insertFromPaste'), '|')
  // two dots
  assert.equal(edit('2.5', '2.5.|', 'insertText'), '2.5|')
  assert.equal(edit('', '1.2.3M|', 'insertFromPaste'), '|')
  // more than 20 digits
  assert.equal(edit('999,999,999,999', '999,999,999,999G|', 'insertText'), '999,999,999,999|')
  assert.equal(edit('99,999,999,999', '99,999,999,999G|', 'insertText'), '99,999,999,999,000,000,000|')
})

test('amount edit: a decimal stays as typed until it gets a suffix', () => {
  assert.equal(edit('2', '2.|', 'insertText'), '2.|')
  assert.equal(edit('2.', '2.5|', 'insertText'), '2.5|')
  assert.equal(edit('5,000', '5,000.|', 'insertText'), '5,000.|')
  assert.equal(edit('', '1 000.5|', 'insertFromPaste'), '1,000.5|')
  assert.equal(edit('9', '9.34567|', 'insertFromPaste'), '9.34567|')
  assert.equal(edit('9,345', '9.|345', 'insertText'), '9.|345')
  assert.equal(edit('1,234.5', '1|234.5', 'deleteContentBackward'), '|234.5')
  // removing the dot goes back to grouping
  assert.equal(edit('1000.', '1000|', 'deleteContentBackward'), '1,000|')
  const message = 'Add k, M, G, T or P after a decimal (2.5M), or use a whole number.'
  for (const t of ['2.', '2.5', '.', '5,000.5']) assert.deepEqual(parseAmount(t), { amount: null, error: message }, t)
})

test('amount: leaving the field tidies a whole number only', () => {
  assert.equal(normalizeAmount('000,000,005'), '5')
  assert.equal(normalizeAmount('005,000'), '5,000')
  assert.equal(normalizeAmount('000,000'), '0')
  assert.equal(normalizeAmount('5,000'), '5,000')
  assert.equal(normalizeAmount(''), '')
  assert.equal(normalizeAmount('2.5'), '2.5')
})

test('amount edit: no more than 20 digits', () => {
  const twenty = '12,345,678,901,234,567,890'
  assert.equal(edit('', '12345678901234567890|', 'insertFromPaste'), twenty + '|')
  assert.equal(edit('', '123456789012345678901|', 'insertFromPaste'), '|')
  assert.equal(edit(twenty, twenty + '1|', 'insertText'), twenty + '|')
  assert.equal(edit('', '1'.repeat(50_000) + '|', 'insertFromPaste'), '|')
  assert.equal(edit('', '1234567890.12345678901|', 'insertFromPaste'), '|')
  assert.ok('99,999,999,999,999,999,999G'.length <= MAX_AMOUNT_LENGTH)
})

test('amount edit: a typed comma is refused', () => {
  assert.equal(edit('2', '2,|', 'insertText'), '2|')
  assert.equal(edit('1,000', '1,000,|', 'insertText'), '1,000|')
  assert.equal(edit('25', '2,|5', 'insertText'), '2|5')
})

test('amount edit: pasted commas must be thousands separators', () => {
  for (const type of ['insertFromPaste', 'insertFromDrop']) {
    assert.equal(edit('', '5,000,000|', type), '5,000,000|')
    assert.equal(edit('', '2,500.5k|', type), '2,500,500|')
    for (const bad of ['2,5M', '1,0', '2,5', '1,2,3', '1.000,5', ',000', '12,3456']) assert.equal(edit('', bad + '|', type), '|', bad)
  }
  // what was pasted is judged, not the text it lands in
  assert.equal(edit('1,000', '1,000000|', 'insertFromPaste'), '1,000,000|')
  // the pasted text as the browser gives it, where the field alone would hide the comma
  assert.deepEqual(editAmount('2,500', '2,5', 3, 'insertFromPaste', '2,5'), { text: '2,500', caret: 5 })
  assert.equal(editAmount('', '5,000', 5, 'insertFromPaste', '5,000\r\n').text, '5,000')
})

test('amount edit: a delete may leave commas out of place, and they are regrouped', () => {
  assert.equal(edit('1,234', '1,|34', 'deleteContentBackward'), '1|34')
})

test('amount: misplaced commas do not parse', () => {
  for (const bad of ['1,2,3', '2,5', '1,0', '9.34,567', ',', '1,34']) assert.match(parseAmount(bad).error!, /^Digits only/, bad)
  assert.equal(normalizeAmount('1,2,3'), '1,2,3')
})

test('amount: everything an edit can leave behind parses or says why', () => {
  for (const raw of ['000000000', '2.', '1234.5', '.5', '0005', '12345678901234567890']) {
    const { text } = editAmount('', raw, raw.length, 'deleteContentBackward')
    assert.doesNotMatch(parseAmount(text).error ?? '', /^Digits only/, raw)
  }
})

test('amount: the end of a composition is one edit', () => {
  assert.deepEqual(editComposition('1', '5000', 4), { text: '5,000', caret: 5 })
  assert.deepEqual(editComposition('5,000', '5,0001', 6), { text: '50,001', caret: 6 })
  assert.deepEqual(editComposition('25', '2,5', 2), { text: '25', caret: 1 })
  assert.deepEqual(editComposition('', '2.5M', 4), { text: '2,500,000', caret: 9 })
  // a composed delete keeps leading zeros, like any other
  assert.deepEqual(editComposition('5,000', ',000', 0), { text: '000', caret: 0 })
})

test('amount edit: an insert with no recorded text is still held to the comma rule', () => {
  for (const type of ['insertFromYank', 'insertFromComposition']) {
    assert.equal(edit('1', '2,5M|', type), '1|', type)
    assert.equal(edit('', '5,000|', type), '5,000|', type)
    // the old value starts the same way, so only the "M" looks new
    assert.equal(edit('2,500,000', '2,5M|', type), '2,500,000|', type)
  }
})

test('amount drop: replaces the whole value, by the paste rules', () => {
  for (const [dropped, shown] of [
    ['5,000,000', '5,000,000'],
    ['5000000', '5,000,000'],
    ['2.5M', '2,500,000'],
    ['2,500.5k\r\n', '2,500,500'],
    ['007', '7'],
  ])
    assert.deepEqual(dropAmount('1', dropped), { text: shown, caret: shown.length }, dropped)
  for (const refused of ['2,5M', '1,0', 'abc', '-5', '1'.repeat(21), '', '  \n']) assert.equal(dropAmount('1,234', refused).text, '1,234', refused)
})

test('amount edit: T and P', () => {
  for (const [typed, shown] of [
    ['5T', '5,000,000,000,000'],
    ['5t', '5,000,000,000,000'],
    ['1.5P', '1,500,000,000,000,000'],
    ['2p', '2,000,000,000,000,000'],
    ['10P', '10,000,000,000,000,000'],
    ['9.007199254740991P', '9,007,199,254,740,991'],
  ])
    assert.equal(edit('', typed + '|', 'insertFromPaste'), shown + '|', typed)
  assert.equal(edit('1.0000000000001', '1.0000000000001T|', 'insertText'), '1.0000000000001|')
  assert.equal(dropAmount('1', '2,500T').text, '2,500,000,000,000,000')
  assert.match(parseAmount('10,000,000,000,000,000').error!, /^The most/)
})

test('amount: the limit is exact, and the server can lower it', () => {
  assert.equal(MAX_AMOUNT, Number.MAX_SAFE_INTEGER)
  assert.equal(parseAmount('9007199254740991').amount, MAX_AMOUNT)
  for (const over of ['9007199254740992', '9007199254740993', '99999999999999999999'])
    assert.equal(parseAmount(over).error, 'The most that can be asked for is 9,007,199,254,740,991.', over)
  // a missing game.max_request falls back to MAX_AMOUNT
  assert.equal(parseAmount('5,000,000,000', undefined).amount, 5_000_000_000)
  const old = 2_147_483_647
  assert.equal(parseAmount('2,147,483,647', old).amount, old)
  // the page can't tell why the limit is what it is, so it only states it
  assert.equal(parseAmount('2,147,483,648', old).error, 'The most that can be asked for is 2,147,483,647.')
  assert.equal(parseAmount('1001', 1000).error, 'The most that can be asked for is 1,000.')
})

test('amount: a max_request that is not a whole number of at least 1 is ignored', () => {
  for (const max of [null, undefined, NaN, Infinity, 0, -5, 1.5, 2 ** 53, '10' as unknown as number]) {
    assert.equal(parseAmount('5,000,000,000', max).amount, 5_000_000_000, String(max))
    assert.equal(parseAmount('9007199254740992', max).error, 'The most that can be asked for is 9,007,199,254,740,991.', String(max))
  }
})
