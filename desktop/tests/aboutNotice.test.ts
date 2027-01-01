// Unit tests for starting a chat from a notice. Run with `npm test`.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { restsOnSources, withNotice } from '../src/lib/aboutNotice.ts'

const notice = (source?: string) => ({
  id: 'n1',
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

test('a notice made from a mail is quoted too, and says where the model finds what is behind it', () => {
  for (const source of ['local', 'signals']) {
    assert.equal(restsOnSources(notice(source)), true)
    const text = withNotice('What now?', notice(source))
    assert.ok(text.startsWith('What now?\n\n') && text.includes('blue paper') && text.includes('"notice:n1"'))
  }
  assert.ok(!withNotice('Hi', notice()).includes('notice:n1'))
})
