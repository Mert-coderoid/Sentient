import assert from 'node:assert/strict'
import { test } from 'node:test'
import { picturesOf } from '../src/features/photos/photos.ts'

const id = 'doc_0123456789ab'

test('each tool call shows the pictures it is about, live and from the history', () => {
  assert.deepEqual(picturesOf('find_photos', {}, JSON.stringify({ photos: [{ id, day: '2026-05-01', words: 'x' }, { id: '../x' }] })), [{ id, day: '2026-05-01' }])
  const found = { results: [{ source: 'photo', document_id: id, at: '2026-05-01' }, { source: 'document', document_id: 'doc_ffffffffffff' }, { source: 'mail' }] }
  assert.deepEqual(picturesOf('find_everywhere', {}, found), [{ id, day: '2026-05-01' }])
  assert.deepEqual(picturesOf('documents_show', { id }, { document: { id, name: 'a.jpg' }, picture: { taken: '2026-05-01' } }), [{ id, day: '2026-05-01' }])
  assert.deepEqual(picturesOf('about_picture', { id }, { seems_to_show: 'a cat' }), [{ id, day: undefined }])
})

test('a paper, a mistake and another tool show none', () => {
  assert.deepEqual(picturesOf('documents_show', { id }, { document: { id, name: 'a.pdf' } }), [])
  assert.deepEqual(picturesOf('about_picture', { id }, { error: 'x' }), [])
  assert.deepEqual(picturesOf('find_photos', {}, 'no json'), [])
  assert.deepEqual(picturesOf('web_search', {}, { photos: [{ id }] }), [])
})
