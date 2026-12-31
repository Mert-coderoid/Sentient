// Unit tests for connecting a phone. Run with `npm test`.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addressWithoutCode, codeInAddress } from '../src/lib/phoneCode.ts'

test('the code is read from the address and taken out of it, the page stays', () => {
  assert.equal(codeInAddress('#/?code=12345678'), '12345678')
  assert.equal(codeInAddress('#/chat?about=n1'), null)
  assert.equal(codeInAddress('#/?code=abc'), null)
  assert.equal(addressWithoutCode('#/?code=12345678'), '#/')
  assert.equal(addressWithoutCode('#/chat?about=n1&code=12345678'), '#/chat?about=n1')
  assert.equal(addressWithoutCode(''), '#/')
})
