import assert from 'node:assert/strict'
import { test } from 'node:test'
import { asPhotos, googleLink } from '../src/features/photos/photos.ts'

const id = 'a'.repeat(24)

test('an answer is read live and from the history, and only Google Photos gets a button', () => {
  const told = { photos: [{ id, day: '2026-05-01' }, { id: '../x' }], google_photos: 'https://photos.google.com/search/kedi' }
  assert.deepEqual(asPhotos(JSON.stringify(told)), { photos: [{ id, day: '2026-05-01' }], google_photos: told.google_photos })
  assert.equal(asPhotos({ ...told, google_photos: 'https://example.org/' })?.google_photos, undefined)
  assert.equal(asPhotos('no json'), null)
  assert.equal(asPhotos({ error: 'x' }), null)
})

test('the link holds the words and nothing else', () => {
  assert.equal(googleLink(' sahilde  köpek? '), 'https://photos.google.com/search/sahilde%20k%C3%B6pek')
})
