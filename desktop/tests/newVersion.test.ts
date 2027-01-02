import assert from 'node:assert/strict'
import { test } from 'node:test'
import { entryOf } from '../src/lib/newVersion.ts'

test('the version of a page is told by the file it starts from', () => {
  const page = (name: string) => `<script type="module" crossorigin src="/assets/${name}"></script><link href="/assets/index-C1.css">`
  assert.equal(entryOf(page('index-Cxmi_sBX.js')), '/assets/index-Cxmi_sBX.js')
  assert.equal(entryOf('"http://127.0.0.1:7777/assets/index-Cxmi_sBX.js"'), entryOf(page('index-Cxmi_sBX.js')))
  assert.notEqual(entryOf(page('index-A.js')), entryOf(page('index-B.js')))
  assert.equal(entryOf('<html></html>'), undefined)
})
