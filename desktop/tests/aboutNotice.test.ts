// Unit tests for starting a chat from a notice. Run with `npm test`.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { staysOnDevice, withNotice } from '../src/lib/aboutNotice.ts'

const notice = (source?: string) => ({
  message: 'Call the printer about the blue paper.',
  created_at: '2026-12-31T09:08:11+00:00',
  payload: source ? { suggestion: { source_event: { source } } } : {}
})

test('a shared notice is quoted, so the model knows what the chat is about', () => {
  const text = withNotice('What was agreed?', notice('signals'))
  assert.match(text, /blue paper/)
  assert.ok(text.startsWith('What was agreed?\n\n'))
  assert.match(withNotice('Hi', notice()), /blue paper/)
})

test('no word of a private notice reaches the message', () => {
  assert.equal(staysOnDevice(notice('local')), true)
  const text = withNotice('What now?', notice('local'))
  for (const word of ['printer', 'blue', 'paper']) assert.ok(!text.includes(word), word)
  assert.ok(text.startsWith('What now?\n\n'))
})
